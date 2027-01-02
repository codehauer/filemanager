"""
Access to drives on other computers. This module has the one over SSH, like for a Hetzner Storage Box.

Files are listed and hashed by commands on the server, so that they do not have to be downloaded. Everything else uses SFTP.
"""

from collections.abc import Container, Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import errno
import logging
from pathlib import Path, PurePosixPath
import posixpath
from queue import Empty, LifoQueue, SimpleQueue
import re
import shlex
import stat
from threading import Event, Lock
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

import keyring
from keyring.errors import KeyringError, PasswordDeleteError
import paramiko

from filemanager.entities import RemoteLogin, RemoteProtocol, Source, StoppedError
from filemanager.remotedrive import STOP_INTERVAL, ChooseFolders, RemoteDrive, RemoteEntry, RemoteError, create_hash_error
from filemanager.remotelog import remote_log
from filemanager.webdav import WebDavDrive

logger = logging.getLogger(__name__)
# Paramiko reports lost connections with a traceback in the log, which would end up in the middle of the UI.
logging.getLogger("paramiko").setLevel(logging.CRITICAL)

DEFAULT_PORTS: dict[RemoteProtocol, int] = {"ssh": 23, "webdav": 443}
"""Port 23 is the one on which Storage Boxes run commands. On port 22 they only offer SFTP."""

KEYRING_SERVICE = "filemanager"

# Servers limit how much one connection can do at once, often to 10 channels. These are 8 in total.
SFTP_CHANNELS = 4
HASH_CHANNELS = 4

# Every command takes a moment to start, so it hashes several files. Servers limit the length of commands.
MAX_FILES_PER_COMMAND = 50
MAX_COMMAND_LENGTH = 8000

READ_SIZE = 32 * 1024
"""How much one SFTP request reads. Servers do not have to support more."""
READ_AHEAD_SIZE = 4 * 1024 * 1024

UNKNOWN_COMMAND = 127
"""The exit code of shells for a command that does not exist."""

CONNECT_TIMEOUT = 20
SFTP_TIMEOUT = 60

class UnknownHostKeyError(RemoteError):
    """The server was never connected to before, so the user has to check that it is the right one."""

    def __init__(self, host: str, fingerprint: str) -> None:
        super().__init__(f"The identity of {host} is not known yet. Its key has the fingerprint {fingerprint}.")
        self.fingerprint = fingerprint

# Passwords

def _keyring_name(login: RemoteLogin) -> str:
    name = f"{login.username}@{login.host}:{login.port}"
    return name if login.protocol == "ssh" else f"{login.protocol}:{name}"

def save_password(login: RemoteLogin, password: str) -> None:
    try:
        keyring.set_password(KEYRING_SERVICE, _keyring_name(login), password)
    except KeyringError as error:
        raise RemoteError(
            f"The password could not be saved in the keyring of your system. Log in with an SSH key instead. ({error})"
        ) from error

def load_password(login: RemoteLogin) -> str:
    try:
        password = keyring.get_password(KEYRING_SERVICE, _keyring_name(login))
    except KeyringError as error:
        raise RemoteError(f"The password for {login} could not be read from the keyring of your system: {error}") from error
    if password is None:
        raise RemoteError(f"The keyring of your system has no password for {login}. Delete the source and add it again.")
    return password

def forget_password(login: RemoteLogin) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, _keyring_name(login))
    except PasswordDeleteError:
        pass  # It is gone already.
    except KeyringError as error:
        logger.warning("Could not delete the password for %s: %s", login, error)

# Finding out whether two logins lead to the same server

_STORAGE_BOX = re.compile(r"(u\d+)(-sub\d+)?\.your-storagebox\.de")
_STORAGE_SHARE = re.compile(r"[^.]+\.your-storageshare\.de")

def clean_host(protocol: RemoteProtocol, host: str) -> str:
    """Returns the name of a server from what the user entered. For Nextcloud, that is often copied from the browser."""
    host = host.strip()
    if protocol == "ssh" or not host:
        return host
    try:
        parts = urlsplit(host if "://" in host else f"https://{host}")
        name, port = parts.hostname, parts.port
    except ValueError:
        name = port = None
    if not name or port is not None:
        raise RemoteError("Please enter the server like nx12345.your-storageshare.de, without a port.")
    return name

