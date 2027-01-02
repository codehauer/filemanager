"""What all kinds of remote drives have in common, no matter how they are accessed."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
import errno
from pathlib import Path
import posixpath
import stat
from threading import Event
from types import TracebackType
from typing import Self

from filemanager.entities import RemoteLogin, StoppedError

LIST_THREADS = 4
"""How many folders are listed at once, if each one needs its own request."""

# How often to check whether to stop while waiting for the server, in seconds.
STOP_INTERVAL = 0.3

class RemoteError(OSError):
    """Something went wrong with the connection or on the server."""

class HashError(RemoteError):
    """The server could not hash some of the files."""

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

ChooseFolders = Callable[[str, list[RemoteEntry]], Iterable[RemoteEntry]]
"""Gets a folder with its content and returns the folders in it to continue with."""

def create_hash_error(failed: list[tuple[str, str]]) -> HashError:
    """Describes the files that could not be hashed, each given by its path and the reason."""
    path, text = failed[0]
    more = f" and {len(failed) - 1:,} more files" if len(failed) > 1 else ""
    return HashError(f"The server could not hash {path}{more}. {text}".rstrip())

class RemoteDrive(ABC):
    """A connection to a server. Its methods can be used by several threads at once and raise OSErrors."""

    def __init__(self, login: RemoteLogin) -> None:
        self.login = login

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self.close()

    @abstractmethod
    def close(self) -> None: ...

    @property
    @abstractmethod
    def is_connected(self) -> bool: ...

    @property
    @abstractmethod
    def fingerprint(self) -> str:
        """Identifies the server, even if it has several names. Can only be compared if the protocol is the same."""

    @abstractmethod
    def resolve(self, path: str) -> str:
        """Returns the absolute path without symbolic links. Relative paths start in the home folder of the user."""

    @abstractmethod
    def get_entry(self, path: str) -> RemoteEntry:
        """Raises a FileNotFoundError if there is nothing at this path. Symbolic links are not followed."""

    @abstractmethod
    def list_folder(self, path: str) -> list[RemoteEntry]: ...

    @abstractmethod
    def download(self, path: str, target: Path) -> None: ...

    @abstractmethod
    def read_file(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        """
        Downloads a file in parts, only as fast as they are used. Raises an OSError if it is not complete.

        With start and end, only the bytes from start up to, but not including, end are downloaded. There has to be at
        least one, and the file must not be shorter.
        """

    @abstractmethod
    def remove_file(self, path: str) -> None: ...

    @abstractmethod
    def remove_folder(self, path: str) -> None:
        """Deletes a folder with everything in it. Symbolic links are deleted, but not what they point to."""

    @abstractmethod
    def remove_empty_folder(self, path: str) -> None:
        """Deletes a folder, or raises an OSError if there is anything in it."""

    @abstractmethod
    def check_hashing(self, folder: str) -> None:
        """Raises a RemoteError if the server cannot hash files."""

    @abstractmethod
    def hash_files(self, paths: list[str], stopped: Event | None = None) -> Iterator[tuple[str, str | None]]:
        """
        Lets the server calculate the SHA-256 hashes of files. Yields each path with its hash as soon as it is known.

        The hash is None if the file does not exist anymore. If other files could not be hashed, a HashError is raised
        after all the others are done.
        """

    @abstractmethod
    def is_same_file(self, first: str, second: str) -> bool:
        """Whether two paths on this drive lead to the same file, or could do so."""

    def is_from_elsewhere(self, path: str) -> bool:
        """Whether the server itself gets a file from another place, where it could also be reached directly."""
        return False

    def is_missing(self, path: str) -> bool:
        """Whether there is no file at this path anymore. False if that cannot be determined, like without permission."""
        try:
            return not self.get_entry(path).is_file
        except (FileNotFoundError, NotADirectoryError):
            return True
        except PermissionError:
            return False

    def hash_file(self, path: str) -> str:
        for _, digest in self.hash_files([path]):
            if digest is not None:
                return digest
        raise FileNotFoundError(errno.ENOENT, "No such file on the server", path)

    def walk(
        self, folder: str, choose_folders: ChooseFolders, stopped: Event | None = None,
    ) -> Iterator[tuple[str, list[RemoteEntry]]]:
        """
        Lists a folder and the ones below it. Each folder comes after the one it is in, but otherwise in any order.

        choose_folders gets each folder with its content and returns the folders in it to continue with.
        Folders below the first one that cannot be read, or have just been deleted, are left out.
        """
        yield from self._walk_folders(folder, [folder], choose_folders, stopped)

    def _walk_folders(
        self, root: str, folders: list[str], choose_folders: ChooseFolders, stopped: Event | None,
    ) -> Iterator[tuple[str, list[RemoteEntry]]]:
        """Lists folders and the ones below them with one request for each, several at once."""
        executor = ThreadPoolExecutor(LIST_THREADS, thread_name_prefix="remote-list")
        try:
            pending: dict[Future[list[RemoteEntry]], str] = {executor.submit(self.list_folder, path): path for path in folders}
            while pending:
                done, _ = wait(pending, STOP_INTERVAL, FIRST_COMPLETED)
                if stopped is not None and stopped.is_set():
                    raise StoppedError
                for future in done:
                    path = pending.pop(future)
                    try:
                        entries = future.result()
                    except (FileNotFoundError, PermissionError):
                        if path == root:
                            raise
                        continue
                    for entry in choose_folders(path, entries):
                        pending[executor.submit(self.list_folder, entry.path)] = entry.path
                    yield path, entries
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
