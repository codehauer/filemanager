from collections.abc import Callable, Iterator
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import posixpath
import shutil
from sqlite3 import Connection
import sys
from threading import Event

from filemanager.crawler import remove_missing_files
from filemanager.entities import DevFolder, Source
from filemanager.remote import RemoteDrives, open_drive
from filemanager.remotedrive import RemoteDrive, RemoteEntry, RemoteError

GIT_FOLDER = ".git"

# These names are only used by development tools, so the name alone is enough to recognize them.
DEV_FOLDER_NAMES = {
    GIT_FOLDER, ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
    ".next", ".nuxt", ".svelte-kit", ".parcel-cache", ".turbo",
}

@dataclass
class FolderContent:
    """The names of the folders and files in a folder."""
    folders: list[str]
    files: set[str]

ReadFolder = Callable[[str], FolderContent]
"""Lists a folder on this computer or on a server, so that the same rules apply to both. Can raise an OSError."""

def read_local_folder(path: str) -> FolderContent:
    content = FolderContent([], set())
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir():
                content.folders.append(entry.name)
            elif entry.is_file():
                content.files.add(entry.name)
    return content

def to_folder_content(entries: list[RemoteEntry]) -> FolderContent:
    return FolderContent([entry.name for entry in entries if entry.is_folder], {entry.name for entry in entries if entry.is_file})

def _is_virtual_environment(path: str, siblings: set[str], read: ReadFolder) -> bool:
    return "pyvenv.cfg" in read(path).files

def _is_build_folder(path: str, siblings: set[str], read: ReadFolder) -> bool:
    return not siblings.isdisjoint({"Cargo.toml", "pom.xml"})

def _is_gradle_folder(path: str, siblings: set[str], read: ReadFolder) -> bool:
    return not siblings.isdisjoint({"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"})

def _is_nuget_folder(path: str, siblings: set[str], read: ReadFolder) -> bool:
    """
    Whether a folder only contains packages restored by NuGet, each stored like Foo.1.0.0/Foo.1.0.0.nupkg.

    Every subfolder is checked, because JavaScript monorepos keep their own source code in a folder called packages.
    """
    packages = read(path).folders
    return bool(packages) and all(f"{name}.nupkg" in read(posixpath.join(path, name)).files for name in packages)

# These names can also belong to ordinary folders, or to a folder with settings like ~/.gradle,
# so something else has to show that a tool created them.
DEV_FOLDER_CHECKS: dict[str, Callable[[str, set[str], ReadFolder], bool]] = {
    "venv": _is_virtual_environment,
    "env": _is_virtual_environment,
    "target": _is_build_folder,
    ".gradle": _is_gradle_folder,
    "packages": _is_nuget_folder,
}

def is_dev_folder(path: str, siblings: set[str], read: ReadFolder) -> bool:
    """Whether a development tool created a folder. The siblings are the names of the files next to it."""
    name = posixpath.basename(path)
    if name in DEV_FOLDER_NAMES:
        return True
    check = DEV_FOLDER_CHECKS.get(name)
    if check is None:
        return False
    try:
        return check(path, siblings, read)
    except RemoteError:
        raise  # The connection does not work, which says nothing about the folder.
    except OSError:
        return False

def measure_folder(path: Path) -> tuple[int, int]:
    """Returns the number of files in a folder and their total size in bytes. Files that cannot be read are left out."""
    file_count = 0
    size_bytes = 0
    for folder, folder_names, names in os.walk(path):
        # Links to folders are deleted like files, so they count as such.
        for name in [*names, *(name for name in folder_names if os.path.islink(os.path.join(folder, name)))]:
            try:
                size_bytes += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
            file_count += 1
    return file_count, size_bytes

