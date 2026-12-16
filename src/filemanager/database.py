from dataclasses import replace
from sqlite3 import Connection
from filemanager.entities import File, Source

statements = [
    """
    CREATE TABLE IF NOT EXISTS sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        path TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id INTEGER NOT NULL REFERENCES sources (id),
        path TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        hash TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS files_source_path ON files (source_id, path)
    """,
]

def create_tables(connection: Connection) -> None:
    cursor = connection.cursor()

    for statement in statements:
        cursor.execute(statement)

def file_exists(connection: Connection, source_id: int, path: str) -> bool:
    cursor = connection.cursor()
    cursor.execute("SELECT 1 FROM files WHERE source_id = ? AND path = ?", (source_id, path))
    return cursor.fetchone() is not None

def get_files_with_duplicates(connection: Connection, source_id: int) -> list[File]:
    """
    Returns all files of a source that share their size and hash with another file of it,
    ordered by size, hash and path so that duplicates are next to each other.
    """
    cursor = connection.cursor()
    cursor.execute(
        """
        SELECT id, source_id, path, size_bytes, hash
        FROM files
        WHERE source_id = :source_id
          AND (size_bytes, hash) IN (
              SELECT size_bytes, hash
              FROM files
              WHERE source_id = :source_id
              GROUP BY size_bytes, hash
              HAVING COUNT(*) > 1
          )
        ORDER BY size_bytes, hash, path
        """,
        {"source_id": source_id},
    )
    rows: list[tuple[int, int, str, int, str]] = cursor.fetchall()
    return [File(*row) for row in rows]

def add_file(connection: Connection, file: File) -> File:
    cursor = connection.cursor()
    cursor.execute("INSERT INTO files (source_id, path, size_bytes, hash) VALUES (?, ?, ?, ?)", (file.source_id, file.path, file.size_bytes, file.hash))
    connection.commit()
    return replace(file, id=cursor.lastrowid)


def add_source(connection: Connection, source: Source) -> Source:
    cursor = connection.cursor()
    cursor.execute("INSERT INTO sources (name, path) VALUES (?, ?)", (source.name, source.path))
    connection.commit()
    return replace(source, id=cursor.lastrowid)

def get_sources(connection: Connection) -> list[Source]:
    cursor = connection.cursor()
    cursor.execute("SELECT id, name, path FROM sources")
    rows: list[tuple[int, str, str]] = cursor.fetchall()
    return list(map(lambda s: Source(id=s[0], name=s[1], path=s[2]), rows))

def get_files(connection: Connection) -> list[File]:
    cursor = connection.cursor()
    cursor.execute("SELECT id, source_id, path, size_bytes, hash FROM files")
    rows: list[tuple[int, int, str, int, str]] = cursor.fetchall()
    return list(map(lambda s: File(id=s[0], source_id=s[1], path=s[2], size_bytes=s[3], hash=s[4]), rows))

def delete_file(connection: Connection, file: File):
    id = file.id
    if not id:
        raise ValueError("File does not have an id.")
    cursor = connection.cursor()
    cursor.execute("DELETE FROM files WHERE id = ?", (id,))
    connection.commit()