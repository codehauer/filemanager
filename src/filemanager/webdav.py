"""
Access to files in a Nextcloud over WebDAV, like on a Hetzner Storage Share.

Nextcloud can hash files itself, so that they do not have to be downloaded. That is not part of WebDAV, so other servers
do not work.
"""

import base64
from collections.abc import Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import errno
import hashlib
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from pathlib import Path
import posixpath
from queue import Empty, LifoQueue, SimpleQueue
import re
import shlex
import socket
import ssl
import stat
from threading import Event, Lock
from typing import cast
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from filemanager.entities import RemoteLogin, StoppedError
from filemanager.remotedrive import STOP_INTERVAL, ChooseFolders, RemoteDrive, RemoteEntry, RemoteError, create_hash_error
from filemanager.remotelog import remote_log

DAV_PATH = "/remote.php/dav/"

HASH_THREADS = 4

CONNECT_TIMEOUT = 20
REQUEST_TIMEOUT = 60
# Nothing is sent while the server hashes a file or deletes a folder, and both can take minutes.
LONG_TIMEOUT = 900
# The server may collect all files before it starts to answer. If that takes longer, the folders are listed one by one.
LIST_TIMEOUT = 300

MAX_FAILURES = 10
"""After so many files that could not be hashed, without a single one that worked, the others are not tried."""

CHUNK_SIZE = 1024 * 1024

HASH_FEATURE = "nextcloud-checksum-update"

class LoginError(RemoteError):
    """The server refused the user name or password, or does not accept more requests for now."""

class StatusError(RemoteError):
    """The server answered a request with an error."""

# Reading answers

_DAV = "{DAV:}"
_OWNCLOUD = "{http://owncloud.org/ns}"
_NEXTCLOUD = "{http://nextcloud.org/ns}"

_LIST_BODY = b"""<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getcontentlength/><d:getlastmodified/></d:prop></d:propfind>"""

_STORAGE_BODY = b"""<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" xmlns:nc="http://nextcloud.org/ns">
<d:prop><oc:id/><oc:fileid/><nc:mount-type/><nc:is-mount-root/></d:prop></d:propfind>"""

_USER_BODY = b"""<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>"""

@dataclass(frozen=True)
class _Storage:
    """Where Nextcloud keeps a file."""
    id: str
    """The number of the file, followed by the id of the Nextcloud."""
    file_id: str
    mount_type: str | None
    """Empty for the user's own files. None if the server does not tell."""
    is_mount_root: bool

def parse_properties(chunks: Iterable[bytes]) -> Iterator[tuple[str, dict[str, ElementTree.Element]]]:
    """
    Reads the path of each file in the answer to a PROPFIND request, with the properties that it has.

    The answer is read in parts, since it can be very long. Raises a RemoteError at the end if it is not complete.
    """
    parser: ElementTree.XMLPullParser[ElementTree.Element] = ElementTree.XMLPullParser(["start", "end"])
    root: ElementTree.Element | None = None
    try:
        for chunk in chunks:
            parser.feed(chunk)
            # The types of the elements depend on the events, which the type checker does not know.
            for event, element in cast(Iterator[tuple[str, ElementTree.Element]], parser.read_events()):
                if root is None:
                    root = element
                if event == "end" and element.tag == f"{_DAV}response":
                    yield _parse_response(element)
                    root.clear()  # Otherwise everything would stay in memory.
        parser.close()
    except ElementTree.ParseError as error:
        raise RemoteError(f"The server sent an answer that is not complete or could not be read: {error}") from error

def _parse_response(response: ElementTree.Element) -> tuple[str, dict[str, ElementTree.Element]]:
    try:
        path = unquote(urlsplit(response.findtext(f"{_DAV}href", "").strip()).path, errors="strict")
    except ValueError as error:
        raise RemoteError("The server sent a name that is not valid UTF-8.") from error
    properties: dict[str, ElementTree.Element] = {}
    for group in response.iterfind(f"{_DAV}propstat"):
        if " 200 " in group.findtext(f"{_DAV}status", "") + " ":
            properties.update((item.tag, item) for item in group.iterfind(f"{_DAV}prop/*"))
    return path, properties

