from collections.abc import Iterable
import filecmp
from itertools import groupby
from sqlite3 import Connection
from pathlib import Path
import subprocess
from urllib.parse import quote

from filemanager.database import find_duplicates, find_shared_files, delete_file, get_file_sizes, get_source_totals
from filemanager.entities import File, FileTypeStats, IndexResult, IndexSummary, Source
from filemanager.filetypes import get_file_type, get_suffix

def find_file_duplicates(connection: Connection, source: Source) -> list[list[File]]:
    """
    Finds groups of duplicated files within a certain source.

    Files count as duplicates when they have the same size and hash.
    Each returned group holds at least two files, sorted by path.
    """
    if source.id is None:
        raise ValueError("source must be saved with add_source before searching it")

    files = find_duplicates(connection, source)
    groups = [list(group) for _, group in groupby(files, key=lambda file: (file.size_bytes, file.hash))]

    # find_duplicates only compares hashes, so a file whose size differs can end up alone
    return [group for group in groups if len(group) > 1]

def get_file_type_stats(connection: Connection, source: Source) -> list[FileTypeStats]:
    """Counts the indexed files of a source by type, most files first. Types without files are left out."""
    stats: dict[str, FileTypeStats] = {}
    for path, size_bytes in get_file_sizes(connection, source):
        name = get_file_type(path)
        type_stats = stats.setdefault(name, FileTypeStats(name))
        type_stats.file_count += 1
        type_stats.size_bytes += size_bytes
        type_stats.suffixes[get_suffix(path)] += 1
    return sorted(stats.values(), key=lambda s: (-s.file_count, s.name))

def summarize_indexing(connection: Connection, source: Source, result: IndexResult, seconds: float) -> IndexSummary:
    """Combines what an indexing run changed with the state of the source afterwards."""
    groups = find_file_duplicates(connection, source)
    total_files, total_bytes = get_source_totals(connection, source)
    return IndexSummary(
        added_files=result.added_files,
        added_bytes=result.added_bytes,
        removed_files=result.removed_files,
        total_files=total_files,
        total_bytes=total_bytes,
        duplicate_files=sum(len(group) for group in groups),
        duplicate_groups=len(groups),
        seconds=seconds,
    )

def sources_overlap(first: Source, second: Source) -> bool:
    """Whether both sources are the same folder or one contains the other, so that they share files on disk."""
    first_path = Path(first.path).resolve()
    second_path = Path(second.path).resolve()
    return first_path.is_relative_to(second_path) or second_path.is_relative_to(first_path)

def find_cross_source_duplicates(connection: Connection, first: Source, second: Source) -> list[list[File]]:
    """
    Finds groups of files that exist in both sources.

    Files count as duplicates when they have the same size and hash.
    Each returned group holds all copies of a file, so at least one from each source, sorted by source and path.
    Files that are only duplicated within one of the sources are not included.
    """
    if first.id is None or second.id is None:
        raise ValueError("sources must be saved with add_source before comparing them")
    if sources_overlap(first, second):
        # The same file on disk would be listed as a duplicate of itself, and deleting it would lose it.
        raise ValueError(f"{first.name} and {second.name} cannot be compared, because their folders overlap")

    files = find_shared_files(connection, first, second)
    return [list(group) for _, group in groupby(files, key=lambda file: (file.size_bytes, file.hash))]

def has_other_copy(file: File, others: Iterable[File]) -> bool:
    """
    Whether the content of a file would still exist in one of the others after deleting it.

    Compares the files on disk, because the index can be outdated. Symbolic links to the file do not count as copies.
    Raises an OSError if the file itself cannot be read.
    """
    path = Path(file.path)
    # What would be deleted. Only the folder is resolved, since deleting a link keeps the file it points to.
    deleted_path = path.parent.resolve() / path.name
    with open(path, "rb"):
        pass  # Tells an unreadable file apart from unreadable copies, which are skipped below.

    for other in others:
        try:
            if Path(other.path).resolve() != deleted_path and filecmp.cmp(path, other.path, shallow=False):
                return True
        except OSError:
            continue
    return False

def remove_file(connection: Connection, file: File):
    file_path = Path(file.path)
    file_path.unlink()
    delete_file(connection, file)

def show_in_file_manager(path: Path) -> None:
    """
    Opens the desktop's file manager with the file selected, or just its folder if that is not supported.

    Can take a few seconds, since it waits for the file manager to start. Raises an OSError if nothing could be opened.
    """
    if not path.exists():
        raise FileNotFoundError(f"{path} does not exist anymore.")

    # Commas have to be encoded too, because dbus-send separates array items with them.
    uri = "file://" + quote(str(path.absolute()), safe="/")
    command = [
        "dbus-send", "--session", "--print-reply", "--reply-timeout=10000",
        "--dest=org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
        "org.freedesktop.FileManager1.ShowItems", f"array:string:{uri}", "string:",
    ]
    try:
        # The output is discarded, since it would end up in the middle of the UI.
        if subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return
    except FileNotFoundError:
        pass  # dbus-send is not installed

    process = subprocess.Popen(
        ["xdg-open", str(path.absolute().parent)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        exit_code = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return  # Some file managers keep xdg-open running until their window is closed.
    if exit_code != 0:
        raise OSError(f"Could not open a file manager for {path.parent}.")