def _read_ssh_config(host: str) -> paramiko.SSHConfigDict:
    """Returns the settings for a host from ~/.ssh/config, where it can be an alias."""
    path = Path.home() / ".ssh" / "config"
    try:
        return paramiko.SSHConfig.from_path(str(path)).lookup(host)
    except FileNotFoundError:
        return paramiko.SSHConfigDict({"hostname": host})
    except (OSError, UnicodeDecodeError, paramiko.SSHException, ImportError) as error:
        raise RemoteError(f"{path} could not be read: {error}") from error

def get_server_name(login: RemoteLogin) -> str:
    """Returns a name for the server of a login. Sub-accounts of a Storage Box share the files of its main account."""
    host = login.host
    if login.protocol == "ssh":
        try:
            host = _read_ssh_config(login.host)["hostname"]
        except RemoteError:
            pass
    host = host.lower().rstrip(".")
    match = _STORAGE_BOX.fullmatch(host)
    return f"{match[1]}.your-storagebox.de" if match else host

def is_storage_box(login: RemoteLogin) -> bool:
    return login.protocol == "ssh" and _STORAGE_BOX.fullmatch(get_server_name(login)) is not None

def is_storage_share(login: RemoteLogin) -> bool:
    return login.protocol == "webdav" and _STORAGE_SHARE.fullmatch(get_server_name(login)) is not None

# Connecting

def get_known_hosts_path() -> Path:
    """Returns the file with the servers that the user trusted in this app. ~/.ssh/known_hosts is only read."""
    return Path.home() / ".local" / "share" / "filemanager" / "known_hosts"

class _HostKeyPolicy(paramiko.MissingHostKeyPolicy):
    """Refuses unknown servers, unless the user has confirmed their fingerprint."""

    def __init__(self, trusted_fingerprint: str | None) -> None:
        self._trusted_fingerprint = trusted_fingerprint

    def missing_host_key(self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey) -> None:
        if key.fingerprint != self._trusted_fingerprint:
            raise UnknownHostKeyError(hostname, key.fingerprint)
        path = get_known_hosts_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.save_host_keys(str(path))

def _connect(login: RemoteLogin, password: str | None, trusted_fingerprint: str | None) -> paramiko.SSHClient:
    config = _read_ssh_config(login.host)

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(_HostKeyPolicy(trusted_fingerprint))
    try:
        client.load_system_host_keys()
        if get_known_hosts_path().exists():
            client.load_host_keys(str(get_known_hosts_path()))
        uses_key = password is None
        client.connect(  # pyright: ignore[reportUnknownMemberType]
            config["hostname"], login.port, login.username, password,
            key_filename=[path for path in config.get("identityfile", []) if Path(path).is_file()] if uses_key else None,
            # Servers only allow a few attempts, so keys are not tried if there is a password.
            allow_agent=uses_key, look_for_keys=uses_key,
            timeout=CONNECT_TIMEOUT, banner_timeout=CONNECT_TIMEOUT, auth_timeout=CONNECT_TIMEOUT,
        )
        transport = client.get_transport()
        assert transport is not None
        # Hashing a large file can take minutes in which nothing is sent, and firewalls drop silent connections.
        transport.set_keepalive(30)  # pyright: ignore[reportUnknownMemberType]
        return client
    except BaseException as error:
        client.close()
        if isinstance(error, UnknownHostKeyError):
            raise
        if isinstance(error, paramiko.BadHostKeyException):
            raise RemoteError(
                f"The key of {login.host} has changed. Someone could be intercepting the connection. If you know that the "
                f"server got a new key, remove the old one from ~/.ssh/known_hosts and {get_known_hosts_path()}."
            ) from error
        # The second one is raised if there is no key to try.
        if isinstance(error, paramiko.AuthenticationException) or "authentication methods" in str(error):
            hint = "Check the user name and password." if password is not None else (
                "Check the user name, and that your public SSH key is in .ssh/authorized_keys on the server. "
                "Keys with a passphrase have to be added to the SSH agent first."
            )
            raise RemoteError(f"{login.host} refused the login. {hint}") from error
        if isinstance(error, (OSError, EOFError, ValueError, paramiko.SSHException)):
            raise RemoteError(f"Could not connect to {login.host} on port {login.port}: {error or type(error).__name__}") from error
        raise

# Hashing

