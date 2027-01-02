"""Finds out how a file of a source can be shown in the web app, and reads the beginning of text files."""

import codecs
from dataclasses import dataclass
from pathlib import Path
import stat
from typing import Literal

from filemanager.browser import check_folder, join_path
from filemanager.entities import Source
from filemanager.filetypes import get_suffix
from filemanager.remotedrive import RemoteDrive

MAX_TEXT_BYTES = 512 * 1024
"""How much of a text file is shown. Browsers get slow with very long texts."""

PreviewKind = Literal["image", "pdf", "video", "audio", "text", "none"]

# What browsers can show by themselves. Only some of them support TIFF and HEIC images and all kinds of videos, so the
# page has to expect that it does not work. Nothing in here may run scripts when it is opened directly, except for SVG,
# which the server has to prevent.
MEDIA_TYPES: dict[str, tuple[PreviewKind, str]] = {
    ".apng": ("image", "image/apng"),
    ".avif": ("image", "image/avif"),
    ".bmp": ("image", "image/bmp"),
    ".gif": ("image", "image/gif"),
    ".heic": ("image", "image/heic"),
    ".heif": ("image", "image/heif"),
    ".ico": ("image", "image/x-icon"),
    ".jpeg": ("image", "image/jpeg"),
    ".jpg": ("image", "image/jpeg"),
    ".png": ("image", "image/png"),
    ".svg": ("image", "image/svg+xml"),
    ".tif": ("image", "image/tiff"),
    ".tiff": ("image", "image/tiff"),
    ".webp": ("image", "image/webp"),
    ".pdf": ("pdf", "application/pdf"),
    ".3gp": ("video", "video/3gpp"),
    ".m4v": ("video", "video/mp4"),
    ".mkv": ("video", "video/x-matroska"),
    ".mov": ("video", "video/quicktime"),
    ".mp4": ("video", "video/mp4"),
    ".ogv": ("video", "video/ogg"),
    ".webm": ("video", "video/webm"),
    ".aac": ("audio", "audio/aac"),
    ".flac": ("audio", "audio/flac"),
    ".m4a": ("audio", "audio/mp4"),
    ".mp3": ("audio", "audio/mpeg"),
    ".oga": ("audio", "audio/ogg"),
    ".ogg": ("audio", "audio/ogg"),
    ".opus": ("audio", "audio/ogg"),
    ".wav": ("audio", "audio/wav"),
}

@dataclass
class Preview:
    kind: PreviewKind
    """"none" means that the file cannot be shown."""
    size_bytes: int
    modified: float
    """Seconds since 1970."""
    text: str = ""
    is_truncated: bool = False
    """Whether the text is only the beginning of the file."""

def get_media_type(name: str) -> tuple[PreviewKind, str] | None:
    """Returns how browsers show a file with this name, and its media type. None if they cannot, or if it is a text."""
    return MEDIA_TYPES.get(get_suffix(name))

def find_local_file(source: Source, folder: str, name: str) -> Path:
    """
    Returns the path of a file on this computer. Raises an OSError if it is gone or not a file.

    Links to files are indexed too, so they can be opened, but only if they do not lead out of the source.
    """
    path = Path(check_folder(source, folder, None)) / name
    join_path(source, folder, name)  # Checks the name.
    try:
        target = path.resolve(strict=True)
    except FileNotFoundError as error:
        raise FileNotFoundError(f"{path} does not exist anymore.") from error
    if not target.is_relative_to(Path(source.path).resolve()):
        raise OSError(f"{path} is a link to a file outside of the source, so it cannot be opened.")
    # Also keeps pipes from being opened, which would wait forever.
    if not target.is_file():
        raise OSError(f"{path} is not a file.")
    return target

def read_preview(source: Source, folder: str, name: str, drive: RemoteDrive | None) -> Preview:
    """Describes a file, with its text if it is one. The drive is the connection to the server if the source is remote."""
    media = get_media_type(name)
    data = b""
    if drive is None:
        target = find_local_file(source, folder, name)
        state = target.stat()
        preview = Preview("none", state.st_size, state.st_mtime)
        if media is None:
            with target.open("rb") as file:
                data = file.read(MAX_TEXT_BYTES)
    else:
        check_folder(source, folder, drive)
        path = join_path(source, folder, name)
        entry = drive.get_entry(path)
        if not stat.S_ISREG(entry.mode):
            raise OSError(f"{path} is not a file.")
        preview = Preview("none", entry.size_bytes, entry.modified)
        if media is None:
            data = _read_start(drive, path, entry.size_bytes)
    if media is not None:
        preview.kind = media[0]
        return preview
    is_truncated = preview.size_bytes > len(data)
    text = decode_text(data, is_truncated)
    if text is not None:
        preview.kind, preview.text, preview.is_truncated = "text", text, is_truncated
    return preview

def _read_start(drive: RemoteDrive, path: str, size: int) -> bytes:
    end = min(size, MAX_TEXT_BYTES)
    return b"".join(drive.read_file(path, 0, end)) if end else b""

def decode_text(data: bytes, is_truncated: bool = False) -> str | None:
    """Returns the text in the data, or None if it is something else. A character that is cut off at the end is ignored."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ["utf-16"]
    elif any(byte < 32 and byte not in b"\t\n\f\r\x1b" for byte in set(data)):
        return None  # Texts do not have control characters, but nearly all other files do.
    else:
        # Old files from Windows are not UTF-8.
        encodings = ["utf-8-sig", "cp1252"]
    for encoding in encodings:
        try:
            return codecs.getincrementaldecoder(encoding)().decode(data, final=not is_truncated)
        except UnicodeDecodeError:
            continue
    return None
