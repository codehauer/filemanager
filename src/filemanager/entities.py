from dataclasses import dataclass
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