def to_entry(path: str, properties: dict[str, ElementTree.Element]) -> RemoteEntry:
    kind = properties.get(f"{_DAV}resourcetype")
    if kind is None:
        raise RemoteError(f"The server did not tell what {path} is.")
    is_folder = kind.find(f"{_DAV}collection") is not None
    try:
        modified = int(parsedate_to_datetime(_get_text(properties, f"{_DAV}getlastmodified")).timestamp())
    except ValueError:
        modified = 0
    if is_folder:
        return RemoteEntry(path, stat.S_IFDIR, 0, modified)
    size = _get_text(properties, f"{_DAV}getcontentlength")
    if not size.isdecimal():
        raise RemoteError(f"The server did not tell the size of {path}.")
    return RemoteEntry(path, stat.S_IFREG, int(size), modified)

def _get_text(properties: dict[str, ElementTree.Element], name: str) -> str:
    element = properties.get(name)
    return "" if element is None else (element.text or "").strip()

def parse_checksum(header: str | None) -> str | None:
    """Reads the hash from the header that Nextcloud answers with, like SHA256:e3b0c4…"""
    match = re.fullmatch(r"SHA256:([0-9a-f]{64})", (header or "").strip(), re.IGNORECASE)
    return match[1].lower() if match else None

def _read_message(data: bytes) -> str:
    """Returns the explanation in an error page of Nextcloud, or nothing if there is none."""
    try:
        return (ElementTree.fromstring(data).findtext("{http://sabredav.org/ns}message") or "").strip()
    except ElementTree.ParseError:
        return ""

