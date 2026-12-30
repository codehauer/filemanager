from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
import hashlib
import os
import re
import stat
from sqlite3 import Connection
from tempfile import TemporaryDirectory
from threading import Event

from filemanager.database import add_file, delete_files_by_path, get_file_paths, get_files_in_folder
from filemanager.entities import File, IndexResult, RemoteLogin, Source, StoppedError
from filemanager.ocr import get_image_text, is_image, is_ocr_installed
from filemanager.pdf import get_pdf_text, is_pdf
from filemanager.remote import open_drive
from filemanager.remotedrive import HashError, RemoteDrive, RemoteEntry

ProgressCallback = Callable[[int, int], None]
"""Called with (files done, total files) while indexing."""

MAX_TEXT_FILE_SIZE = 104857600
"""Larger PDFs and images are indexed without their text, because reading it could take a lot of time and memory."""

HASH_CHUNK_SIZE = 1024 * 1024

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

def hash_file(path: Path, *stopped: Event) -> tuple[str, int]:
    """Returns the SHA-256 hash and size of a file. Raises a StoppedError once one of the events is set, since large files take minutes."""
    digest = hashlib.sha256()
    size_bytes = 0
    with open(path, "rb", buffering=0) as f:
        while chunk := f.read(HASH_CHUNK_SIZE):
            if any(event.is_set() for event in stopped):
                raise StoppedError
            digest.update(chunk)
            size_bytes += len(chunk)
    return digest.hexdigest(), size_bytes

def read_file(path: Path, source: Source, *stopped: Event) -> File:
    """
    Hashes a file and extracts its text. Runs in a worker thread, so it must not use the database.

    PDF and OCR text extraction take locks of their own, so only hashing really runs in parallel.
    """
    digest, size_bytes = hash_file(path, *stopped)
    text = extract_text(path, source) if size_bytes <= MAX_TEXT_FILE_SIZE else None

    assert source.id is not None
    return File(id=None, source_id=source.id, path=str(path), size_bytes=size_bytes, hash=digest, text_content=text)

def read_files(paths: list[Path], source: Source, stopped: Event | None = None) -> Iterator[File]:
    """Reads the files in worker threads and yields them as they are done, not necessarily in the order of paths."""
    executor = ThreadPoolExecutor(max_workers=WORKER_COUNT, thread_name_prefix=f"index-source-{source.id}")
    pending: set[Future[File]] = set()
    remaining = iter(paths)
    closing = Event()
    events = [closing] if stopped is None else [closing, stopped]
    try:
        while True:
            for path in remaining:
                pending.add(executor.submit(read_file, path, source, *events))
                if len(pending) >= WORKER_COUNT * QUEUED_FILES_PER_WORKER:
                    break
            if not pending:
                return

            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()
    finally:
        # Runs on errors too, so files that are queued or being hashed are not read for nothing.
        closing.set()
        executor.shutdown(wait=True, cancel_futures=True)

