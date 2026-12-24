from itertools import groupby
from sqlite3 import Connection
from pathlib import Path
import subprocess
from urllib.parse import quote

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