class WebDavDrive(RemoteDrive):
    """The files of one user in a Nextcloud. Their paths start with a slash, which is the folder with everything."""

    def __init__(self, login: RemoteLogin, password: str) -> None:
        super().__init__(login)
        token = base64.b64encode(f"{login.username}:{password}".encode()).decode()
        self._headers = {"Authorization": f"Basic {token}", "User-Agent": "filemanager"}
        # Checks the certificate of the server.
        self._context = ssl.create_default_context()
        self._lock = Lock()
        self._is_closed = False
        self._connections: set[HTTPSConnection] = set()
        # Each connection can only be used for one request at a time.
        self._free: LifoQueue[HTTPSConnection] = LifoQueue()
        self._instance_id: str | None = None
        try:
            self._files_path = f"{DAV_PATH}files/{self._find_user_id()}"
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._is_closed = True
            connections = list(self._connections)
            self._connections.clear()
        for connection in connections:
            connection.close()

    @property
    def is_connected(self) -> bool:
        """Every request can open a new connection, so there is nothing that could get lost."""
        return not self._is_closed

    @property
    def fingerprint(self) -> str:
        if self._instance_id is None:
            instance_id = self._get_storage("/").id.lstrip("0123456789")
            if not instance_id:
                raise RemoteError(f"{self.login.host} did not tell its id.")
            self._instance_id = instance_id
        return self._instance_id

    def _find_user_id(self) -> str:
        """Checks the login. The id of a user can be different from the name, for example when logging in by email."""
        try:
            answer = self._propfind(DAV_PATH, _USER_BODY, 0, DAV_PATH)
        except FileNotFoundError as error:
            raise RemoteError(f"No Nextcloud was found at https://{self.login.host}.") from error
        for _, properties in answer:
            principal = properties.get(f"{_DAV}current-user-principal")
            href = None if principal is None else principal.findtext(f"{_DAV}href")
            match = re.search(r"/principals/users/([^/]+)/?$", href or "")
            if match:
                return unquote(match[1])
        raise RemoteError(f"{self.login.host} did not answer like a Nextcloud.")

    # Requests

    def _take_connection(self, use_new: bool) -> tuple[HTTPSConnection, bool]:
        """Returns a connection and whether it was used before."""
        if not use_new:
            try:
                return self._free.get_nowait(), True
            except Empty:
                pass
        connection = HTTPSConnection(self.login.host, self.login.port, timeout=CONNECT_TIMEOUT, context=self._context)
        with self._lock:
            if self._is_closed:
                raise RemoteError(f"The connection to {self.login.host} was closed.")
            self._connections.add(connection)
        return connection, False

    def _drop_connection(self, connection: HTTPSConnection) -> None:
        with self._lock:
            self._connections.discard(connection)
        connection.close()

    def _send(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float, active: set[HTTPSConnection] | None,
    ) -> tuple[HTTPSConnection, HTTPResponse]:
        # Sending something twice must not matter if it was done although the answer got lost, so deleting is never repeated.
        use_new = method == "DELETE"
        while True:
            connection, was_used = self._take_connection(use_new)
            if active is not None:
                active.add(connection)
            try:
                if connection.sock is None:
                    connection.connect()
                assert connection.sock is not None
                connection.sock.settimeout(timeout)
                connection.request(method, url, body, {**self._headers, **headers})
                return connection, connection.getresponse()
            except BaseException as error:
                was_interrupted = active is not None and connection not in active
                if active is not None:
                    active.discard(connection)
                self._drop_connection(connection)
                # Servers close connections that were not used for a while, which is only noticed now.
                if was_used and not was_interrupted and isinstance(error, (ConnectionError, ssl.SSLEOFError)):
                    use_new = True
                    continue
                raise

    @contextmanager
    def _request(
        self, method: str, url_path: str, shown_path: str, headers: dict[str, str] | None = None, body: bytes | None = None,
        timeout: float = REQUEST_TIMEOUT, active: set[HTTPSConnection] | None = None, note: str = "",
    ) -> Generator[HTTPResponse]:
        """
        Sends a request and provides the answer. Turns all errors into OSErrors that mention the path.

        The connection is in active while it is used, so that others can interrupt it. They have to remove it from there.
        """
        connection = None
        is_usable = False
        try:
            with remote_log.record(str(self.login), f"{method} {shlex.quote(shown_path)}{note}"):
                connection, response = self._send(method, quote(url_path, safe="/"), headers or {}, body, timeout, active)
                if not 200 <= response.status < 300:
                    self._raise_status(response, shown_path)
                yield response
                # A connection can only be used again once the whole answer was read.
                response.read()
                is_usable = not response.will_close
        except TimeoutError as error:
            raise RemoteError(f"{shown_path}: {self.login.host} took too long to answer.") from error
        except ssl.SSLCertVerificationError as error:
            raise RemoteError(f"The certificate of {self.login.host} is not valid: {error.verify_message}") from error
        except HTTPException as error:
            raise RemoteError(f"The connection to {self.login.host} was lost. ({error or type(error).__name__})") from error
        except OSError as error:
            if isinstance(error, (RemoteError, FileNotFoundError, PermissionError)):
                raise
            raise RemoteError(f"The connection to {self.login.host} failed: {error or type(error).__name__}") from error
        finally:
            if connection is not None:
                if active is not None:
                    active.discard(connection)
                if is_usable:
                    self._free.put(connection)
                else:
                    self._drop_connection(connection)

    def _raise_status(self, response: HTTPResponse, path: str) -> None:
        status = response.status
        message = _read_message(response.read(65536))
        if status == 401:
            raise LoginError(
                f"{self.login.host} refused the login. Check the user name, and use an app password, which you can create "
                "in Nextcloud in the security settings of your account."
            )
        if status == 429:
            raise LoginError(f"{self.login.host} does not accept more requests for now. Try again in a few minutes.")
        if status == 404:
            raise FileNotFoundError(errno.ENOENT, "No such file on the server", path)
        if status == 403:
            raise PermissionError(errno.EACCES, message or "Permission denied", path)
        if 300 <= status < 400:
            message = f"It redirects to {response.getheader('Location', 'another address')}."
        raise StatusError(f"{path}: {self.login.host} answered with error {status}. {message}".rstrip())

    def _propfind(self, url_path: str, body: bytes, depth: int, shown_path: str) -> list[tuple[str, dict[str, ElementTree.Element]]]:
        return list(self._iterate_propfind(url_path, body, str(depth), shown_path))

    def _iterate_propfind(
        self, url_path: str, body: bytes, depth: str, shown_path: str, timeout: float = REQUEST_TIMEOUT,
        active: set[HTTPSConnection] | None = None, note: str = "",
    ) -> Iterator[tuple[str, dict[str, ElementTree.Element]]]:
        headers = {"Depth": depth, "Content-Type": "application/xml; charset=utf-8"}
        with self._request("PROPFIND", url_path, shown_path, headers, body, timeout, active, note) as response:
            if response.status != 207:
                raise StatusError(f"{shown_path}: {self.login.host} did not answer like a WebDAV server.")
            yield from parse_properties(iter(lambda: response.read(CHUNK_SIZE), b""))

    # Files and folders

    def _to_url_path(self, path: str) -> str:
        # Never sends something like /../, which the server could understand as the files of someone else.
        if not path.startswith("/") or posixpath.normpath(path) != path:
            raise RemoteError(f"{path} is not a valid path.")
        return self._files_path + path

    def _to_path(self, url_path: str) -> str:
        """The opposite of _to_url_path."""
        if not url_path.startswith(f"{self._files_path}/") and url_path != self._files_path:
            raise RemoteError(f"The server answered with a file of someone else: {url_path}")
        return self.resolve(url_path.removeprefix(self._files_path))

    def resolve(self, path: str) -> str:
        # There are no symbolic links.
        return posixpath.normpath("/" + path.strip("/"))

    def _list(self, path: str, depth: int) -> dict[str, dict[str, ElementTree.Element]]:
        """Returns the properties of a path and, with a depth of 1, of everything directly in it."""
        items: dict[str, dict[str, ElementTree.Element]] = {}
        for url_path, properties in self._propfind(self._to_url_path(path), _LIST_BODY, depth, path):
            found = self._to_path(url_path)
            if found != path and posixpath.dirname(found) != path:
                raise RemoteError(f"The server answered with a file that is not in {path}.")
            items[found] = properties
        if path not in items:
            raise RemoteError(f"The server did not answer with {path}.")
        return items

    def get_entry(self, path: str) -> RemoteEntry:
        return to_entry(path, self._list(path, 0)[path])

    def list_folder(self, path: str) -> list[RemoteEntry]:
        items = self._list(path, 1)
        if not to_entry(path, items.pop(path)).is_folder:
            raise FileNotFoundError(errno.ENOENT, "No such folder on the server", path)
        return [to_entry(found, properties) for found, properties in items.items()]

    def walk(
        self, folder: str, choose_folders: ChooseFolders, stopped: Event | None = None,
    ) -> Iterator[tuple[str, list[RemoteEntry]]]:
        try:
            content = self._list_everything(folder, stopped)
        except LoginError:
            raise
        except OSError:
            # It takes too long, or the server does not allow it. A single folder that cannot be read is enough for that.
            # The console shows the error.
            yield from super().walk(folder, choose_folders, stopped)
            return
        remaining = [folder]
        while remaining:
            path = remaining.pop()
            entries = content.pop(path)
            remaining.extend(entry.path for entry in choose_folders(path, entries))
            yield path, entries

    def _list_everything(self, folder: str, stopped: Event | None) -> dict[str, list[RemoteEntry]]:
        """Returns the content of a folder and of all folders below it with a single request, or raises an OSError."""
        active: set[HTTPSConnection] = set()
        # In another thread, because the server can take minutes to answer.
        with ThreadPoolExecutor(1, thread_name_prefix="remote-list") as executor:
            future = executor.submit(self._request_everything, folder, active)
            while not wait([future], STOP_INTERVAL).done:
                if stopped is not None and stopped.is_set():
                    for connection in list(active):
                        active.discard(connection)
                        _interrupt(connection)
                    raise StoppedError
            return future.result()

    def _request_everything(self, folder: str, active: set[HTTPSConnection]) -> dict[str, list[RemoteEntry]]:
        content: dict[str, list[RemoteEntry]] = {}
        for url_path, properties in self._iterate_propfind(
            self._to_url_path(folder), _LIST_BODY, "infinity", folder, LIST_TIMEOUT, active, " (with all subfolders)",
        ):
            entry = to_entry(self._to_path(url_path), properties)
            # Each folder comes before its content, and the first one before everything else.
            if entry.path != folder:
                siblings = content.get(posixpath.dirname(entry.path))
                if siblings is None:
                    raise RemoteError(f"The server answered with {entry.path}, but not with the folder it is in.")
                siblings.append(entry)
            if entry.is_folder:
                content[entry.path] = []
        if folder not in content:
            raise RemoteError(f"The server did not answer with the folder {folder}.")
        # Some servers only list the first folder, which looks as if all the others were empty.
        if len(content) > 1 and not any(entries for path, entries in content.items() if path != folder):
            raise RemoteError(f"The server only listed {folder} itself.")
        return content

    def _read_file(
        self, path: str, note: str = "", active: set[HTTPSConnection] | None = None, byte_range: str | None = None,
    ) -> Iterator[bytes]:
        """Downloads a file, or a range of it like 0-99, in parts. Raises a RemoteError at the end if it is not complete."""
        headers = None if byte_range is None else {"Range": f"bytes={byte_range}"}
        with self._request("GET", self._to_url_path(path), path, headers, active=active, note=note) as response:
            length = response.getheader("Content-Length")
            if byte_range is not None and response.status != 206:
                raise StatusError(f"{path} could not be opened, because the server cannot send parts of files.")
            if response.status not in (200, 206) or (length is None and not response.chunked):
                raise StatusError(f"{path} could not be downloaded, because the server did not tell its size.")
            count = 0
            while chunk := response.read(CHUNK_SIZE):
                count += len(chunk)
                yield chunk
            # If the connection is lost, this looks like the end of the file.
            if length is not None and count != int(length):
                raise RemoteError(f"{path} could not be downloaded completely.")

    def download(self, path: str, target: Path) -> None:
        with target.open("wb") as file:
            for chunk in self._read_file(path):
                file.write(chunk)

    def read_file(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        is_complete = start == 0 and end is None
        yield from self._read_file(path, byte_range=None if is_complete else f"{start}-{'' if end is None else end - 1}")

    def remove_file(self, path: str) -> None:
        # Nextcloud would also delete a folder with everything in it.
        if not self.get_entry(path).is_file:
            raise RemoteError(f"{path} is not a file anymore.")
        with self._request("DELETE", self._to_url_path(path), path):
            pass

    def remove_folder(self, path: str) -> None:
        if path == "/" or not self.get_entry(path).is_folder:
            raise RemoteError(f"{path} is not a folder that can be deleted.")
        with self._request("DELETE", self._to_url_path(path), path, timeout=LONG_TIMEOUT):
            pass

    def remove_empty_folder(self, path: str) -> None:
        # Nextcloud would also delete a folder with everything in it.
        if self.list_folder(path):
            raise RemoteError(f"{path} is not empty.")
        self.remove_folder(path)

    # Hashing

    def check_hashing(self, folder: str) -> None:
        with self._request("OPTIONS", self._to_url_path(folder), folder) as response:
            features = {feature.strip() for feature in response.getheader("DAV", "").split(",")}
        if HASH_FEATURE not in features:
            raise RemoteError(f"{self.login.host} cannot calculate hashes. It needs a newer version of Nextcloud.")

    def hash_files(self, paths: list[str], stopped: Event | None = None) -> Iterator[tuple[str, str | None]]:
        """
        Files that the server cannot hash, like very large ones that take it too long, are downloaded and hashed here.
        """
        results: SimpleQueue[tuple[str, str | None | Exception]] = SimpleQueue()
        closing = Event()
        active: set[HTTPSConnection] = set()

        def hash_file(path: str) -> None:
            if closing.is_set():
                return
            try:
                results.put((path, self._hash_file(path, active, closing)))
            except FileNotFoundError:
                results.put((path, None))
            except Exception as error:
                results.put((path, error))

        failed: list[tuple[str, str]] = []
        has_worked = False
        executor = ThreadPoolExecutor(HASH_THREADS, thread_name_prefix="remote-hash")
        try:
            for path in paths:
                executor.submit(hash_file, path)
            remaining = len(paths)
            while remaining:
                if stopped is not None and stopped.is_set():
                    raise StoppedError
                try:
                    path, result = results.get(timeout=STOP_INTERVAL)
                except Empty:
                    continue
                remaining -= 1
                if isinstance(result, (StatusError, PermissionError)):
                    failed.append((path, result.strerror or str(result)))
                    if not has_worked and len(failed) >= MAX_FAILURES:
                        # Most likely nothing works, for example because of maintenance.
                        raise RemoteError(f"{self.login.host} could not hash any files. {failed[0][1]}")
                elif isinstance(result, OSError):
                    raise result
                elif isinstance(result, Exception):
                    raise RemoteError(f"The connection to {self.login.host} failed: {result}") from result
                else:
                    has_worked = has_worked or result is not None
                    yield path, result
        finally:
            # Ends requests that are still running, since a large file could take minutes.
            closing.set()
            for connection in list(active):
                active.discard(connection)
                _interrupt(connection)
            executor.shutdown(wait=True, cancel_futures=True)

        if failed:
            raise create_hash_error(failed)

    def _hash_file(self, path: str, active: set[HTTPSConnection], closing: Event) -> str:
        url_path = self._to_url_path(path)
        try:
            with self._request(
                "PATCH", url_path, path, {"X-Recalculate-Hash": "sha256"}, timeout=LONG_TIMEOUT, active=active, note=" (hash)",
            ) as response:
                digest = parse_checksum(response.getheader("OC-Checksum"))
            if digest is not None:
                return digest
        except (LoginError, FileNotFoundError):
            raise
        except (RemoteError, PermissionError):
            # It takes too long, or the file was shared without the permission to change it, which hashing needs.
            pass
        hasher = hashlib.sha256()
        if closing.is_set():
            raise StoppedError
        for chunk in self._read_file(path, " (to hash it here)", active):
            if closing.is_set():
                raise StoppedError
            hasher.update(chunk)
        return hasher.hexdigest()

    # Finding out whether files are the same

    def _get_storage(self, path: str) -> _Storage:
        items = self._propfind(self._to_url_path(path), _STORAGE_BODY, 0, path)
        if len(items) != 1:
            raise RemoteError(f"The server did not answer with {path}.")
        properties = items[0][1]
        mount_type = f"{_NEXTCLOUD}mount-type"
        return _Storage(
            id=_get_text(properties, f"{_OWNCLOUD}id"),
            file_id=_get_text(properties, f"{_OWNCLOUD}fileid"),
            mount_type=_get_text(properties, mount_type) if mount_type in properties else None,
            is_mount_root=_get_text(properties, f"{_NEXTCLOUD}is-mount-root") == "true",
        )

    def is_from_elsewhere(self, path: str) -> bool:
        """Nextcloud can include other drives, like a Storage Box, and folders that were shared by other servers."""
        return self._get_storage(path).mount_type in (None, "external", "shared")

    def is_same_file(self, first: str, second: str) -> bool:
        if first == second:
            return True
        first_storage, second_storage = self._get_storage(first), self._get_storage(second)
        # Something that was shared can be in several places.
        if not first_storage.file_id or first_storage.file_id == second_storage.file_id:
            return True
        # Two external drives can be the same one, or a folder in it.
        are_external = all(storage.mount_type in (None, "external") for storage in (first_storage, second_storage))
        return are_external and self._find_mount(first, first_storage) != self._find_mount(second, second_storage)

    def _find_mount(self, path: str, storage: _Storage) -> str:
        """Returns the folder at which an external drive with this file is included."""
        while path != "/" and not storage.is_mount_root:
            path = posixpath.dirname(path)
            storage = self._get_storage(path)
        return path

def _interrupt(connection: HTTPSConnection) -> None:
    """Makes a thread that waits for an answer fail right away."""
    try:
        # Closing it would not wake up the thread.
        socket.socket.shutdown(connection.sock, socket.SHUT_RDWR)
    except (AttributeError, TypeError, OSError):
        pass  # It is not open, or not anymore.
