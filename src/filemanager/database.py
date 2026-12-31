from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection
from filemanager.entities import DEFAULT_NTFY_SERVER, File, NtfySettings, RemoteLogin, RemoteProtocol, SearchResult, Source
from filemanager.search import create_snippet, parse_search, to_fts_query

def get_default_database_path() -> str:
    """
    Returns where the index is stored, and creates the folder if it does not exist yet.

    XDG_DATA_HOME is ignored on purpose. Sandboxed terminals, like the one of VS Code as a Flatpak, set it to a
    folder of their own, so the index would depend on where the app was started.
    """
    folder = Path.home() / ".local" / "share" / "filemanager"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return str(folder / "database.db")

statements = [
    """
    CREATE TABLE IF NOT EXISTS sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        path TEXT NOT NULL,
        ocr_enabled INTEGER NOT NULL DEFAULT 1,
        host TEXT,
        port INTEGER,
        username TEXT,
        uses_password INTEGER NOT NULL DEFAULT 0,
        protocol TEXT NOT NULL DEFAULT 'ssh'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id INTEGER NOT NULL REFERENCES sources (id),
        path TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        hash TEXT NOT NULL,
        text_content TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS files_source_path ON files (source_id, path)
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        expires REAL NOT NULL
    )
    """,
]

# The full text index over files.text_content. It only stores the index, the text itself stays in files.
# The triggers keep it up to date, so no other code has to care about it.
search_statements = [
    """
    CREATE VIRTUAL TABLE files_fts USING fts5(
        text_content, content='files', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
    )
    """,
    """
    CREATE TRIGGER files_fts_insert AFTER INSERT ON files BEGIN
        INSERT INTO files_fts (rowid, text_content) VALUES (new.id, new.text_content);
    END
    """,
    """
    CREATE TRIGGER files_fts_delete AFTER DELETE ON files BEGIN
        INSERT INTO files_fts (files_fts, rowid, text_content) VALUES ('delete', old.id, old.text_content);
    END
    """,
    """
    CREATE TRIGGER files_fts_update AFTER UPDATE OF text_content ON files BEGIN
        INSERT INTO files_fts (files_fts, rowid, text_content) VALUES ('delete', old.id, old.text_content);
        INSERT INTO files_fts (rowid, text_content) VALUES (new.id, new.text_content);
    END
    """,
    # Adds the files that were indexed before the search existed.
    "INSERT INTO files_fts (files_fts) VALUES ('rebuild')",
]

def create_tables(connection: Connection) -> None:
    cursor = connection.cursor()

    for statement in statements:
        cursor.execute(statement)

    # Databases created by older versions do not have these columns yet.
    add_missing_column(connection, "files", "text_content", "TEXT")
    add_missing_column(connection, "sources", "ocr_enabled", "INTEGER NOT NULL DEFAULT 1")
    add_missing_column(connection, "sources", "host", "TEXT")
    add_missing_column(connection, "sources", "port", "INTEGER")
    add_missing_column(connection, "sources", "username", "TEXT")
    add_missing_column(connection, "sources", "uses_password", "INTEGER NOT NULL DEFAULT 0")
    add_missing_column(connection, "sources", "protocol", "TEXT NOT NULL DEFAULT 'ssh'")
    create_search_index(connection)

def create_search_index(connection: Connection) -> None:
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'files_fts'").fetchone() is not None:
        return
    # In one transaction, so that an interruption cannot leave a half filled index behind.
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for statement in search_statements:
            connection.execute(statement)

def add_missing_column(connection: Connection, table: str, column: str, definition: str) -> None:
    cursor = connection.cursor()
    columns = [row[1] for row in cursor.execute(f"PRAGMA table_info({table})")]
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

def get_ntfy_settings(connection: Connection) -> NtfySettings:
    rows: list[tuple[str, str]] = connection.execute("SELECT key, value FROM settings").fetchall()
    values = dict(rows)
    return NtfySettings(
        topic=values.get("ntfy_topic", ""),
        server_url=values.get("ntfy_server_url", DEFAULT_NTFY_SERVER),
    )

