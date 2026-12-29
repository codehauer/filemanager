from collections.abc import Callable, Iterator
import os
from pathlib import Path
import shutil
from sqlite3 import Connection
import sys

from filemanager.crawler import remove_missing_files
from filemanager.entities import DevFolder, Source

GIT_FOLDER = ".git"

# These names are only used by development tools, so the name alone is enough to recognize them.
DEV_FOLDER_NAMES = {
    GIT_FOLDER, ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
    ".next", ".nuxt", ".svelte-kit", ".parcel-cache", ".turbo",
}

def _is_nuget_folder(path: Path) -> bool:
    """
    Whether a folder only contains packages restored by NuGet, each stored like Foo.1.0.0/Foo.1.0.0.nupkg.

    Every subfolder is checked, because JavaScript monorepos keep their own source code in a folder called packages.
    """
    try:
        packages = [entry for entry in path.iterdir() if entry.is_dir()]
        return bool(packages) and all((package / f"{package.name}.nupkg").is_file() for package in packages)
    except OSError:
        return False

# These names can also belong to ordinary folders, or to a folder with settings like ~/.gradle,
# so something else has to show that a tool created them.
DEV_FOLDER_CHECKS: dict[str, Callable[[Path], bool]] = {
    "venv": lambda path: (path / "pyvenv.cfg").is_file(),
    "env": lambda path: (path / "pyvenv.cfg").is_file(),
    "target": lambda path: any((path.parent / name).is_file() for name in ("Cargo.toml", "pom.xml")),
    ".gradle": lambda path: any(
        (path.parent / name).is_file()
        for name in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
    ),
    "packages": _is_nuget_folder,
}

def is_dev_folder(path: Path) -> bool:
    if path.name in DEV_FOLDER_NAMES:
        return True
    check = DEV_FOLDER_CHECKS.get(path.name)
    return check is not None and check(path)

def measure_folder(path: Path) -> tuple[int, int]:
    """Returns the number of files in a folder and their total size in bytes. Files that cannot be read are left out."""
    file_count = 0
    size_bytes = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                size_bytes += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
            file_count += 1
    return file_count, size_bytes

def find_dev_folders(source: Source) -> Iterator[DevFolder]:
    """
    Finds the development folders of a source on disk, whether they are indexed or not.

    Folders inside of a development folder are not listed separately. Symbolic links are not followed or listed.
    Other hidden folders are not searched, because installed programs keep their own node_modules
    and the like there, for example ~/.nvm or ~/.vscode.
    """
    source_path = Path(source.path)
    if not source_path.is_dir():
        raise FileNotFoundError(f"The folder {source_path} does not exist or is not available.")
    # Deleting the environment this app runs in would break it.
    own_environment = Path(sys.prefix).resolve()

    for folder, names, _ in os.walk(source_path):
        searched: list[str] = []
        for name in sorted(names):
            path = Path(folder, name)
            if path.is_symlink():
                continue
            if is_dev_folder(path):
                if not own_environment.is_relative_to(path.resolve()):
                    yield DevFolder(str(path), name, *measure_folder(path))
            elif not name.startswith("."):
                searched.append(name)
        # os.walk only continues with the folders that are left in this list.
        names[:] = searched

def delete_dev_folder(connection: Connection, folder: DevFolder) -> None:
    """
    Deletes a folder from disk and its files from the index of every source.

    Raises an OSError if it could not be deleted completely. The files that are gone are removed from the index even then.
    """
    try:
        shutil.rmtree(folder.path)
    finally:
        remove_missing_files(connection, folder.path)
