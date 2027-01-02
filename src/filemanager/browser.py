"""
Lists and deletes the files and folders of a source, no matter whether they are indexed.

Folders are given by their path within the source, which is empty for the source itself. Symbolic links are shown, but
never followed, so nothing outside of the source can be reached.
"""

from collections.abc import Callable, Generator
import os
from pathlib import Path
import posixpath
import shutil
from sqlite3 import Connection, Error as DatabaseError
import stat
import sys
from threading import Event

from filemanager.crawler import remove_missing_files
from filemanager.database import delete_path_from_index, get_default_database_path
from filemanager.entities import FolderContent, FolderItem, ItemDeletionResult, ItemKind, RemoteLogin, Source, StoppedError
from filemanager.remote import open_drive
from filemanager.remotedrive import RemoteDrive, RemoteError
from filemanager.tasks import show_in_file_manager

def join_path(source: Source, folder: str, name: str = "") -> str:
    """Returns the absolute path of something in a source. Raises an OSError for paths that lead out of it."""
    parts = [*folder.split("/")] if folder else []
    if name:
        parts.append(name)
        if "/" in name:
            raise OSError(f"{name} is not a valid name.")
    if any(part in ("", ".", "..") or "\0" in part for part in parts):
        raise OSError(f"{folder} is not a valid folder.")
    return posixpath.join(source.path, *parts)

def check_folder(source: Source, folder: str, drive: RemoteDrive | None) -> str:
    """Returns the absolute path of a folder. Raises an OSError if it is gone, or if a link leads to somewhere else."""
    path = join_path(source, folder)
    if drive is not None:
        try:
            is_unchanged = drive.resolve(path) == path and drive.get_entry(path).is_folder
        except FileNotFoundError as error:
            raise FileNotFoundError(f"The folder {path} does not exist on the server.") from error
    else:
        if not os.path.isdir(path):
            raise FileNotFoundError(f"The folder {path} does not exist or is not available.")
        is_unchanged = Path(path).resolve() == Path(source.path).resolve() / folder
    if not is_unchanged:
        raise OSError(f"{path} is a link or not a folder, so it cannot be opened.")
    return path

def _get_kind(mode: int) -> ItemKind:
    if stat.S_ISDIR(mode):
        return "folder"
    if stat.S_ISREG(mode):
        return "file"
    return "link" if stat.S_ISLNK(mode) else "other"

def _is_valid_name(name: str) -> bool:
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True

def list_items(source: Source, folder: str, drive: RemoteDrive | None) -> FolderContent:
    """Lists a folder of a source, folders first. The drive is the connection to the server if the source is remote."""
    path = check_folder(source, folder, drive)
    items: list[FolderItem] = []
    unreadable_count = 0
    if drive is not None:
        items = [FolderItem(entry.name, _get_kind(entry.mode), entry.size_bytes, entry.modified) for entry in drive.list_folder(path)]
    else:
        with os.scandir(path) as entries:
            for entry in entries:
                if not _is_valid_name(entry.name):
                    unreadable_count += 1
                    continue
                try:
                    state = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue  # Deleted just now.
                items.append(FolderItem(entry.name, _get_kind(state.st_mode), state.st_size, state.st_mtime))
    items.sort(key=lambda item: (item.kind != "folder", item.name.casefold(), item.name))
    return FolderContent(items, unreadable_count)

def show_item(source: Source, folder: str, name: str) -> None:
    """Shows a file of a source on this computer in the desktop's file manager."""
    if source.remote is not None:
        raise OSError("Files on a server have to be downloaded instead.")
    check_folder(source, folder, None)
    show_in_file_manager(Path(join_path(source, folder, name)))

def open_download(
    source: Source, folder: str, name: str, choose_range: Callable[[int], tuple[int, int] | None] | None = None,
) -> tuple[int, Generator[bytes]]:
    """
    Starts to download a file from a server. Returns its size and its content in parts.

    choose_range gets the size and can return the first byte to download and the one to stop before.

    Uses a connection of its own, which is closed at the end, or once the iterator is not used anymore.
    """
    if source.remote is None:
        raise OSError("Only files on a server can be downloaded.")
    drive = open_drive(source.remote)
    try:
        path = posixpath.join(check_folder(source, folder, drive), name)
        entry = drive.get_entry(join_path(source, folder, name))
        if not entry.is_file:
            raise RemoteError(f"{path} is not a file.")

        byte_range = None if choose_range is None else choose_range(entry.size_bytes)

        def read() -> Generator[bytes]:
            with drive:
                yield b""
                yield from drive.read_file(path) if byte_range is None else drive.read_file(path, *byte_range)

        parts = read()
        # An iterator that was never started would not close the connection.
        next(parts)
        return entry.size_bytes, parts
    except BaseException:
        drive.close()
        raise

