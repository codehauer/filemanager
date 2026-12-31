"""
Finds and deletes the empty folders of a source, whether it is indexed or not.

A folder is empty if there is nothing in it except for folders that are empty themselves. Everything else counts as
content, including symbolic links, and so do folders that cannot be read.
"""

from collections.abc import Callable
import os
from pathlib import Path
import posixpath
from threading import Event

from filemanager.browser import check_folder
from filemanager.devfolders import is_dev_folder, read_local_folder, to_folder_content
from filemanager.entities import EmptyFolder, EmptyFolderDeletionResult, Source, StoppedError
from filemanager.remote import RemoteDrives, open_drive
from filemanager.remotedrive import RemoteDrive, RemoteEntry

class _Search:
    """Collects the folders of a source while it is walked through. Each folder has to come after the one it is in."""

    def __init__(self, root: str, is_dev: Callable[[str, set[str]], bool]) -> None:
        """is_dev gets the path of a folder and the names of the files next to it."""
        self._root = root
        self._is_dev = is_dev
        self._subfolders: dict[str, list[str]] = {}
        """The paths of the folders in each folder that was read."""
        self._with_content: set[str] = set()
        self._private: set[str] = set()
        """Hidden and development folders, and everything in them."""

    def add(self, path: str, folder_names: list[str], file_names: set[str], has_content: bool) -> list[str]:
        """Adds a folder with what is in it. Returns the names of the folders in it to continue with."""
        self._subfolders[path] = [os.path.join(path, name) for name in folder_names]
        if has_content:
            self._with_content.add(path)
        is_private = path in self._private
        if is_private and has_content:
            return []  # Nothing in it would be listed, and it is certain that it is not empty.
        # Other names could not be shown to the user. These folders are never read, so they do not count as empty.
        chosen = [name for name in folder_names if _is_valid_name(name)]
        for name in chosen:
            folder = os.path.join(path, name)
            if is_private or name.startswith(".") or self._is_dev(folder, file_names):
                self._private.add(folder)
        return chosen

    def finish(self) -> list[EmptyFolder]:
        """Returns the topmost empty folders."""
        # Maps each empty folder to the number of folders below it. Goes backwards, so the inner folders come first.
        empty: dict[str, int] = {}
        for path in reversed(self._subfolders):
            subfolders = self._subfolders[path]
            if path not in self._with_content and all(folder in empty for folder in subfolders):
                empty[path] = sum(empty[folder] + 1 for folder in subfolders)

        found: list[EmptyFolder] = []
        for path, subfolders in self._subfolders.items():
            if path in empty and path != self._root:
                continue
            # What is in a hidden folder belongs to a program, but the folder itself is listed if it is empty.
            if path not in self._private:
                found += [EmptyFolder(folder, empty[folder]) for folder in subfolders if folder in empty]
        return sorted(found, key=lambda folder: (folder.path.casefold(), folder.path))

def _is_valid_name(name: str) -> bool:
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True

def find_empty_folders(source: Source, stopped: Event | None = None) -> list[EmptyFolder]:
    """
    Finds the topmost empty folders of a source. The source itself is never one of them.

    Empty folders in hidden folders and development folders are left out if these are not empty themselves, because
    programs can need them. For example, a Git repository without its empty folders can be broken.

    Raises a StoppedError soon after stopped is set.
    """
    if source.remote is not None:
        with open_drive(source.remote) as drive:
            return _find_remote_empty_folders(drive, source, stopped)

    root = str(Path(source.path))
    if not os.path.isdir(root):
        raise FileNotFoundError(f"The folder {root} does not exist or is not available.")
    search = _Search(root, lambda path, siblings: is_dev_folder(path, siblings, read_local_folder))
    # Folders that cannot be read are left out by os.walk.
    for path, folder_names, file_names in os.walk(root):
        if stopped is not None and stopped.is_set():
            raise StoppedError
        folders = [name for name in folder_names if not os.path.islink(os.path.join(path, name))]
        has_content = bool(file_names) or len(folders) < len(folder_names)
        # os.walk only continues with the folders that are left in this list.
        folder_names[:] = search.add(path, folders, set(file_names), has_content)
    return search.finish()

def _find_remote_empty_folders(drive: RemoteDrive, source: Source, stopped: Event | None) -> list[EmptyFolder]:
    search = _Search(
        source.path, lambda path, siblings: is_dev_folder(path, siblings, lambda p: to_folder_content(drive.list_folder(p))),
    )

    def choose_folders(path: str, entries: list[RemoteEntry]) -> list[RemoteEntry]:
        folders = {entry.name: entry for entry in entries if entry.is_folder}
        files = to_folder_content(entries).files
        return [folders[name] for name in search.add(path, list(folders), files, len(folders) < len(entries))]

    try:
        for _ in drive.walk(source.path, choose_folders, stopped):
            pass
    except FileNotFoundError as error:
        raise FileNotFoundError(f"The folder {source.location} does not exist.") from error
    return search.finish()

def _list_subfolders(path: str, drive: RemoteDrive | None) -> list[str]:
    """Returns the paths of the folders in a folder. Raises an OSError if there is anything else in it."""
    if drive is not None:
        entries = [(entry.path, entry.is_folder) for entry in drive.list_folder(path)]
    else:
        with os.scandir(path) as scanned:
            entries = [(entry.path, entry.is_dir(follow_symlinks=False)) for entry in scanned]
    if not all(is_folder for _, is_folder in entries):
        raise OSError(f"{path} is not empty anymore, so it was kept.")
    return [folder for folder, _ in entries]

def _delete_empty_folder(source: Source, path: str, drive: RemoteDrive | None) -> None:
    parent = Path(path).relative_to(source.path).parent.as_posix()
    # Makes sure that no folder above it was replaced by a link to somewhere else.
    check_folder(source, "" if parent == "." else parent, drive)
    is_folder = drive.get_entry(path).is_folder if drive is not None else os.path.isdir(path) and not os.path.islink(path)
    if not is_folder:
        raise OSError(f"{path} is not a folder anymore.")

    # Everything is checked before the first folder is deleted, so that a folder that is in use again stays complete.
    folders = [path]
    for folder in folders:  # Also goes through the ones that are added meanwhile.
        folders += _list_subfolders(folder, drive)
    # Only ever deletes single empty folders, so a file that was added just now cannot get lost.
    for folder in reversed(folders):
        if drive is None:
            os.rmdir(folder)
        else:
            drive.remove_empty_folder(folder)

def delete_empty_folders(
    source: Source, folders: list[EmptyFolder], on_progress: Callable[[int, str], None], stopped: Event | None = None,
) -> EmptyFolderDeletionResult:
    """
    Deletes empty folders of a source with the empty folders in them. Folders that are not empty anymore are kept.

    The index does not change, because it only contains files. on_progress is called before each folder with the number
    that are done. Ends early if stopped is set.
    """
    result = EmptyFolderDeletionResult()
    with RemoteDrives() as drives:
        for number, folder in enumerate(folders):
            if stopped is not None and stopped.is_set():
                break
            on_progress(number, posixpath.basename(folder.path))
            try:
                _delete_empty_folder(source, folder.path, None if source.remote is None else drives.get(source.remote))
            except FileNotFoundError:
                result.failed.append((folder, f"{folder.path} does not exist anymore."))
            except OSError as error:
                result.failed.append((folder, str(error)))
            else:
                result.deleted.append(folder)
    return result
