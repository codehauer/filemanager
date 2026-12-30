"""
Access to drives on other computers over SSH, like a Hetzner Storage Box.

Files are listed and deleted with SFTP and hashed by the server itself, so that they do not have to be downloaded.
"""

from collections.abc import Callable, Generator, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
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

import keyring
from keyring.errors import KeyringError, PasswordDeleteError
import paramiko

from filemanager.entities import RemoteLogin, Source, StoppedError

logger = logging.getLogger(__name__)
# Paramiko reports lost connections with a traceback in the log, which would end up in the middle of the UI.
logging.getLogger("paramiko").setLevel(logging.CRITICAL)

DEFAULT_PORT = 23
"""The port on which Storage Boxes run commands. On port 22 they only offer SFTP."""

KEYRING_SERVICE = "filemanager"

# Servers limit how much one connection can do at once, often to 10 channels. These are 8 in total.
SFTP_CHANNELS = 4
HASH_CHANNELS = 4

# Every command takes a moment to start, so it hashes several files. Servers limit the length of commands.
MAX_FILES_PER_COMMAND = 50
MAX_COMMAND_LENGTH = 8000

CONNECT_TIMEOUT = 20
SFTP_TIMEOUT = 60
# How often to check whether to stop while waiting for the server, in seconds.
STOP_INTERVAL = 0.3

class RemoteError(OSError):
    """Something went wrong with the connection or on the server."""

class HashError(RemoteError):
    """The server could not hash some of the files."""

class UnknownHostKeyError(RemoteError):
    """The server was never connected to before, so the user has to check that it is the right one."""

    def __init__(self, host: str, fingerprint: str) -> None:
        super().__init__(f"The identity of {host} is not known yet. Its key has the fingerprint {fingerprint}.")
        self.fingerprint = fingerprint

@dataclass(frozen=True)
class RemoteEntry:
    """A file, folder or anything else in a folder on the server."""
    path: str
    mode: int
    size_bytes: int
    modified: int

    @property
    def name(self) -> str:
        return posixpath.basename(self.path)

    @property
    def is_file(self) -> bool:
        return stat.S_ISREG(self.mode)

    @property
    def is_folder(self) -> bool:
        """False for symbolic links to folders."""
        return stat.S_ISDIR(self.mode)

# Passwords

def _keyring_name(login: RemoteLogin) -> str:
    return f"{login.username}@{login.host}:{login.port}"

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
    try:
        host = _read_ssh_config(login.host)["hostname"]
    except RemoteError:
        host = login.host
    host = host.lower().rstrip(".")
    match = _STORAGE_BOX.fullmatch(host)
    return f"{match[1]}.your-storagebox.de" if match else host

def is_storage_box(login: RemoteLogin) -> bool:
    return _STORAGE_BOX.fullmatch(get_server_name(login)) is not None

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
    if password is None and login.uses_password:
        password = load_password(login)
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

