from collections import Counter
from dataclasses import dataclass, field
from typing import Literal, Optional

@dataclass
class File:
    id: Optional[int]
    source_id: int
    path: str
    size_bytes: int
    hash: str
    text_content: Optional[str] = None

@dataclass
class Folder(File):
    """
    A folder that has identical copies. Can be listed and selected like a file.

    Its size and hash stand for everything in it, and its id is not one of the index.
    """
    file_count: int = 0

@dataclass
class FolderGroup:
    """Folders that are identical, except for names."""
    folders: list[Folder]
    names_differ: bool
    """Whether files or folders in them have different names."""
    is_development: bool
    """Whether one of them belongs to a development tool, like node_modules, so that deleting it could break something."""

    @property
    def size_bytes(self) -> int:
        """The size of each of them."""
        return self.folders[0].size_bytes

    @property
    def file_count(self) -> int:
        return self.folders[0].file_count

@dataclass
class DeletionResult:
    """What happened to files that should be deleted."""
    deleted: list[File] = field(default_factory=list[File])
    kept: list[tuple[File, str]] = field(default_factory=list[tuple[File, str]])
    """The files that were not deleted, each with the reason."""

@dataclass
class SearchResult:
    file: File
    snippet: list[tuple[str, bool]]
    """The text around the matches, split into parts. The flag tells whether a part is a match."""

class StoppedError(Exception):
    """Work was stopped before it was done, because the app is being quit."""

RemoteProtocol = Literal["ssh", "webdav"]
"""How a server is accessed. WebDAV is only supported for Nextcloud, like a Hetzner Storage Share."""

@dataclass(frozen=True)
class RemoteLogin:
    """How to log in to a server."""
    host: str
    port: int
    username: str
    uses_password: bool = field(default=False, compare=False)
    """Whether the password in the keyring of the system is used instead of an SSH key."""
    protocol: RemoteProtocol = "ssh"

    def __str__(self) -> str:
        return f"{self.username}@{self.host}"

@dataclass
class Source:
    id: Optional[int]
    name: str
    path: str
    """The absolute path of the folder, on the server if the source is remote."""
    ocr_enabled: bool = True
    """Whether to read text in images. For remote sources also in PDFs, since both have to be downloaded for it."""
    remote: RemoteLogin | None = None
    """The server with the folder, or None if it is on this computer."""

    @property
    def location(self) -> str:
        """The folder as it is shown to the user."""
        return self.path if self.remote is None else f"{self.remote}:{self.path}"

@dataclass
class FileTypeStats:
    """How many files of one type, like pictures, a source has."""
    name: str
    file_count: int = 0
    size_bytes: int = 0
    suffixes: Counter[str] = field(default_factory=Counter[str])
    """Number of files with each extension. Files without one are counted under an empty string."""

@dataclass
class DevFolder:
    """A folder on disk that a development tool created, like node_modules."""
    path: str
    name: str
    file_count: int
    size_bytes: int

@dataclass
class EmptyFolder:
    """A folder on disk that contains nothing, or only other empty folders."""
    path: str
    subfolder_count: int
    """How many folders there are in it, on all levels."""

@dataclass
class EmptyFolderDeletionResult:
    deleted: list[EmptyFolder] = field(default_factory=list[EmptyFolder])
    failed: list[tuple[EmptyFolder, str]] = field(default_factory=list[tuple[EmptyFolder, str]])
    """The ones that were not deleted, or only partly, each with the reason."""

ItemKind = Literal["folder", "file", "link", "other"]
"""What something in a folder is. Symbolic links are not followed, and others are for example sockets."""

@dataclass
class FolderItem:
    """Something directly in a folder that is browsed."""
    name: str
    kind: ItemKind
    size_bytes: int
    """Has no meaning for folders."""
    modified: float
    """Seconds since 1970."""

@dataclass
class FolderContent:
    items: list[FolderItem]
    unreadable_count: int = 0
    """How many files and folders were left out, because their names are not valid UTF-8."""

@dataclass
class ItemDeletionResult:
    """What happened to files and folders that should be deleted, each given by its name."""
    deleted: list[str] = field(default_factory=list[str])
    failed: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    """The ones that were not deleted, or only partly, each with the reason."""

@dataclass
class DvdTitle:
    """One video on a DVD, like the film, an episode or a trailer."""
    number: int
    seconds: float
    audio_count: int

@dataclass
class Dvd:
    """A folder on disk that contains a VIDEO_TS folder."""
    path: str
    size_bytes: int = 0
    titles: list[DvdTitle] = field(default_factory=list[DvdTitle])
    unreadable_titles: int = 0
    error: str | None = None
    """Why the DVD cannot be converted, or None if it can."""
    all_titles: bool = False
    """Whether to convert all titles instead of only the longest one."""

    @property
    def chosen_titles(self) -> list[DvdTitle]:
        if self.all_titles or not self.titles:
            return self.titles
        return [max(self.titles, key=lambda title: title.seconds)]

@dataclass
class IndexResult:
    """What an indexing run changed in the index."""
    added_files: int
    added_bytes: int
    removed_files: int

@dataclass
class IndexSummary:
    """What is reported about a finished indexing run."""
    added_files: int
    added_bytes: int
    removed_files: int
    total_files: int
    total_bytes: int
    duplicate_files: int
    """All files that exist more than once, including the first copy."""
    duplicate_groups: int
    seconds: float

DEFAULT_NTFY_SERVER = "https://ntfy.sh"

@dataclass
class NtfySettings:
    topic: str = ""
    """Notifications are turned off while this is empty."""
    server_url: str = DEFAULT_NTFY_SERVER
