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
class Source:
    id: Optional[int]
    name: str
    path: str
    ocr_enabled: bool = True