def is_missing(path: str) -> bool:
    """Whether there is no file at this path anymore. False if that cannot be determined, for example without permission."""
    try:
        return not stat.S_ISREG(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False

def remove_missing_files(
    connection: Connection, folder: str, remote: RemoteLogin | None = None, is_missing: Callable[[str], bool] = is_missing,
) -> None:
    """
    Removes the files below a folder that no longer exist from the index of every source on the same computer.

    For a folder on a server, is_missing has to look there.
    """
    missing: dict[int, list[str]] = {}
    for source_id, path in get_files_in_folder(connection, folder, remote):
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

def list_remote_files(drive: RemoteDrive, folder: str, stopped: Event | None = None) -> Iterator[RemoteEntry]:
    """Lists all files below a folder on a server like list_files, but without symbolic links to files."""
    def choose_folders(_: str, entries: list[RemoteEntry]) -> list[RemoteEntry]:
        return [entry for entry in entries if entry.is_folder and not is_trash_folder(entry.name)]

    for _, entries in drive.walk(folder, choose_folders, stopped):
        yield from (entry for entry in entries if entry.is_file)

def get_remote_text(drive: RemoteDrive, entry: RemoteEntry, source: Source) -> str | None:
    """Like extract_text, but downloads the file for it. Does nothing if that is not turned on for the source."""
    name = Path(entry.name)
    has_text = is_pdf(name) or (is_image(name) and is_ocr_installed())
    if not source.ocr_enabled or not has_text or entry.size_bytes > MAX_TEXT_FILE_SIZE:
        return None
    with TemporaryDirectory(prefix="filemanager-") as folder:
        # The original name could be too long or have characters that are not allowed here.
        target = Path(folder) / f"file{name.suffix}"
        try:
            drive.download(entry.path, target)
        except FileNotFoundError:
            return None  # Deleted since it was hashed. The next indexing removes it.
        return extract_text(target, source)

def read_remote_files(drive: RemoteDrive, entries: list[RemoteEntry], source: Source, stopped: Event | None = None) -> Iterator[File | None]:
    """Reads files on a server, which hashes them itself. Yields None for files that do not exist anymore."""
    assert source.id is not None
    entries_by_path = {entry.path: entry for entry in entries}
    try:
        for path, digest in drive.hash_files(list(entries_by_path), stopped):
            if digest is None:
                yield None
                continue
            entry = entries_by_path[path]
            text = get_remote_text(drive, entry, source)
            yield File(id=None, source_id=source.id, path=path, size_bytes=entry.size_bytes, hash=digest, text_content=text)
    except HashError as error:
        raise HashError(f"{error}\nAll other files were indexed.") from error

def index_files(
    connection: Connection, source: Source, on_progress: ProgressCallback | None = None, stopped: Event | None = None,
) -> IndexResult:
    """
    Adds new files of a source to the index and removes the ones that no longer exist or are in the trash.

    Raises if the source folder does not exist, so an unplugged drive does not empty the index. Also raises if the
    connection to a server is lost. Raises a StoppedError soon after stopped is set. Files that are done stay in the index.
    """
    if source.id is None:
        raise ValueError("source must be saved with add_source before indexing")

    if source.remote is not None:
        with open_drive(source.remote) as drive:
            try:
                remote_files = {entry.path: entry for entry in list_remote_files(drive, source.path, stopped)}
            except FileNotFoundError as error:
                raise FileNotFoundError(f"The folder {source.location} does not exist.") from error
            return _update_index(
                connection, source, set(remote_files), drive.is_missing,
                lambda paths: read_remote_files(drive, [remote_files[path] for path in paths], source, stopped), on_progress,
            )

    source_path = Path(source.path)
    if not source_path.is_dir():
        raise FileNotFoundError(f"The folder {source_path} does not exist or is not available.")
    return _update_index(
        connection, source, {str(path) for path in list_files(source_path)}, is_missing,
        lambda paths: read_files([Path(path) for path in paths], source, stopped), on_progress,
    )

def _update_index(
    connection: Connection, source: Source, listed_paths: set[str], is_missing: Callable[[str], bool],
    read: Callable[[list[str]], Iterator[File | None]], on_progress: ProgressCallback | None,
) -> IndexResult:
    """Compares the files that were listed with the index. All files were listed first, so that the total is known."""
    assert source.id is not None
    total = len(listed_paths)
    indexed_paths = get_file_paths(connection, source.id)

    # Not being listed is not enough to remove a file, because folders that cannot be read are skipped silently
    # while listing.
    source_path = Path(source.path)
    removed_paths = [path for path in indexed_paths - listed_paths if is_in_trash(path, source_path) or is_missing(path)]
    delete_files_by_path(connection, source.id, removed_paths)

    new_paths = sorted(listed_paths - indexed_paths)
    done = total - len(new_paths)
    if on_progress is not None:
        on_progress(done, total)

    # The workers only read files. All database writes happen here, because a sqlite3 connection
    # can only be used in the thread that created it.
    result = IndexResult(added_files=0, added_bytes=0, removed_files=len(removed_paths))
    with connection:
        for file in read(new_paths):
            if file is not None:
                add_file(connection, file)
                result.added_files += 1
                result.added_bytes += file.size_bytes
            done += 1
            if on_progress is not None:
                on_progress(done, total)
    return result