def save_ntfy_settings(connection: Connection, settings: NtfySettings) -> None:
    with connection:
        connection.executemany(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            [("ntfy_topic", settings.topic), ("ntfy_server_url", settings.server_url)],
        )

def get_password_hash(connection: Connection) -> str | None:
    """Returns the hash of the web app's password, or None if it has none."""
    row = connection.execute("SELECT value FROM settings WHERE key = 'password_hash'").fetchone()
    return None if row is None else row[0]

def save_password_hash(connection: Connection, password_hash: str | None) -> None:
    """Changes or removes the password of the web app, and logs out all browsers."""
    with connection:
        connection.execute("DELETE FROM settings WHERE key = 'password_hash'")
        if password_hash is not None:
            connection.execute("INSERT INTO settings (key, value) VALUES ('password_hash', ?)", (password_hash,))
        connection.execute("DELETE FROM sessions")

def add_session(connection: Connection, token_hash: str, expires: float, now: float) -> None:
    with connection:
        connection.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        connection.execute("INSERT INTO sessions (token_hash, expires) VALUES (?, ?)", (token_hash, expires))

def has_session(connection: Connection, token_hash: str, now: float) -> bool:
    row = connection.execute("SELECT 1 FROM sessions WHERE token_hash = ? AND expires > ?", (token_hash, now)).fetchone()
    return row is not None

def delete_session(connection: Connection, token_hash: str) -> None:
    with connection:
        connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

def get_source_totals(connection: Connection, source: Source) -> tuple[int, int]:
    """Returns the number of indexed files of a source and their total size in bytes."""
    cursor = connection.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM files WHERE source_id = ?", (source.id,))
    return cursor.fetchone()

def get_totals_by_source(connection: Connection) -> dict[int, tuple[int, int]]:
    """Returns the number of indexed files and their total size in bytes for each source that has files."""
    rows: list[tuple[int, int, int]] = connection.execute(
        "SELECT source_id, COUNT(*), SUM(size_bytes) FROM files GROUP BY source_id"
    ).fetchall()
    return {source_id: (file_count, size_bytes) for source_id, file_count, size_bytes in rows}

def get_file(connection: Connection, file_id: int) -> File | None:
    """Returns an indexed file without its text."""
    row = connection.execute("SELECT id, source_id, path, size_bytes, hash FROM files WHERE id = ?", (file_id,)).fetchone()
    return None if row is None else File(*row)

def get_copies(connection: Connection, file: File, source_ids: list[int]) -> list[File]:
    """Returns the other indexed files in these sources with the same size and hash, without their text."""
    rows: list[tuple[int, int, str, int, str]] = connection.execute(
        f"""
        SELECT id, source_id, path, size_bytes, hash FROM files
        WHERE size_bytes = ? AND hash = ? AND id != ? AND source_id IN ({", ".join("?" * len(source_ids))})
        """,
        (file.size_bytes, file.hash, file.id, *source_ids),
    ).fetchall()
    return [File(*row) for row in rows]

def get_file_sizes(connection: Connection, source: Source) -> list[tuple[str, int]]:
    """Returns the path and size in bytes of all indexed files of a source."""
    return connection.execute("SELECT path, size_bytes FROM files WHERE source_id = ?", (source.id,)).fetchall()

def get_file_hashes(connection: Connection, source: Source) -> list[tuple[str, int, str]]:
    """Returns the path, size and hash of each file in a source."""
    return connection.execute("SELECT path, size_bytes, hash FROM files WHERE source_id = ?", (source.id,)).fetchall()

def get_file_paths(connection: Connection, source_id: int) -> set[str]:
    """Returns the paths of all indexed files of a source."""
    cursor = connection.execute("SELECT path FROM files WHERE source_id = ?", (source_id,))
    rows: list[tuple[str]] = cursor.fetchall()
    return {path for (path,) in rows}

# The sources on the same computer. Paths on a server can look just like the ones on this computer, so they must not be mixed up.
_SOURCES_OF_LOGIN = "SELECT id FROM sources WHERE host IS ? AND port IS ? AND username IS ? AND protocol = ?"

