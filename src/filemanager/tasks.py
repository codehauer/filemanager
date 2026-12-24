from itertools import groupby
from sqlite3 import Connection
from pathlib import Path

from filemanager.database import find_duplicates, delete_file
from filemanager.entities import Source, File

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

def remove_file(connection: Connection, file: File):
    file_path = Path(file.path)
    file_path.unlink()
    delete_file(connection, file)
