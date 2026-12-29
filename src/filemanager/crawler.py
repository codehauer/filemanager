from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
import hashlib
import os
import re
import stat
from sqlite3 import Connection

from filemanager.database import add_file, delete_files_by_path, get_file_paths, get_files_in_folder
from filemanager.entities import File, IndexResult, Source
from filemanager.ocr import get_image_text, is_image, is_ocr_installed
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
    """Returns the text of a PDF or, if OCR is installed and enabled for the source, of an image. None for all other files."""
    if is_pdf(path):
        return get_pdf_text(path)
    if source.ocr_enabled and is_image(path) and is_ocr_installed():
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

def is_missing(path: str) -> bool:
    """Whether there is no file at this path anymore. False if that cannot be determined, for example without permission."""
    try:
        return not stat.S_ISREG(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False

def remove_missing_files(connection: Connection, folder: str) -> None:
    """Removes the files below a folder that no longer exist on disk from the index of every source."""
    missing: dict[int, list[str]] = {}
    for source_id, path in get_files_in_folder(connection, folder):
        if is_missing(path):
            missing.setdefault(source_id, []).append(path)
    for source_id, paths in missing.items():
        delete_files_by_path(connection, source_id, paths)

def is_trash_folder(name: str) -> bool:
    """Whether a folder is the trash of a drive, which is called .Trash-1000 for the user with the id 1000."""
    return re.fullmatch(r"\.Trash-\d+", name) is not None

def is_in_trash(path: str, source_path: Path) -> bool:
    """Whether a file is in a trash folder within the source."""
    return any(is_trash_folder(name) for name in Path(path).relative_to(source_path).parts[:-1])

def list_files(source_path: Path) -> Iterator[Path]:
    """Lists all files below a folder, except for the ones in the trash. Linked folders are not followed."""
    for folder, folder_names, file_names in source_path.walk():
        # walk only continues with the folders that are left in this list.
        folder_names[:] = [name for name in folder_names if not is_trash_folder(name)]
        for name in file_names:
            path = folder / name
            if path.is_file():
                yield path

def index_files(connection: Connection, source: Source, on_progress: ProgressCallback | None = None) -> IndexResult:
    """
    Adds new files of a source to the index and removes the ones that no longer exist on disk or are in the trash.

    Raises if the source folder does not exist, so an unplugged drive does not empty the index.
    """
    if source.id is None:
        raise ValueError("source must be saved with add_source before indexing")

    # Collect the files first so the total is known and progress can be reported.
    source_path = Path(source.path)
    if not source_path.is_dir():
        raise FileNotFoundError(f"The folder {source_path} does not exist or is not available.")
    paths = [path for path in list_files(source_path) if path.stat().st_size <= MAX_FILE_SIZE]
    total = len(paths)

    indexed_paths = get_file_paths(connection, source.id)

    # Not being listed is not enough to remove a file: folders that cannot be read are skipped silently
    # while listing, and indexed files may have grown beyond the size limit.
    listed_paths = {str(path) for path in paths}
    removed_paths = [path for path in indexed_paths - listed_paths if is_in_trash(path, source_path) or is_missing(path)]
    delete_files_by_path(connection, source.id, removed_paths)

    new_paths = [path for path in paths if str(path) not in indexed_paths]
    done = total - len(new_paths)
    if on_progress is not None:
        on_progress(done, total)

    # The workers only read files. All database writes happen here, because a sqlite3 connection
    # can only be used in the thread that created it.
    result = IndexResult(added_files=0, added_bytes=0, removed_files=len(removed_paths))
    with connection:
        for file in read_files(new_paths, source):
            add_file(connection, file)
            result.added_files += 1
            result.added_bytes += file.size_bytes
            done += 1
            if on_progress is not None:
                on_progress(done, total)
    return result