_HASH_LINE = re.compile(r"(\\?)([0-9a-f]{64}) [ *](.+)", re.DOTALL)
_ESCAPES = {r"\\": "\\", r"\n": "\n", r"\r": "\r"}

def parse_hash_line(line: str) -> tuple[str, str] | None:
    """Reads the path and hash from a line of sha256sum. It starts with a backslash if the path has escaped characters."""
    match = _HASH_LINE.fullmatch(line)
    if match is None:
        return None
    is_escaped, digest, path = match.groups()
    if is_escaped:
        path = re.sub(r"\\[\\nr]", lambda escape: _ESCAPES[escape[0]], path)
    return path, digest

def split_into_batches(paths: Iterable[str]) -> Iterator[list[str]]:
    """Splits paths so that each part fits into one command."""
    batch: list[str] = []
    length = 0
    for path in paths:
        path_length = len(shlex.quote(path).encode()) + 1
        if batch and (len(batch) >= MAX_FILES_PER_COMMAND or length + path_length > MAX_COMMAND_LENGTH):
            yield batch
            batch, length = [], 0
        batch.append(path)
        length += path_length
    if batch:
        yield batch

# Listing

# -b escapes special characters, so that every file is on one line. -n avoids names of users, which can have spaces.
LIST_COMMAND = ["ls", "-lAbnR", "--time-style=+%s", "--"]

_LIST_LINE = re.compile(rb"([-dlbcps])[-rwxsStT]{9}[.+@]? +\d+ +\d+ +\d+ +(?:\d+, +)?(\d+) +(-?\d+) (.+)")
_FILE_TYPES = {
    b"-": stat.S_IFREG, b"d": stat.S_IFDIR, b"l": stat.S_IFLNK, b"b": stat.S_IFBLK, b"c": stat.S_IFCHR,
    b"p": stat.S_IFIFO, b"s": stat.S_IFSOCK,
}
_LIST_ESCAPE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_LIST_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}

def _unescape_name(name: bytes) -> str:
    """Raises a UnicodeDecodeError if the name is not valid UTF-8."""
    def replace(match: re.Match[bytes]) -> bytes:
        code = match[1]
        # Characters like spaces and backslashes are only preceded by a backslash.
        return bytes([int(code, 8) & 255]) if len(code) == 3 else _LIST_ESCAPES.get(code, code)

    return _LIST_ESCAPE.sub(replace, name).decode()

def parse_folder_name(line: bytes) -> str | None:
    """Reads the line above the content of each folder."""
    if not line.startswith(b"/") or not line.endswith(b":"):
        return None
    try:
        return _unescape_name(line[:-1])
    except UnicodeDecodeError:
        return None

def parse_list_line(folder: str, line: bytes) -> RemoteEntry | None:
    """Reads one file or folder from the output of LIST_COMMAND. Returns None if it is not understood."""
    match = _LIST_LINE.fullmatch(line)
    if match is None:
        return None
    kind, size, modified, name = match.groups()
    if kind == b"l":
        # Spaces in names are escaped, so this can only be the arrow in front of the target.
        name = name.partition(b" -> ")[0]
    try:
        text = _unescape_name(name)
    except UnicodeDecodeError:
        return None
    if "/" in text or text in ("", ".", ".."):
        return None
    return RemoteEntry(posixpath.join(folder, text), _FILE_TYPES[kind], int(size), int(modified))

