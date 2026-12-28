from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
import hashlib
import os
from sqlite3 import Connection

from filemanager.database import add_file, get_file_paths
from filemanager.entities import File, Source
from filemanager.ocr import get_image_text, is_image
from filemanager.pdf import get_pdf_text, is_pdf

ProgressCallback = Callable[[int, int], None]
"""Called with (files done, total files) while indexing."""

MAX_FILE_SIZE = 104857600

# hashlib releases the GIL while hashing, so threads hash files on several cores at once.
WORKER_COUNT = os.process_cpu_count() or 1

# Only a few files per worker are queued at a time. Otherwise the workers would keep hashing
# the whole source after indexing was stopped, and keep the app from quitting until they are done.
QUEUED_FILES_PER_WORKER = 2

def extract_text(path: Path, source: Source) -> str | None:
    """Returns the text of a PDF or, if OCR is enabled for the source, of an image. None for all other files."""
    if is_pdf(path):
        return get_pdf_text(path)
    if source.ocr_enabled and is_image(path):
        return get_image_text(path)
    return None

def read_file(path: Path, source: Source) -> File:
    """
    Hashes a file and extracts its text. Runs in a worker thread, so it must not use the database.

    PDF and OCR text extraction take locks of their own, so only hashing really runs in parallel.
    """
    with open(path, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
        size_bytes = os.fstat(f.fileno()).st_size

    assert source.id is not None
    return File(id=None, source_id=source.id, path=str(path), size_bytes=size_bytes, hash=digest, text_content=extract_text(path, source))

def read_files(paths: list[Path], source: Source) -> Iterator[File]:
    """Reads the files in worker threads and yields them as they are done, not necessarily in the order of paths."""
    executor = ThreadPoolExecutor(max_workers=WORKER_COUNT, thread_name_prefix=f"index-source-{source.id}")
    pending: set[Future[File]] = set()
    remaining = iter(paths)
    try:
        while True:
            for path in remaining:
                pending.add(executor.submit(read_file, path, source))
                if len(pending) >= WORKER_COUNT * QUEUED_FILES_PER_WORKER:
                    break
            if not pending:
                return

            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()
    finally:
        # Runs on errors too, so files that were queued but not started are not read for nothing.
        executor.shutdown(wait=True, cancel_futures=True)

def index_files(connection: Connection, source: Source, on_progress: ProgressCallback | None = None) -> None:
    if source.id is None:
        raise ValueError("source must be saved with add_source before indexing")

    # Collect the files first so the total is known and progress can be reported.
    source_path = Path(source.path)
    paths = [path for path in source_path.rglob("*") if path.is_file() and path.stat().st_size <= MAX_FILE_SIZE ]
    total = len(paths)

    indexed_paths = get_file_paths(connection, source.id)
    new_paths = [path for path in paths if str(path) not in indexed_paths]
    done = total - len(new_paths)
    if on_progress is not None:
        on_progress(done, total)

    # The workers only read files. All database writes happen here, because a sqlite3 connection
    # can only be used in the thread that created it.
    with connection:
        for file in read_files(new_paths, source):
            add_file(connection, file)
            done += 1
            if on_progress is not None:
                on_progress(done, total)
