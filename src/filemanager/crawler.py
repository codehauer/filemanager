from collections.abc import Callable
from pathlib import Path
import hashlib
from sqlite3 import Connection

from filemanager.database import add_file, file_exists
from filemanager.entities import File, Source
from filemanager.ocr import get_image_text, is_image
from filemanager.pdf import get_pdf_text, is_pdf

ProgressCallback = Callable[[int, int], None]
"""Called with (files done, total files) while indexing."""

MAX_FILE_SIZE = 104857600

def extract_text(path: Path, source: Source) -> str | None:
    """Returns the text of a PDF or, if OCR is enabled for the source, of an image. None for all other files."""
    if is_pdf(path):
        return get_pdf_text(path)
    if source.ocr_enabled and is_image(path):
        return get_image_text(path)
    return None

def index_files(connection: Connection, source: Source, on_progress: ProgressCallback | None = None) -> None:
    if source.id is None:
        raise ValueError("source must be saved with add_source before indexing")

    # Collect the files first so the total is known and progress can be reported.
    source_path = Path(source.path)
    paths = [path for path in source_path.rglob("*") if path.is_file() and path.stat().st_size <= MAX_FILE_SIZE ]
    total = len(paths)
    if on_progress is not None:
        on_progress(0, total)

    with connection:
        for done, path in enumerate(paths, start=1):
            if not file_exists(connection, source.id, str(path)):
                with open(path, "rb") as f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()

                text_content = extract_text(path, source)

                add_file(connection, File(id=None, source_id=source.id, path=str(path), size_bytes=path.stat().st_size, hash=digest, text_content=text_content))

            if on_progress is not None:
                on_progress(done, total)