def get_downloads_folder() -> Path:
    return Path.home() / "Downloads"

def download_file(source: Source, folder: str, name: str, target_folder: Path, stopped: Event) -> Path:
    """
    Downloads a file from a server into a folder on this computer, and returns where it is. Never overwrites anything.

    Raises a StoppedError soon after stopped is set. Nothing is left behind if the download is not complete.
    """
    size, parts = open_download(source, folder, name)
    target_folder.mkdir(parents=True, exist_ok=True)
    target = target_folder / name
    number = 0
    while True:
        try:
            file = target.open("xb")
            break
        except FileExistsError:
            number += 1
            target = target_folder / f"{Path(name).stem} ({number}){Path(name).suffix}"
    try:
        with file:
            for part in parts:
                if stopped.is_set():
                    raise StoppedError
                file.write(part)
            if file.tell() != size:
                raise RemoteError(f"{name} was changed while it was downloaded. Try again.")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target

def delete_folder(connection: Connection, path: str, remote: RemoteLogin | None, drive: RemoteDrive | None) -> None:
    """
    Deletes a folder with everything in it from disk, or from its server, and its files from the index of every source.

    Raises an OSError if it could not be deleted completely. The files that are gone are removed from the index even then.
    """
    if drive is None:
        try:
            shutil.rmtree(path)
        finally:
            remove_missing_files(connection, path)
        return
    try:
        drive.remove_folder(path)
    finally:
        # Also raises if the connection is lost. Then the index stays as it is, until the source is indexed again.
        try:
            drive.get_entry(path)
        except FileNotFoundError:
            remove_missing_files(connection, path, remote, lambda _: True)
        else:
            remove_missing_files(connection, path, remote, drive.is_missing)

def _delete_file(connection: Connection, path: str, remote: RemoteLogin | None, drive: RemoteDrive | None) -> None:
    with connection:
        # Reserves the database first. If it is in use, this fails before the file is gone from the disk.
        connection.execute("BEGIN IMMEDIATE")
        if drive is None:
            os.unlink(path)
        else:
            drive.remove_file(path)
        delete_path_from_index(connection, path, remote)

def check_not_in_use(path: str) -> None:
    """Raises an OSError if this app itself needs a file or something in a folder on this computer."""
    target = Path(path).parent.resolve() / Path(path).name
    if any(Path(used).resolve().is_relative_to(target) for used in (sys.prefix, get_default_database_path())):
        raise OSError(f"{path} is used by filemanager itself.")

def _delete_item(connection: Connection, source: Source, folder: str, name: str, is_folder: bool, drive: RemoteDrive | None) -> None:
    path = join_path(source, folder, name)
    if drive is None:
        check_not_in_use(path)
        mode = os.lstat(path).st_mode
    else:
        mode = drive.get_entry(path).mode
    if stat.S_ISDIR(mode) != is_folder:
        raise OSError(f"{path} was replaced by something else. Reload the folder and try again.")
    if is_folder:
        delete_folder(connection, path, source.remote, drive)
    else:
        _delete_file(connection, path, source.remote, drive)

def delete_items(
    connection: Connection, source: Source, folder: str, items: dict[str, bool], drive: RemoteDrive | None,
    on_progress: Callable[[int, str], None] | None = None,
) -> ItemDeletionResult:
    """
    Deletes files and folders that are directly in a folder of a source, from disk and from the index of every source.

    The items map each name to whether it is a folder, as it was shown to the user. If it is not the same anymore, it is
    kept. Links are deleted, but not what they point to. on_progress is called before each one with the number that are done.
    """
    check_folder(source, folder, drive)
    for name in items:
        if not name:
            raise OSError("A name is missing.")  # Would be the folder itself.
        join_path(source, folder, name)
    result = ItemDeletionResult()
    for number, (name, is_folder) in enumerate(items.items()):
        if on_progress is not None:
            on_progress(number, name)
        try:
            _delete_item(connection, source, folder, name, is_folder, drive)
        except FileNotFoundError:
            result.failed.append((name, "It does not exist anymore."))
        except OSError as error:
            result.failed.append((name, str(error)))
        except DatabaseError as error:
            # The others would most likely fail too, each after waiting for the database.
            result.failed += [(other, f"The index could not be updated: {error}") for other in list(items)[number:]]
            break
        else:
            result.deleted.append(name)
    return result