def find_dev_folders(source: Source, stopped: Event | None = None) -> Iterator[DevFolder]:
    """
    Finds the development folders of a source, whether they are indexed or not.

    Folders inside of a development folder are not listed separately. Symbolic links are not followed or listed.
    Other hidden folders are not searched, because installed programs keep their own node_modules
    and the like there, for example ~/.nvm or ~/.vscode.

    A search on a server finds everything at once at the end. It raises a StoppedError soon after stopped is set.
    """
    if source.remote is not None:
        with open_drive(source.remote) as drive:
            yield from _find_remote_dev_folders(drive, source, stopped)
        return

    source_path = Path(source.path)
    if not source_path.is_dir():
        raise FileNotFoundError(f"The folder {source_path} does not exist or is not available.")
    # Deleting the environment this app runs in would break it.
    own_environment = Path(sys.prefix).resolve()

    for folder, names, files in os.walk(source_path):
        siblings = set(files)
        searched: list[str] = []
        for name in sorted(names):
            path = Path(folder, name)
            if path.is_symlink():
                continue
            if is_dev_folder(str(path), siblings, read_local_folder):
                if not own_environment.is_relative_to(path.resolve()):
                    yield DevFolder(str(path), name, *measure_folder(path))
            elif not name.startswith("."):
                searched.append(name)
        # os.walk only continues with the folders that are left in this list.
        names[:] = searched

def _find_remote_dev_folders(drive: RemoteDrive, source: Source, stopped: Event | None) -> Iterator[DevFolder]:
    def read(path: str) -> FolderContent:
        return to_folder_content(drive.list_folder(path))

    found: list[DevFolder] = []
    # The content of development folders is listed as well, to measure them. Maps each folder in them to where it belongs.
    inside: dict[str, DevFolder] = {}

    def choose_folders(path: str, entries: list[RemoteEntry]) -> list[RemoteEntry]:
        dev_folder = inside.pop(path, None)
        folders = [entry for entry in entries if entry.is_folder]
        if dev_folder is not None:
            inside.update((folder.path, dev_folder) for folder in folders)
            dev_folder.file_count += len(entries) - len(folders)
            dev_folder.size_bytes += sum(entry.size_bytes for entry in entries if not entry.is_folder)
            return folders

        siblings = to_folder_content(entries).files
        chosen: list[RemoteEntry] = []
        for folder in folders:
            if is_dev_folder(folder.path, siblings, read):
                inside[folder.path] = DevFolder(folder.path, folder.name, 0, 0)
                found.append(inside[folder.path])
            elif folder.name.startswith("."):
                continue
            chosen.append(folder)
        return chosen

    try:
        for _ in drive.walk(source.path, choose_folders, stopped):
            pass
    except FileNotFoundError as error:
        raise FileNotFoundError(f"The folder {source.location} does not exist.") from error
    yield from found

def delete_dev_folder(connection: Connection, source: Source, folder: DevFolder, drives: RemoteDrives) -> None:
    """
    Deletes a folder of a source from disk and its files from the index of every source.

    Raises an OSError if it could not be deleted completely. The files that are gone are removed from the index even then.
    """
    if source.remote is not None:
        _delete_remote_dev_folder(connection, source, folder, drives)
        return
    try:
        shutil.rmtree(folder.path)
    finally:
        remove_missing_files(connection, folder.path)

def _delete_remote_dev_folder(connection: Connection, source: Source, folder: DevFolder, drives: RemoteDrives) -> None:
    assert source.remote is not None
    drive = drives.get(source.remote)
    check_remote_dev_folder(drive, source, folder.path)
    try:
        drive.remove_folder(folder.path)
    finally:
        # Also raises if the connection is lost. Then the index stays as it is, until the source is indexed again.
        try:
            drive.get_entry(folder.path)
        except FileNotFoundError:
            remove_missing_files(connection, folder.path, source.remote, lambda _: True)
        else:
            remove_missing_files(connection, folder.path, source.remote, drive.is_missing)

def check_remote_dev_folder(drive: RemoteDrive, source: Source, path: str) -> None:
    """Raises an OSError if a folder is not, or no longer, a development folder in the source."""
    parent = posixpath.dirname(path)
    is_inside = path != source.path and PurePosixPath(path).is_relative_to(source.path)
    # The second part makes sure that no folder above it was replaced by a link to somewhere else.
    if not is_inside or posixpath.normpath(path) != path or drive.resolve(parent) != parent:
        raise RemoteError(f"{path} is not in the folder {source.path} anymore.")
    siblings = to_folder_content(drive.list_folder(parent)).files
    if not drive.get_entry(path).is_folder or not is_dev_folder(path, siblings, lambda p: to_folder_content(drive.list_folder(p))):
        raise RemoteError(f"{path} is not a development folder anymore. Search again to update the list.")
