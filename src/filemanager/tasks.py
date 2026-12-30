from collections.abc import Callable
from dataclasses import dataclass
import filecmp
from itertools import groupby
from sqlite3 import Connection, Error as DatabaseError
from pathlib import Path, PurePosixPath
import re
import subprocess
from urllib.parse import quote

from filemanager.crawler import hash_file
from filemanager.database import find_duplicates, find_shared_files, delete_file, get_copies, get_file_sizes, get_source_totals, get_sources
from filemanager.entities import DeletionResult, File, FileTypeStats, IndexResult, IndexSummary, RemoteLogin, Source
from filemanager.filetypes import get_file_type, get_suffix
from filemanager.remote import RemoteDrives, get_server_name, is_storage_box, is_storage_share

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
    if first.remote is not None and second.remote is not None:
        if first.remote == second.remote:
            first_folder, second_folder = PurePosixPath(first.path), PurePosixPath(second.path)
            return first_folder.is_relative_to(second_folder) or second_folder.is_relative_to(first_folder)
        # The same file can have different paths for different users or ports, so there is no way to tell.
        return get_server_name(first.remote) == get_server_name(second.remote)
    if first.remote is not None or second.remote is not None:
        return False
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
        raise ValueError(f"{first.name} and {second.name} cannot be compared, because their folders overlap or could overlap")

    files = find_shared_files(connection, first, second)
    return [list(group) for _, group in groupby(files, key=lambda file: (file.size_bytes, file.hash))]

def is_network_mount(path: Path, mount_table: str | None = None) -> bool:
    """Whether a file on this computer is really on a server, or on another drive that is mounted by a program."""
    if mount_table is None:
        try:
            mount_table = Path("/proc/self/mountinfo").read_text(errors="surrogateescape")
        except OSError:
            return False  # Not on Linux.
    resolved = path.resolve()
    best_length = -1
    best_type = ""
    for line in mount_table.splitlines():
        fields, _, details = line.partition(" - ")
        # Spaces and the like are written as octal numbers.
        mount_point = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields.split(" ")[4])
        # The last one counts if several are mounted at the same place.
        if len(mount_point) >= best_length and resolved.is_relative_to(mount_point):
            best_length, best_type = len(mount_point), details.split(" ")[0]
    return best_type in NETWORK_FILE_SYSTEMS or best_type.startswith("fuse.")

NETWORK_FILE_SYSTEMS = {"9p", "afs", "ceph", "cifs", "davfs", "fuse", "nfs", "nfs4", "smb3", "smbfs"}

NO_COPY_MESSAGE = "No identical copy was found on disk. Index again to update the list."
SAME_DRIVE_MESSAGE = "The only copy is on a mounted network drive, which could be the same file."
SAME_SERVER_MESSAGE = "The only copy could be the same file, because both logins lead to the same server."
UNKNOWN_SERVER_MESSAGE = "The only copy could be the same file, because both logins could lead to the same server."
MOUNTED_MESSAGE = "The only copy could be the same file, because Nextcloud gets one of them from another drive or a share."
SYNCED_MESSAGE = "The only copy is in a folder that is synchronized with Nextcloud, so both would be deleted."

def is_synced_with_nextcloud(path: Path) -> bool:
    """Whether a file is in a folder of the Nextcloud app for desktops, which passes on deletions to the server."""
    # The app keeps its database in the topmost folder that it synchronizes.
    return any(
        next(folder.glob(pattern), None) is not None
        for folder in path.resolve().parents for pattern in (".sync_*.db", "._sync_*.db")
    )

@dataclass
class _KnownHash:
    size_bytes: int
    modified: float
    digest: str

