"""
Finds folders that are identical to other folders, and deletes the copies.

Two folders are identical if they have the same tree of folders, the same number of files, and the files in the same
places of the tree have the same hashes. The names of files and folders do not matter.

Every folder gets a digest of the hashes of its files and the digests of its folders, like in Git. So folders are
identical if their digests are the same, and they do not have to be compared with each other. The digests come from the
index, which does not know everything that is on the disk. That is why folders are read again before they are deleted.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath
import posixpath
from sqlite3 import Connection, Error as DatabaseError
import stat

from filemanager.browser import check_folder, check_not_in_use, delete_folder
from filemanager.crawler import WORKER_COUNT, hash_file
from filemanager.database import get_file_hashes, get_sources
from filemanager.devfolders import FolderContent, is_dev_folder
from filemanager.entities import DeletionResult, File, Folder, FolderGroup, RemoteLogin, Source
from filemanager.remote import RemoteDrives
from filemanager.remotedrive import RemoteEntry
from filemanager.tasks import CopyChecker, sources_overlap

def create_digest(files: Iterable[str], folders: Iterable[str]) -> str:
    """Combines the hashes of the files and the digests of the folders that are directly in a folder."""
    lines = [*sorted(f"file {digest}" for digest in files), *sorted(f"folder {digest}" for digest in folders)]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()

# Finding them in the index

@dataclass
class _IndexedFolder:
    source: Source
    path: str
    parent: "_IndexedFolder | None"
    """None for the folder of the source itself."""
    files: dict[str, str] = field(default_factory=dict[str, str])
    """The names of the files with their hashes."""
    folders: "dict[str, _IndexedFolder]" = field(default_factory=dict[str, "_IndexedFolder"])
    size_bytes: int = 0
    file_count: int = 0
    digest: str = ""
    names_digest: str = ""
    """Like the digest, but also depends on all names in the folder."""
    is_development: bool = False
    """Whether it is a folder of a development tool, or inside of one."""

def _read_index(connection: Connection, source: Source) -> list[_IndexedFolder]:
    """Returns all folders of a source that have files in them, each one after the folder it is in."""
    root = _IndexedFolder(source, source.path, None)
    result = [root]
    prefix = source.path.rstrip("/") + "/"
    for path, size_bytes, digest in get_file_hashes(connection, source):
        if not path.startswith(prefix):
            continue
        *names, file_name = path[len(prefix):].split("/")
        folder = root
        for name in names:
            child = folder.folders.get(name)
            if child is None:
                child = folder.folders[name] = _IndexedFolder(source, posixpath.join(folder.path, name), folder)
                result.append(child)
            folder = child
        folder.files[file_name] = digest
        folder.size_bytes += size_bytes
        folder.file_count += 1

    for folder in reversed(result):
        folder.digest = create_digest(folder.files.values(), (child.digest for child in folder.folders.values()))
        # A slash cannot be part of a name, so different names never lead to the same text.
        folder.names_digest = create_digest(
            (f"{name}/{digest}" for name, digest in folder.files.items()),
            (f"{name}/{child.names_digest}" for name, child in folder.folders.items()),
        )
        if folder.parent is not None:
            folder.parent.size_bytes += folder.size_bytes
            folder.parent.file_count += folder.file_count

    by_path = {folder.path: folder for folder in result}

    def read(path: str) -> FolderContent:
        folder = by_path.get(path)
        return FolderContent([], set()) if folder is None else FolderContent(list(folder.folders), set(folder.files))

    for folder in result[1:]:
        assert folder.parent is not None
        folder.is_development = folder.parent.is_development or is_dev_folder(folder.path, set(folder.parent.files), read)
    return result

def _to_folder(folder: _IndexedFolder) -> Folder:
    assert folder.source.id is not None
    # Stays the same when the list is loaded again. Has at most 52 bits, so that it is exact in JavaScript too.
    number = int(hashlib.sha256(f"{folder.source.id}:{folder.path}".encode()).hexdigest()[:13], 16)
    return Folder(number, folder.source.id, folder.path, folder.size_bytes, folder.digest, file_count=folder.file_count)

def _is_covered(group: list[_IndexedFolder]) -> bool:
    """Whether the folders are only identical because the ones that they are in are identical too."""
    parents = [folder.parent for folder in group]
    if any(parent is None or parent.parent is None for parent in parents):
        return False
    return len({id(parent) for parent in parents}) == len(parents) and len({parent.digest for parent in parents if parent}) == 1

def find_duplicate_folders(connection: Connection, sources: list[Source]) -> list[FolderGroup]:
    """
    Finds groups of identical folders within a source or, with two sources, the ones that exist in both. Largest savings first.

    Only the topmost folders are listed, not the ones in them, unless those have even more copies somewhere else.
    """
    if len(sources) > 1 and sources_overlap(*sources):
        raise ValueError(f"{' and '.join(source.name for source in sources)} cannot be compared, because their folders overlap or could overlap")

    by_digest: dict[str, list[_IndexedFolder]] = defaultdict(list)
    for source in sources:
        for folder in _read_index(connection, source)[1:]:  # Without the source itself, which must not be deleted.
            by_digest[folder.digest].append(folder)

    groups = [
        FolderGroup(
            folders=[_to_folder(folder) for folder in sorted(group, key=lambda folder: (folder.source.id or 0, folder.path))],
            names_differ=len({folder.names_digest for folder in group}) > 1,
            is_development=any(folder.is_development for folder in group),
        )
        for group in by_digest.values()
        if len(group) > 1 and len({folder.source.id for folder in group}) == len(sources) and not _is_covered(group)
    ]
    groups.sort(key=lambda group: (-group.size_bytes * (len(group.folders) - 1), group.folders[0].path))
    return groups

def is_below(folder: Folder, others: set[tuple[int, str]]) -> bool:
    """Whether a folder is in one of the others, which are given by their source and path."""
    return any((folder.source_id, str(parent)) in others for parent in PurePosixPath(folder.path).parents)

def get_freeable_bytes(groups: list[FolderGroup]) -> int:
    """Returns how much space is saved by keeping one folder of each group. Nothing counts twice if groups overlap."""
    deleted: set[tuple[int, str]] = set()
    total = 0
    for group in sorted(groups, key=lambda group: (-group.size_bytes, len(PurePosixPath(group.folders[0].path).parts))):
        for folder in [folder for folder in group.folders if not is_below(folder, deleted)][1:]:
            deleted.add((folder.source_id, folder.path))
            total += folder.size_bytes
    return total

# Checking them on the disk

NO_IDENTICAL_FOLDER_MESSAGE = "No identical folder was found on disk. Index again to update the list."

@dataclass
class _StoredFile:
    path: str
    size_bytes: int
    modified: float

@dataclass
class _StoredFolder:
    path: str
    files: list[_StoredFile] = field(default_factory=list[_StoredFile])
    folders: "list[_StoredFolder]" = field(default_factory=list["_StoredFolder"])
    identity: tuple[int, int] | None = None
    """The device and inode, which are the same for all paths that lead to a folder. Unknown on servers."""

    def walk(self) -> "Iterator[_StoredFolder]":
        """Yields this folder and all below it, each one after the folder it is in."""
        pending = [self]
        while pending:
            folder = pending.pop()
            yield folder
            pending += folder.folders

def _create_digests(root: _StoredFolder, get_file_digest: Callable[[_StoredFile], str]) -> dict[str, str]:
    """Returns the digests of a folder and all below it by their path."""
    digests: dict[str, str] = {}
    for folder in reversed(list(root.walk())):
        digests[folder.path] = create_digest(map(get_file_digest, folder.files), (digests[child.path] for child in folder.folders))
    return digests

ProgressCallback = Callable[[str], None]
"""Called with the name of each file that was hashed."""

class FolderChecker:
    """Checks whether folders still have an identical copy, by reading them where they are stored."""

    def __init__(self, sources: list[Source], drives: RemoteDrives) -> None:
        self._sources = {source.id: source for source in sources}
        self._drives = drives
        self._copies = CopyChecker(sources, drives)
        self._hashes: dict[tuple[RemoteLogin | None, str, int, float], str] = {}
        """The hashes by server, path, size and time, so that nothing is read again as long as it does not change."""

    def find_reason_to_keep(self, folder: Folder, others: list[Folder], on_progress: ProgressCallback) -> str | None:
        """
        Returns why a folder must not be deleted, or None if one of the others is identical to it.

        Raises an OSError if the folder itself cannot be read completely.
        """
        if self._sources[folder.source_id].remote is None:
            check_not_in_use(folder.path)
        stored = self._read(folder)
        is_hashed = False
        reason = NO_IDENTICAL_FOLDER_MESSAGE
        for other in others:
            try:
                other_stored = self._read(other)
                # Comparing the sizes first is a lot faster than hashing everything.
                sizes, other_sizes = (_create_digests(item, lambda file: str(file.size_bytes)) for item in (stored, other_stored))
                if sizes[stored.path] != other_sizes[other_stored.path]:
                    continue
            except OSError:
                continue
            if not is_hashed:
                self._hash(folder, stored, on_progress)
                is_hashed = True
            try:
                self._hash(other, other_stored, lambda _: None)
                problem = self._compare(folder, stored, other, other_stored)
            except OSError:
                continue
            if problem is None:
                return None
            reason = problem
        return reason

    def _read(self, folder: Folder) -> _StoredFolder:
        """Lists everything in a folder. Raises an OSError if something is missing or could not be compared."""
        source = self._sources[folder.source_id]
        drive = None if source.remote is None else self._drives.get(source.remote)
        # Also makes sure that no link leads to somewhere else.
        check_folder(source, posixpath.relpath(folder.path, source.path), drive)
        root = _StoredFolder(folder.path)

        if drive is None:
            for current in root.walk():
                state = os.lstat(current.path)
                current.identity = state.st_dev, state.st_ino
                with os.scandir(current.path) as entries:
                    for entry in entries:
                        state = entry.stat(follow_symlinks=False)
                        self._add(current, entry.path, state.st_mode, state.st_size, state.st_mtime)
            return root

        contents: dict[str, list[RemoteEntry]] = dict(
            drive.walk(folder.path, lambda _, entries: [entry for entry in entries if entry.is_folder])
        )
        for current in root.walk():
            # Folders that cannot be read are left out.
            if current.path not in contents:
                raise OSError(f"{current.path} could not be read.")
            for entry in contents[current.path]:
                self._add(current, entry.path, entry.mode, entry.size_bytes, entry.modified)
        return root

    def _add(self, folder: _StoredFolder, path: str, mode: int, size_bytes: int, modified: float) -> None:
        if stat.S_ISDIR(mode):
            folder.folders.append(_StoredFolder(path))
        elif stat.S_ISREG(mode):
            folder.files.append(_StoredFile(path, size_bytes, modified))
        else:
            # A link in the copy could even lead back into the folder that is deleted.
            raise OSError(f"The folder contains {path}, which is a link or not an ordinary file, so it cannot be compared.")

    def _hash_key(self, folder: Folder, file: _StoredFile) -> tuple[RemoteLogin | None, str, int, float]:
        return self._sources[folder.source_id].remote, file.path, file.size_bytes, file.modified

    def _hash(self, folder: Folder, stored: _StoredFolder, on_progress: ProgressCallback) -> None:
        """Hashes all files in a folder that are not known yet. Raises an OSError if one of them cannot be read."""
        files = [file for current in stored.walk() for file in current.files]
        keys = {file.path: self._hash_key(folder, file) for file in files}
        unknown: list[str] = []
        for path, key in keys.items():
            if key in self._hashes:
                on_progress(posixpath.basename(path))
            else:
                unknown.append(path)
        remote = self._sources[folder.source_id].remote
        if remote is not None:
            if not unknown:
                return
            for path, digest in self._drives.get(remote).hash_files(unknown):
                if digest is None:
                    raise FileNotFoundError(f"{path} does not exist anymore.")
                self._hashes[keys[path]] = digest
                on_progress(posixpath.basename(path))
            return
        executor = ThreadPoolExecutor(WORKER_COUNT, thread_name_prefix="compare-folders")
        try:
            for path, (digest, _) in zip(unknown, executor.map(hash_file, map(Path, unknown))):
                self._hashes[keys[path]] = digest
                on_progress(posixpath.basename(path))
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

    def _compare(self, folder: Folder, stored: _StoredFolder, other: Folder, other_stored: _StoredFolder) -> str | None:
        """Returns why a folder does not count as a copy of another one, or None if it does. Both have to be hashed."""
        def get_hash(file: _StoredFile) -> str:
            return self._hashes[self._hash_key(folder, file)]

        def get_other_hash(file: _StoredFile) -> str:
            return self._hashes[self._hash_key(other, file)]

        digests, other_digests = _create_digests(stored, get_hash), _create_digests(other_stored, get_other_hash)
        if digests[stored.path] != other_digests[other_stored.path]:
            return NO_IDENTICAL_FOLDER_MESSAGE

        remotes = [self._sources[item.source_id].remote for item in (folder, other)]
        if remotes == [None, None]:
            # The same folder can be mounted at several places.
            identities = {item.identity for item in stored.walk()}
            is_same = any(item.identity in identities for item in other_stored.walk())
            return "The only copy is the same folder, which can be reached at two places." if is_same else None

        # Nextcloud can get single files from somewhere else. Otherwise that is only possible for whole folders.
        includes_files = any(remote is not None and remote.protocol == "webdav" for remote in remotes)
        pending = [(stored, other_stored)]
        while pending:
            first, second = pending.pop()
            pairs = [(first.path, second.path)]
            if includes_files:
                pairs += zip(
                    [file.path for file in sorted(first.files, key=get_hash)],
                    [file.path for file in sorted(second.files, key=get_other_hash)],
                )
            for path, other_path in pairs:
                problem = self._copies.find_shared_storage(
                    File(None, folder.source_id, path, 0, ""), File(None, other.source_id, other_path, 0, ""),
                )
                if problem is not None:
                    return problem
            pending += zip(
                sorted(first.folders, key=lambda item: digests[item.path]),
                sorted(second.folders, key=lambda item: other_digests[item.path]),
            )
        return None

# Deleting them

def delete_duplicate_folders(
    connection: Connection, sources: list[Source], chosen: set[tuple[int, str]],
    on_progress: Callable[[int, int, str], None] | None = None,
) -> DeletionResult:
    """
    Deletes folders, given by their source and path, that have an identical copy in the given sources.

    There is no way to delete the last copy. The folders are checked and deleted one after the other, so a copy that was
    just deleted does not count anymore. Raises a ValueError before anything is deleted if the index has no copy of one of them.
    on_progress is called with the number of files that are done, the number of all files, and the name of the current one.
    """
    found = [(folder, group) for group in find_duplicate_folders(connection, sources) for folder in group.folders]
    selected = [(folder, group) for folder, group in found if (folder.source_id, folder.path) in chosen]
    if len(selected) != len(chosen):
        raise ValueError("The list is outdated, so nothing was deleted. Reload it and try again.")
    # Folders come before the ones in them, which are gone with them.
    selected.sort(key=lambda item: len(PurePosixPath(item[0].path).parts))

    total = sum(folder.file_count for folder, _ in selected)
    result = DeletionResult()
    deleted: set[tuple[int, str]] = set()
    finished = 0
    with RemoteDrives() as drives:
        checker = FolderChecker(get_sources(connection), drives)
        for number, (folder, group) in enumerate(selected):
            hashed = 0

            def report(name: str, start: int = finished, limit: int = folder.file_count) -> None:
                nonlocal hashed
                hashed = min(hashed + 1, limit)
                if on_progress is not None:
                    on_progress(start + hashed, total, name)

            if on_progress is not None:
                on_progress(finished, total, posixpath.basename(folder.path))
            finished += folder.file_count
            if is_below(folder, deleted):
                continue
            remote = next(source.remote for source in sources if source.id == folder.source_id)
            others = [other for other in group.folders if other is not folder]
            try:
                reason = checker.find_reason_to_keep(folder, others, report)
                if reason is not None:
                    result.kept.append((folder, reason))
                    continue
                delete_folder(connection, folder.path, remote, None if remote is None else drives.get(remote))
            except OSError as error:
                result.kept.append((folder, str(error)))
            except DatabaseError as error:
                # The others would most likely fail too, each after waiting for the database.
                result.kept.append((folder, f"It was deleted, but the index could not be updated: {error}. Index the source again."))
                result.kept += [(other, "It was not deleted, because the index cannot be updated.") for other, _ in selected[number + 1:]]
                break
            else:
                deleted.add((folder.source_id, folder.path))
                result.deleted.append(folder)
    return result