def _login_values(remote: RemoteLogin | None) -> tuple[str | None, int | None, str | None, str]:
    # The protocol of sources on this computer has no meaning, but is always the default.
    return (None, None, None, "ssh") if remote is None else (remote.host, remote.port, remote.username, remote.protocol)

def delete_path_from_index(connection: Connection, path: str, remote: RemoteLogin | None = None) -> None:
    """Removes a file from the index of every source on the same computer. Does not commit."""
    connection.execute(
        f"DELETE FROM files WHERE source_id IN ({_SOURCES_OF_LOGIN}) AND path = ?", (*_login_values(remote), path)
    )

def get_files_in_folder(connection: Connection, folder: str, remote: RemoteLogin | None = None) -> list[tuple[int, str]]:
    """Returns the source id and path of all indexed files below a folder, in every source on the same computer."""
    # "0" is the character after "/", so this range holds exactly the paths that start with "folder/".
    # Unlike LIKE it can use the index, for which the source ids have to be listed as well.
    return connection.execute(
        f"""
        SELECT source_id, path FROM files
        WHERE source_id IN ({_SOURCES_OF_LOGIN})
          AND path >= ? AND path < ?
        """,
        (*_login_values(remote), f"{folder}/", f"{folder}0"),
    ).fetchall()

def get_files_with_duplicates(connection: Connection, source_id: int) -> list[File]:
    """
    Returns all files of a source that share their size and hash with another file of it,
    ordered by size, hash and path so that duplicates are next to each other.
    """
    cursor = connection.cursor()
    cursor.execute(
        """
        SELECT id, source_id, path, size_bytes, hash, text_content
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
    rows: list[tuple[int, int, str, int, str, str | None]] = cursor.fetchall()
    return [File(*row) for row in rows]

def add_file(connection: Connection, file: File) -> File:
    cursor = connection.cursor()
    cursor.execute("INSERT INTO files (source_id, path, size_bytes, hash, text_content) VALUES (?, ?, ?, ?, ?)", (file.source_id, file.path, file.size_bytes, file.hash, file.text_content))
    connection.commit()
    return replace(file, id=cursor.lastrowid)


def delete_files_by_path(connection: Connection, source_id: int, paths: list[str]) -> None:
    """Removes the files with these paths from the index of a source. The files on disk are not touched."""
    with connection:
        connection.executemany("DELETE FROM files WHERE source_id = ? AND path = ?", [(source_id, path) for path in paths])

def add_source(connection: Connection, source: Source) -> Source:
    cursor = connection.cursor()
    remote = source.remote
    login = (None, None, None, False, "ssh") if remote is None else (
        remote.host, remote.port, remote.username, remote.uses_password, remote.protocol,
    )
    cursor.execute(
        "INSERT INTO sources (name, path, ocr_enabled, host, port, username, uses_password, protocol) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (source.name, source.path, source.ocr_enabled, *login),
    )
    connection.commit()
    return replace(source, id=cursor.lastrowid)

def set_source_ocr(connection: Connection, source: Source, enabled: bool) -> None:
    """Sets whether text is read from the images of a source when it is indexed."""
    if source.id is None:
        raise ValueError("Source does not have an id.")
    with connection:
        connection.execute("UPDATE sources SET ocr_enabled = ? WHERE id = ?", (enabled, source.id))

def reset_source(connection: Connection, source: Source) -> None:
    """Removes all files of a source from the index, but keeps the source. The files on disk are kept."""
    if source.id is None:
        raise ValueError("Source does not have an id.")
    with connection:
        connection.execute("DELETE FROM files WHERE source_id = ?", (source.id,))

def delete_source(connection: Connection, source: Source) -> None:
    """Removes a source and all of its files from the index. The files on disk are kept."""
    if source.id is None:
        raise ValueError("Source does not have an id.")
    # Both deletes belong together: either all of it is removed or nothing.
    with connection:
        connection.execute("DELETE FROM files WHERE source_id = ?", (source.id,))
        connection.execute("DELETE FROM sources WHERE id = ?", (source.id,))

def get_sources(connection: Connection) -> list[Source]:
    cursor = connection.cursor()
    cursor.execute("SELECT id, name, path, ocr_enabled, host, port, username, uses_password, protocol FROM sources")
    rows: list[tuple[int, str, str, int, str | None, int | None, str | None, int, RemoteProtocol]] = cursor.fetchall()
    sources: list[Source] = []
    for id, name, path, ocr_enabled, host, port, username, uses_password, protocol in rows:
        remote = None
        if host is not None and port is not None and username is not None:
            remote = RemoteLogin(host, port, username, bool(uses_password), protocol)
        sources.append(Source(id=id, name=name, path=path, ocr_enabled=bool(ocr_enabled), remote=remote))
    return sources

def get_files(connection: Connection) -> list[File]:
    cursor = connection.cursor()
    cursor.execute("SELECT id, source_id, path, size_bytes, hash, text_content FROM files")
    rows: list[tuple[int, int, str, int, str, str | None]] = cursor.fetchall()
    return list(map(lambda s: File(id=s[0], source_id=s[1], path=s[2], size_bytes=s[3], hash=s[4], text_content=s[5]), rows))

def delete_file(connection: Connection, file: File):
    id = file.id
    if not id:
        raise ValueError("File does not have an id.")
    cursor = connection.cursor()
    cursor.execute("DELETE FROM files WHERE id = ?", (id,))
    connection.commit()

def find_duplicates(connection: Connection, source: Source) -> list[File]:
    cursor = connection.cursor()
    cursor.execute("""SELECT id, source_id, path, size_bytes, hash, text_content FROM files
         WHERE source_id = ? AND hash IN (
             SELECT hash FROM files WHERE source_id = ?
             GROUP BY hash HAVING COUNT(*) > 1
         )
         ORDER BY size_bytes DESC, hash, path""", (source.id, source.id))
    rows = cursor.fetchall()
    return list(map(lambda s: File(s[0], s[1], s[2],s[3],s[4],s[5]), rows))

def find_shared_files(connection: Connection, first: Source, second: Source) -> list[File]:
    """
    Returns the files of both sources whose size and hash occur in each of the two sources,
    ordered so that duplicates are next to each other.
    """
    cursor = connection.execute(
        """
        SELECT id, source_id, path, size_bytes, hash, text_content
        FROM files
        WHERE source_id IN (:first, :second)
          AND (size_bytes, hash) IN (
              SELECT size_bytes, hash FROM files WHERE source_id = :first
              INTERSECT
              SELECT size_bytes, hash FROM files WHERE source_id = :second
          )
        ORDER BY size_bytes DESC, hash, source_id, path
        """,
        {"first": first.id, "second": second.id},
    )
    rows: list[tuple[int, int, str, int, str, str | None]] = cursor.fetchall()
    return [File(*row) for row in rows]

def has_text(connection: Connection, source: Source) -> bool:
    """Whether any file of a source has text that can be searched."""
    cursor = connection.execute("SELECT 1 FROM files WHERE source_id = ? AND text_content IS NOT NULL LIMIT 1", (source.id,))
    return cursor.fetchone() is not None

def search_files(connection: Connection, source: Source, text: str, limit: int = 100) -> list[SearchResult]:
    """Finds the files of a source whose text content contains the searched text, best matches first."""
    terms = parse_search(text)
    if not terms:
        return []

    cursor = connection.execute(
        """
        SELECT files.id, files.source_id, files.path, files.size_bytes, files.hash, files.text_content
        FROM files_fts
        JOIN files ON files.id = files_fts.rowid
        WHERE files_fts MATCH ? AND files.source_id = ?
        ORDER BY files_fts.rank, files.path
        LIMIT ?
        """,
        (to_fts_query(terms), source.id, limit),
    )
    rows: list[tuple[int, int, str, int, str, str]] = cursor.fetchall()
    return [SearchResult(File(*row), create_snippet(row[5], terms)) for row in rows]