class SshDrive(RemoteDrive):
    """One SSH connection to a server."""

    def __init__(self, login: RemoteLogin, password: str | None = None, trusted_fingerprint: str | None = None) -> None:
        super().__init__(login)
        method = "password" if password is not None else "SSH key"
        with remote_log.record(str(login), f"connect to port {login.port} with {method}"):
            self._client = _connect(login, password, trusted_fingerprint)
        self._sftp_lock = Lock()
        self._sftp_count = 0
        self._sftp_limit = SFTP_CHANNELS
        # An SFTP channel can only be used by one thread at a time. None means that one was closed.
        self._sftp_free: LifoQueue[paramiko.SFTPClient | None] = LifoQueue()

    def close(self) -> None:
        self._client.close()

    @property
    def is_connected(self) -> bool:
        transport = self._client.get_transport()
        return transport is not None and transport.is_active()

    @property
    def fingerprint(self) -> str:
        return self._transport().get_remote_server_key().fingerprint

    def _transport(self) -> paramiko.Transport:
        transport = self._client.get_transport()
        if transport is None or not transport.is_active():
            raise RemoteError(f"The connection to {self.login.host} was lost.")
        return transport

    # SFTP

    def _open_sftp(self) -> paramiko.SFTPClient | None:
        """Opens another channel if there can be more, otherwise returns None."""
        with self._sftp_lock:
            if self._sftp_count >= self._sftp_limit:
                return None
            try:
                sftp = paramiko.SFTPClient.from_transport(self._transport())
            except paramiko.ChannelException:
                # The server allows fewer channels, so the ones that are open have to be enough.
                if self._sftp_count == 0:
                    raise
                self._sftp_limit = self._sftp_count
                return None
            if sftp is None:
                raise RemoteError(f"{self.login.host} does not offer SFTP.")
            channel = sftp.get_channel()
            assert channel is not None
            channel.settimeout(SFTP_TIMEOUT)  # pyright: ignore[reportUnknownMemberType]
            self._sftp_count += 1
            return sftp

    def _take_sftp(self) -> paramiko.SFTPClient:
        while True:
            try:
                sftp = self._sftp_free.get_nowait()
            except Empty:
                sftp = self._open_sftp() or self._sftp_free.get()
            if sftp is not None:
                return sftp

    @contextmanager
    def _sftp(self, request: str, path: str) -> Generator[paramiko.SFTPClient]:
        """Provides a channel for a request, and turns all errors into OSErrors that mention the path."""
        sftp = None
        is_usable = False
        try:
            sftp = self._take_sftp()
            with remote_log.record(str(self.login), f"sftp {request} {shlex.quote(path)}"):
                yield sftp
            is_usable = True
        except (OSError, EOFError, UnicodeError, paramiko.SSHException) as error:
            if isinstance(error, RemoteError):
                raise
            if isinstance(error, OSError) and error.errno in (errno.ENOENT, errno.EACCES):
                is_usable = True
                # OSError picks the subclass that belongs to the number, like FileNotFoundError.
                raise OSError(error.errno, error.strerror, path) from error
            if isinstance(error, UnicodeError):
                raise RemoteError(f"{path} contains a name that is not valid UTF-8.") from error
            if not self.is_connected or isinstance(error, TimeoutError):
                raise RemoteError(f"The connection to {self.login.host} was lost.") from error
            raise RemoteError(f"{path}: {error or type(error).__name__}") from error
        finally:
            if sftp is not None:
                if is_usable:
                    self._sftp_free.put(sftp)
                else:
                    # It may still receive answers to the failed request, which would be mistaken for others.
                    with self._sftp_lock:
                        self._sftp_count -= 1
                    sftp.close()
                    self._sftp_free.put(None)  # Wakes up a thread that waits for a channel, so that it opens a new one.

    def resolve(self, path: str) -> str:
        with self._sftp("realpath", path) as sftp:
            return posixpath.normpath(sftp.normalize(path))

    def get_entry(self, path: str) -> RemoteEntry:
        with self._sftp("lstat", path) as sftp:
            return _to_entry(path, sftp.lstat(path))

    def is_same_file(self, first: str, second: str) -> bool:
        # A folder could have been replaced by a link to another one.
        return self.resolve(first) == self.resolve(second)

    def list_folder(self, path: str) -> list[RemoteEntry]:
        with self._sftp("ls", path) as sftp:
            return [_to_entry(posixpath.join(path, item.filename), item) for item in sftp.listdir_attr(path)]

    def walk(
        self, folder: str, choose_folders: ChooseFolders, stopped: Event | None = None,
    ) -> Iterator[tuple[str, list[RemoteEntry]]]:
        # One command lists everything, while SFTP needs several requests for each folder. SFTP is still used for the
        # folders that were not in the output, so nothing is missing if the command does not work, or only partly.
        missing = {folder}
        for path, entries in self._list_with_command(folder, missing, stopped):
            missing.remove(path)
            missing.update(entry.path for entry in choose_folders(path, entries))
            yield path, entries
        if missing:
            yield from self._walk_folders(folder, sorted(missing), choose_folders, stopped)

    def _list_with_command(
        self, folder: str, wanted: Container[str], stopped: Event | None,
    ) -> Iterator[tuple[str, list[RemoteEntry]]]:
        """Lists folders with a single command. Only yields the ones that are wanted at that time, with all of their content."""
        with remote_log.record(str(self.login), shlex.join([*LIST_COMMAND, folder])) as log_entry:
            try:
                channel = self._start_command([*LIST_COMMAND, folder])
            except RemoteError as error:
                self._transport()  # Raises if the connection was lost.
                log_entry.status, log_entry.detail = "failed", f"{error} Using SFTP instead."
                return
            errors = bytearray()
            path: str | None = None
            entries: list[RemoteEntry] = []
            is_understood = True
            count = 0

            def finish_folder() -> list[tuple[str, list[RemoteEntry]]]:
                if path is None or path not in wanted:
                    return []
                # Left to SFTP if there was something unexpected.
                return [(path, entries)] if is_understood else []

            try:
                for line in _read_lines(channel, errors, stopped):
                    if not line:
                        # An empty line ends each folder.
                        yield from finish_folder()
                        path = None
                    elif path is None:
                        path, entries, is_understood = parse_folder_name(line), [], True
                    elif not entries and re.fullmatch(rb"total \S+", line):
                        continue
                    elif path in wanted:
                        entry = parse_list_line(path, line)
                        if entry is None:
                            is_understood = False
                        else:
                            entries.append(entry)
                            count += 1
                            log_entry.detail = f"{count:,} files and folders"
                exit_code = channel.recv_exit_status()
            finally:
                channel.close()
            self._transport()  # Otherwise a lost connection would look like the end of the command.
            # 1 means that some folders could not be read. After anything else, the last folder may be incomplete.
            if exit_code in (0, 1):
                yield from finish_folder()
            if exit_code != 0:
                text = errors.decode(errors="replace").strip()
                log_entry.detail = f"{count:,} files and folders, exit code {exit_code}: {text}"
                log_entry.status = "failed"

    def download(self, path: str, target: Path) -> None:
        with self._sftp("get", path) as sftp:
            sftp.get(path, str(target))

    def read_file(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        with self._sftp("get", path) as sftp, sftp.open(path, "rb") as file:
            stop = (file.stat().st_size or 0) if end is None else end
            # Waiting for the answer to each small request would be slow, so many are sent at once. It is not done for the
            # whole file, because everything that is not used yet stays in memory.
            for first in range(start, stop, READ_AHEAD_SIZE):
                last = min(first + READ_AHEAD_SIZE, stop)
                parts = [(offset, min(READ_SIZE, last - offset)) for offset in range(first, last, READ_SIZE)]
                data = b"".join(file.readv(parts))
                if len(data) != last - first:
                    raise RemoteError(f"{path} could not be downloaded completely.")
                yield data

    def remove_file(self, path: str) -> None:
        with self._sftp("rm", path) as sftp:
            sftp.remove(path)

    # Commands

    def _start_command(self, arguments: list[str]) -> paramiko.Channel:
        """Runs a command without waiting for it. The arguments are quoted."""
        try:
            channel = self._transport().open_session(timeout=CONNECT_TIMEOUT)  # pyright: ignore[reportUnknownMemberType]
        except (EOFError, paramiko.SSHException) as error:
            raise RemoteError(f"{self.login.host} did not accept another command: {error}") from error
        try:
            channel.exec_command(shlex.join(arguments))
            channel.shutdown_write()
            return channel
        except (OSError, EOFError, paramiko.SSHException) as error:
            channel.close()
            self._transport()  # Raises a better error if the connection was lost.
            raise RemoteError(
                f"{self.login.host} does not run commands on port {self.login.port}. On a Hetzner Storage Box, "
                f"turn on SSH support in the Hetzner Console and use port {DEFAULT_PORTS['ssh']}."
            ) from error

    def _run(self, arguments: list[str], expects_failure: bool = False) -> tuple[int, str]:
        """Runs a command that has little output. Returns its exit code and error output."""
        with remote_log.record(str(self.login), shlex.join(arguments)) as entry:
            channel = self._start_command(arguments)
            try:
                with channel.makefile("rb") as output, channel.makefile_stderr("rb") as errors:
                    output.read()
                    text = errors.read().decode(errors="replace").strip()
                exit_code = channel.recv_exit_status()
            finally:
                channel.close()
            self._transport()  # Otherwise a lost connection would look like the end of the command.
            if exit_code != 0:
                entry.detail = f"exit code {exit_code}: {text}"
                if not expects_failure or exit_code == UNKNOWN_COMMAND:
                    entry.status = "failed"
        return exit_code, text

    def check_hashing(self, folder: str) -> None:
        # Fails for a folder, but in a different way than an unknown command.
        exit_code, text = self._run(["sha256sum", "--", folder], expects_failure=True)
        if exit_code == UNKNOWN_COMMAND:
            raise RemoteError(f"{self.login.host} cannot calculate hashes, because it has no sha256sum command. {text}")

    def hash_files(self, paths: list[str], stopped: Event | None = None) -> Iterator[tuple[str, str | None]]:
        # Several commands run at once. They pass on their results through the queue, and at last None or an error.
        results: SimpleQueue[tuple[str, str | None] | Exception | None] = SimpleQueue()
        closing = Event()
        channels: set[paramiko.Channel] = set()
        failed: list[tuple[str, str]] = []
        has_worked = Event()

        def hash_batch(batch: list[str]) -> None:
            arguments = ["sha256sum", "--", *batch]
            remaining = set(batch)
            with remote_log.record(str(self.login), shlex.join(arguments)) as entry:
                channel = self._start_command(arguments)
                channels.add(channel)
                text = ""
                try:
                    if not closing.is_set():
                        with channel.makefile("rb") as output, channel.makefile_stderr("rb") as errors:
                            for line in output:
                                parsed = parse_hash_line(line.decode(errors="replace").removesuffix("\n"))
                                # Matched by path, so a hash can never be assigned to the wrong file.
                                if parsed is not None and parsed[0] in remaining:
                                    remaining.remove(parsed[0])
                                    has_worked.set()
                                    results.put(parsed)
                                    entry.detail = f"{len(batch) - len(remaining)} of {len(batch)} files hashed"
                            text = errors.read().decode(errors="replace").strip()
                finally:
                    channels.discard(channel)
                    channel.close()
                if closing.is_set():
                    entry.status = "stopped"
                    return
                self._transport()  # Otherwise files would be missing because the connection was lost.
                if remaining:
                    entry.status = "failed"
                    entry.detail = f"{len(batch) - len(remaining)} of {len(batch)} files hashed. {text}"
            for path in sorted(remaining):
                if self.is_missing(path):
                    results.put((path, None))
                elif not has_worked.is_set() and len(remaining) == len(batch) > 1:
                    # Most likely nothing works, so there is no point in trying it with every file.
                    raise RemoteError(f"{self.login.host} could not hash any files. {text}")
                else:
                    failed.append((path, text))

        def run_batch(batch: list[str]) -> None:
            try:
                hash_batch(batch)
            except Exception as error:
                results.put(error)
            else:
                results.put(None)

        batches = list(split_into_batches(paths))
        executor = ThreadPoolExecutor(HASH_CHANNELS, thread_name_prefix="remote-hash")
        try:
            for batch in batches:
                executor.submit(run_batch, batch)
            unfinished = len(batches)
            while unfinished:
                if stopped is not None and stopped.is_set():
                    raise StoppedError
                try:
                    result = results.get(timeout=STOP_INTERVAL)
                except Empty:
                    continue
                if result is None:
                    unfinished -= 1
                elif isinstance(result, Exception):
                    if isinstance(result, OSError):
                        raise result
                    raise RemoteError(f"The connection to {self.login.host} failed: {result}") from result
                else:
                    yield result
        finally:
            # Ends commands that are still running, since a large file could take minutes.
            closing.set()
            for channel in list(channels):
                channel.close()
            executor.shutdown(wait=True, cancel_futures=True)

        if failed:
            raise create_hash_error(failed)

    # Deleting folders

    def remove_folder(self, path: str) -> None:
        # Much faster than SFTP, which needs a request for every file. It is only used if the path does not have to be
        # quoted: a restricted shell that handles quotes differently would delete something else.
        if shlex.quote(path) == path:
            exit_code, text = self._run(["rm", "-r", "--", path])
            if exit_code != 0:
                logger.info("rm failed on %s: %s", self.login.host, text)
        try:
            entry = self.get_entry(path)
        except FileNotFoundError:
            return
        if entry.is_folder:
            self._remove_folder_with_sftp(path)
        else:
            raise RemoteError(f"{path} is not a folder anymore.")

    def _remove_folder_with_sftp(self, path: str) -> None:
        folders: list[str] = []

        def choose_folders(folder: str, entries: list[RemoteEntry]) -> list[RemoteEntry]:
            folders.append(folder)
            return [entry for entry in entries if entry.is_folder]

        with ThreadPoolExecutor(SFTP_CHANNELS, thread_name_prefix="remote-delete") as executor:
            for _, entries in self.walk(path, choose_folders):
                for _ in executor.map(self.remove_file, [entry.path for entry in entries if not entry.is_folder]):
                    pass  # Raises the errors.
        # Every folder was found after the one it is in, so this deletes the inner ones first.
        for folder in reversed(folders):
            self.remove_empty_folder(folder)

    def remove_empty_folder(self, path: str) -> None:
        with self._sftp("rmdir", path) as sftp:
            sftp.rmdir(path)

def _read_lines(channel: paramiko.Channel, errors: bytearray, stopped: Event | None) -> Iterator[bytes]:
    """Reads the output of a command as it arrives. Its error output is added to errors."""
    channel.settimeout(STOP_INTERVAL)  # pyright: ignore[reportUnknownMemberType]
    rest = b""
    is_open = True
    while is_open:
        if stopped is not None and stopped.is_set():
            raise StoppedError
        # The command would wait forever if nobody reads its errors.
        while channel.recv_stderr_ready():
            errors += channel.recv_stderr(65536)
        try:
            data = channel.recv(65536)
        except TimeoutError:
            continue
        is_open = bool(data)
        *lines, rest = (rest + data).split(b"\n")
        yield from lines
    if rest:
        yield rest
    try:
        while data := channel.recv_stderr(65536):
            errors += data
    except TimeoutError:
        pass

def _to_entry(path: str, attributes: paramiko.SFTPAttributes) -> RemoteEntry:
    return RemoteEntry(path, attributes.st_mode or 0, attributes.st_size or 0, attributes.st_mtime or 0)

def open_drive(login: RemoteLogin, password: str | None = None, trusted_fingerprint: str | None = None) -> RemoteDrive:
    """
    Connects to a server. The password is read from the keyring if it is not given but needed.

    Raises an UnknownHostKeyError if the user has to confirm an SSH server first, by passing its fingerprint.
    """
    if password is None and login.uses_password:
        password = load_password(login)
    if login.protocol == "webdav":
        if password is None:
            raise RemoteError(f"{login.host} needs an app password.")
        return WebDavDrive(login, password)
    return SshDrive(login, password, trusted_fingerprint)

class RemoteDrives:
    """Keeps the connections for work on many files, so that each server is only connected to once."""

    def __init__(self) -> None:
        self._drives: dict[RemoteLogin, RemoteDrive] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        """Closes all connections. They are opened again when they are needed."""
        while self._drives:
            self._drives.popitem()[1].close()

    def get(self, login: RemoteLogin) -> RemoteDrive:
        """Returns the connection to a server. Connects again if it was lost."""
        drive = self._drives.get(login)
        if drive is None or not drive.is_connected:
            drive = self._drives[login] = open_drive(login)
        return drive

def forget_unused_password(source: Source, sources: list[Source]) -> None:
    """Deletes the password of a deleted source from the keyring, unless one of the remaining sources needs it."""
    login = source.remote
    if login is None or not login.uses_password:
        return
    if not any(other.remote == login and other.remote.uses_password for other in sources if other.remote is not None):
        forget_password(login)

def check_remote_folder(login: RemoteLogin, path: str, password: str | None, trusted_fingerprint: str | None = None) -> str:
    """
    Checks that a folder can be used as a source, and returns its absolute path. Saves the password once it has worked.

    Raises an UnknownHostKeyError if the user has to confirm the server first, by passing its fingerprint.
    """
    # People are used to ~ for the home folder, but only shells know it.
    path = path.strip().removeprefix("~/")
    if path in ("", "~"):
        path = "."
    with open_drive(login, password, trusted_fingerprint) as drive:
        try:
            folder = drive.resolve(path)
            is_folder = drive.get_entry(folder).is_folder
        except FileNotFoundError as error:
            raise RemoteError(f"The folder {path} does not exist on {login.host}.") from error
        if not is_folder or not PurePosixPath(folder).is_absolute():
            raise RemoteError(f"{path} is not a folder on {login.host}.")
        drive.check_hashing(folder)
    if password is not None:
        save_password(login, password)
    return folder