class RemoteDrive:
    """One connection to a server. Its methods can be used by several threads at once."""

    def __init__(self, login: RemoteLogin, password: str | None = None, trusted_fingerprint: str | None = None) -> None:
        self.login = login
        self._client = _connect(login, password, trusted_fingerprint)
        self._sftp_lock = Lock()
        self._sftp_count = 0
        self._sftp_limit = SFTP_CHANNELS
        # An SFTP channel can only be used by one thread at a time. None means that one was closed.
        self._sftp_free: LifoQueue[paramiko.SFTPClient | None] = LifoQueue()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    @property
    def is_connected(self) -> bool:
        transport = self._client.get_transport()
        return transport is not None and transport.is_active()

    @property
    def fingerprint(self) -> str:
        """The fingerprint of the server's key."""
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
    def _sftp(self, path: str) -> Generator[paramiko.SFTPClient]:
        """Provides a channel, and turns all errors into OSErrors that mention the path."""
        sftp = None
        is_usable = False
        try:
            sftp = self._take_sftp()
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
        """Returns the absolute path without symbolic links. Relative paths start in the home folder of the user."""
        with self._sftp(path) as sftp:
            return posixpath.normpath(sftp.normalize(path))

    def get_entry(self, path: str) -> RemoteEntry:
        """Raises a FileNotFoundError if there is nothing at this path. Symbolic links are not followed."""
        with self._sftp(path) as sftp:
            return _to_entry(path, sftp.lstat(path))

    def is_missing(self, path: str) -> bool:
        """Whether there is no file at this path anymore. False if that cannot be determined, like without permission."""
        try:
            return not self.get_entry(path).is_file
        except (FileNotFoundError, NotADirectoryError):
            return True
        except PermissionError:
            return False

    def list_folder(self, path: str) -> list[RemoteEntry]:
        with self._sftp(path) as sftp:
            return [_to_entry(posixpath.join(path, item.filename), item) for item in sftp.listdir_attr(path)]

    def walk(
        self, folder: str, choose_folders: Callable[[str, list[RemoteEntry]], Iterable[RemoteEntry]], stopped: Event | None = None,
    ) -> Iterator[tuple[str, list[RemoteEntry]]]:
        """
        Lists a folder and the ones below it, several at once and therefore in no particular order.

        choose_folders gets each folder with its content and returns the folders in it to continue with.
        Folders below the first one that cannot be read, or have just been deleted, are left out.
        """
        executor = ThreadPoolExecutor(SFTP_CHANNELS, thread_name_prefix="remote-list")
        try:
            pending: dict[Future[list[RemoteEntry]], str] = {executor.submit(self.list_folder, folder): folder}
            while pending:
                done, _ = wait(pending, STOP_INTERVAL, FIRST_COMPLETED)
                if stopped is not None and stopped.is_set():
                    raise StoppedError
                for future in done:
                    path = pending.pop(future)
                    try:
                        entries = future.result()
                    except (FileNotFoundError, PermissionError):
                        if path == folder:
                            raise
                        continue
                    for entry in choose_folders(path, entries):
                        pending[executor.submit(self.list_folder, entry.path)] = entry.path
                    yield path, entries
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

    def download(self, path: str, target: Path) -> None:
        with self._sftp(path) as sftp:
            sftp.get(path, str(target))

    def remove_file(self, path: str) -> None:
        with self._sftp(path) as sftp:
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
                f"turn on SSH support in the Hetzner Console and use port {DEFAULT_PORT}."
            ) from error

    def _run(self, arguments: list[str]) -> tuple[int, str]:
        """Runs a command that has little output. Returns its exit code and error output."""
        channel = self._start_command(arguments)
        try:
            with channel.makefile("rb") as output, channel.makefile_stderr("rb") as errors:
                output.read()
                text = errors.read().decode(errors="replace").strip()
            exit_code = channel.recv_exit_status()
        finally:
            channel.close()
        self._transport()  # Otherwise a lost connection would look like the end of the command.
        return exit_code, text

    def check_commands(self, folder: str) -> None:
        """Raises a RemoteError if the server cannot hash files."""
        # Fails for a folder, but in a different way than an unknown command.
        exit_code, text = self._run(["sha256sum", "--", folder])
        if exit_code == 127:
            raise RemoteError(f"{self.login.host} cannot calculate hashes, because it has no sha256sum command. {text}")

    def hash_files(self, paths: list[str], stopped: Event | None = None) -> Iterator[tuple[str, str | None]]:
        """
        Lets the server calculate the SHA-256 hashes of files. Yields each path with its hash as soon as it is known.

        The hash is None if the file does not exist anymore. If other files could not be hashed, a HashError is raised
        after all the others are done.
        """
        # Several commands run at once. They pass on their results through the queue, and at last None or an error.
        results: SimpleQueue[tuple[str, str | None] | Exception | None] = SimpleQueue()
        closing = Event()
        channels: set[paramiko.Channel] = set()
        failed: list[tuple[str, str]] = []
        has_worked = Event()

        def hash_batch(batch: list[str]) -> None:
            channel = self._start_command(["sha256sum", "--", *batch])
            channels.add(channel)
            remaining = set(batch)
            try:
                if closing.is_set():
                    return
                with channel.makefile("rb") as output, channel.makefile_stderr("rb") as errors:
                    for line in output:
                        parsed = parse_hash_line(line.decode(errors="replace").removesuffix("\n"))
                        # Matched by path, so a hash can never be assigned to the wrong file.
                        if parsed is not None and parsed[0] in remaining:
                            remaining.remove(parsed[0])
                            has_worked.set()
                            results.put(parsed)
                    text = errors.read().decode(errors="replace").strip()
            finally:
                channels.discard(channel)
                channel.close()
            if closing.is_set():
                return
            self._transport()  # Otherwise files would be missing because the connection was lost.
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
            path, text = failed[0]
            more = f" and {len(failed) - 1:,} more files" if len(failed) > 1 else ""
            raise HashError(f"The server could not hash {path}{more}. {text}".rstrip())

    def hash_file(self, path: str) -> str:
        for _, digest in self.hash_files([path]):
            if digest is not None:
                return digest
        raise FileNotFoundError(errno.ENOENT, "No such file on the server", path)

    # Deleting folders

    def remove_folder(self, path: str) -> None:
        """Deletes a folder with everything in it. Symbolic links are deleted, but not what they point to."""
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
            with self._sftp(folder) as sftp:
                sftp.rmdir(folder)

def _to_entry(path: str, attributes: paramiko.SFTPAttributes) -> RemoteEntry:
    return RemoteEntry(path, attributes.st_mode or 0, attributes.st_size or 0, attributes.st_mtime or 0)

class RemoteDrives:
    """Keeps the connections for work on many files, so that each server is only connected to once."""

    def __init__(self) -> None:
        self._drives: dict[RemoteLogin, RemoteDrive] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        for drive in self._drives.values():
            drive.close()

    def get(self, login: RemoteLogin) -> RemoteDrive:
        """Returns the connection to a server. Connects again if it was lost."""
        drive = self._drives.get(login)
        if drive is None or not drive.is_connected:
            drive = self._drives[login] = RemoteDrive(login)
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
    with RemoteDrive(login, password, trusted_fingerprint) as drive:
        try:
            folder = drive.resolve(path)
            is_folder = drive.get_entry(folder).is_folder
        except FileNotFoundError as error:
            raise RemoteError(f"The folder {path} does not exist on {login.host}.") from error
        if not is_folder or not PurePosixPath(folder).is_absolute():
            raise RemoteError(f"{path} is not a folder on {login.host}.")
        drive.check_commands(folder)
    if password is not None:
        save_password(login, password)
    return folder
