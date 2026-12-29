from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

@dataclass
class File:
    id: Optional[int]
    source_id: int
    path: str
    size_bytes: int
    hash: str
    text_content: Optional[str] = None

@dataclass
class SearchResult:
    file: File
    snippet: list[tuple[str, bool]]
    """The text around the matches, split into parts. The flag tells whether a part is a match."""

@dataclass
class Source:
    id: Optional[int]
    name: str
    path: str
    ocr_enabled: bool = True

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
