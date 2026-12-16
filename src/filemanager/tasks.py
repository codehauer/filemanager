from itertools import groupby
from sqlite3 import Connection
from pathlib import Path

from filemanager.database import get_files_with_duplicates, delete_file
from filemanager.entities import Source, File

def find_file_duplicates(connection: Connection, source: Source) -> list[list[File]]:
    """
    Finds groups of duplicated files within a certain source.

    Files count as duplicates when they have the same size and hash.
    Each returned group holds at least two files, sorted by path.
    """
    if source.id is None:
        raise ValueError("source must be saved with add_source before searching it")

    files = get_files_with_duplicates(connection, source.id)

    return [list(group) for _, group in groupby(files, key=lambda file: (file.size_bytes, file.hash))]

def remove_file(connection: Connection, file: File):
    file_path = Path(file.path)
    file_path.unlink()
    delete_file(connection, file)