class CopyChecker:
    """
    Checks whether files still have a copy, by reading them where they are stored, because the index can be outdated.

    Hashes are only kept as long as the size and time of a file stay the same.
    """

    def __init__(self, sources: list[Source], drives: RemoteDrives) -> None:
        self._sources = {source.id: source for source in sources}
        self._drives = drives
        self._hashes: dict[tuple[RemoteLogin | None, str], _KnownHash] = {}

    def get_remote(self, file: File) -> RemoteLogin | None:
        return self._sources[file.source_id].remote

    def find_reason_to_keep(self, file: File, others: list[File]) -> str | None:
        """
        Returns why a file must not be deleted, or None if its content would still exist in one of the others.

        Symbolic links to the file do not count as copies. Raises an OSError if the file itself cannot be read.
        """
        remote = self.get_remote(file)
        reason = NO_COPY_MESSAGE
        if remote is None:
            with open(file.path, "rb"):
                pass  # Tells an unreadable file apart from unreadable copies, which are skipped below.
        else:
            self._get_state(file)

        for other in others:
            try:
                other_remote = self.get_remote(other)
                if remote is None and other_remote is None:
                    if self._is_other_local_copy(file, other):
                        return None
                    continue
                if remote == other_remote and other.path == file.path:
                    continue
                if not self._has_same_content(file, other):
                    continue
                problem = self._find_shared_storage(file, other)
                if problem is None:
                    return None
                reason = problem
            except OSError:
                continue
        return reason

    def _is_other_local_copy(self, file: File, other: File) -> bool:
        path = Path(file.path)
        # What would be deleted. Only the folder is resolved, since deleting a link keeps the file it points to.
        deleted_path = path.parent.resolve() / path.name
        return Path(other.path).resolve() != deleted_path and filecmp.cmp(path, other.path, shallow=False)

    def _find_shared_storage(self, file: File, other: File) -> str | None:
        """Returns a reason if two files that seem to be stored in different places could be the same one."""
        remote, other_remote = self.get_remote(file), self.get_remote(other)
        if remote is None or other_remote is None:
            local = file if remote is None else other
            if is_network_mount(Path(local.path)):
                return SAME_DRIVE_MESSAGE
            login = remote or other_remote
            if login is not None and login.protocol == "webdav" and is_synced_with_nextcloud(Path(local.path)):
                return SYNCED_MESSAGE
            return self._find_mounted_file(file, other)
        if remote == other_remote:
            return NO_COPY_MESSAGE if self._drives.get(remote).is_same_file(file.path, other.path) else None
        if get_server_name(remote) == get_server_name(other_remote):
            return SAME_SERVER_MESSAGE
        if is_storage_box(remote) and is_storage_box(other_remote):
            return None  # Different ones, but several of them can have the same key.
        if remote.protocol != other_remote.protocol:
            if not any(is_storage_box(login) or is_storage_share(login) for login in (remote, other_remote)):
                return UNKNOWN_SERVER_MESSAGE
            return self._find_mounted_file(file, other)
        # One server can have several names.
        is_same = self._drives.get(remote).fingerprint == self._drives.get(other_remote).fingerprint
        return SAME_SERVER_MESSAGE if is_same else self._find_mounted_file(file, other)

    def _find_mounted_file(self, *files: File) -> str | None:
        """Returns a reason if a server gets one of the files from another place, which could be where the other one is."""
        for file in files:
            remote = self.get_remote(file)
            if remote is not None and self._drives.get(remote).is_from_elsewhere(file.path):
                return MOUNTED_MESSAGE
        return None

    def _get_state(self, file: File) -> tuple[int, float]:
        """Returns the current size of a file and when it was changed. Raises an OSError if it is not a file anymore."""
        remote = self.get_remote(file)
        if remote is None:
            state = Path(file.path).stat()
            return state.st_size, state.st_mtime
        entry = self._drives.get(remote).get_entry(file.path)
        if not entry.is_file:
            raise OSError(f"{file.path} is not a file anymore.")
        return entry.size_bytes, entry.modified

    def _has_same_content(self, file: File, other: File) -> bool:
        return self._get_state(file)[0] == self._get_state(other)[0] and self._get_hash(file) == self._get_hash(other)

    def _get_hash(self, file: File) -> str:
        remote = self.get_remote(file)
        size_bytes, modified = self._get_state(file)
        known = self._hashes.get((remote, file.path))
        if known is not None and (known.size_bytes, known.modified) == (size_bytes, modified):
            return known.digest
        digest = hash_file(Path(file.path))[0] if remote is None else self._drives.get(remote).hash_file(file.path)
        self._hashes[remote, file.path] = _KnownHash(size_bytes, modified, digest)
        return digest

def remove_file(connection: Connection, file: File, remote: RemoteLogin | None, drives: RemoteDrives) -> None:
    """Deletes a file from disk, or from the server it is on, and from the index."""
    # Connects before the database is reserved, since that can take a while.
    drive = None if remote is None else drives.get(remote)
    with connection:
        # Reserves the database first. If it is in use, this fails before the file is gone from the disk.
        connection.execute("BEGIN IMMEDIATE")
        if drive is None:
            Path(file.path).unlink()
        else:
            drive.remove_file(file.path)
        delete_file(connection, file)

def delete_duplicates(
    connection: Connection, files: list[File], source_ids: list[int], approved_ids: set[int],
    on_progress: Callable[[int, File], None] | None = None,
) -> DeletionResult:
    """
    Deletes files that have another copy in the given sources. The last copy of a file is kept.

    The only exception are files whose id is in approved_ids. The user must have agreed to losing all copies of them.
    The files are checked and deleted one after the other, so a copy that was just deleted does not count anymore.
    on_progress is called before each file with the number of files that are done.
    """
    result = DeletionResult()
    with RemoteDrives() as drives:
        checker = CopyChecker(get_sources(connection), drives)
        for number, file in enumerate(files):
            if on_progress is not None:
                on_progress(number, file)
            try:
                if file.id not in approved_ids:
                    reason = checker.find_reason_to_keep(file, get_copies(connection, file, source_ids))
                    if reason is not None:
                        result.kept.append((file, reason))
                        continue
                remove_file(connection, file, checker.get_remote(file), drives)
            except OSError as error:
                result.kept.append((file, str(error)))
            except DatabaseError as error:
                # The others would most likely fail too, each after waiting for the database.
                result.kept += [(other, f"The index could not be updated: {error}") for other in files[number:]]
                break
            else:
                result.deleted.append(file)
    return result

def show_file(file: File, source: Source) -> None:
    """
    Shows a file of a source in the desktop's file manager.

    For a remote source, its folder is opened over SFTP, or in the browser if it is in a Nextcloud.
    """
    if source.remote is None:
        show_in_file_manager(Path(file.path))
        return
    host = f"[{source.remote.host}]" if ":" in source.remote.host else source.remote.host
    folder = quote(str(PurePosixPath(file.path).parent), safe="/")
    if source.remote.protocol == "webdav":
        open_folder(f"https://{host}:{source.remote.port}/index.php/apps/files/?dir={folder}")
        return
    open_folder(f"sftp://{quote(source.remote.username, safe='')}@{host}:{source.remote.port}{folder}")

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
    open_folder(str(path.absolute().parent))

def open_folder(address: str) -> None:
    """Opens a folder, given by its path or URL, in the desktop's file manager. Raises an OSError if that is not possible."""
    process = subprocess.Popen(
        ["xdg-open", address],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        exit_code = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return  # Some file managers keep xdg-open running until their window is closed.
    if exit_code != 0:
        raise OSError(f"Could not open a file manager for {address}.")
