"""Runs the slow work of the web interface in background threads and keeps track of its progress."""

from collections import deque
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import Path
from sqlite3 import Error as DatabaseError, connect
from threading import Event, Lock, RLock, Thread
import time
from typing import Literal

from filemanager.crawler import index_files
from filemanager.database import get_ntfy_settings, get_source_totals
from filemanager.devfolders import delete_dev_folder, find_dev_folders
from filemanager.dvd import DvdConverter, find_dvd_folders, read_dvd
from filemanager.emptyfolders import find_empty_folders
from filemanager.entities import DevFolder, Dvd, EmptyFolder, Source, StoppedError
from filemanager.formatting import format_size, plural
from filemanager.notifications import send_index_notification
from filemanager.remote import RemoteDrives
from filemanager.remotedrive import RemoteDrive
from filemanager.tasks import sources_overlap, summarize_indexing

Severity = Literal["info", "error"]

class ConflictError(Exception):
    """Something cannot be done right now, because of other work that is still running."""

@dataclass
class Message:
    id: int
    title: str
    text: str
    severity: Severity

@dataclass
class IndexJob:
    source: Source
    done: int = 0
    total: int | None = None
    """Unknown while the files are still being listed."""

@dataclass
class Deletion:
    """The progress of deleting duplicates, or files and folders that were chosen in the file browser."""
    total: int
    done: int = 0
    current_name: str = ""

    def report(self, done: int, name: str) -> None:
        self.done, self.current_name = done, name

@dataclass
class DevFolderJob:
    source: Source
    status: Literal["searching", "ready", "deleting", "failed"] = "searching"
    folders: list[DevFolder] = field(default_factory=list[DevFolder])
    error: str = ""
    delete_done: int = 0
    delete_total: int = 0
    current_path: str = ""
    cancelled: Event = field(default_factory=Event)

@dataclass
class EmptyFolderJob:
    source: Source
    status: Literal["searching", "ready", "failed"] = "searching"
    folders: list[EmptyFolder] = field(default_factory=list[EmptyFolder])
    error: str = ""
    cancelled: Event = field(default_factory=Event)

@dataclass
class DvdJob:
    source: Source
    status: Literal["searching", "ready", "failed"] = "searching"
    dvds: list[Dvd] = field(default_factory=list[Dvd])
    error: str = ""
    read_done: int = 0
    read_total: int = 0
    current_path: str = ""
    cancelled: Event = field(default_factory=Event)

class Jobs:
    """
    All background work and what it reports.

    Whoever starts work, or changes files or sources, has to hold the lock while checking that nothing conflicts
    with it. The attributes can be read without the lock to show the progress.
    """

    def __init__(self, database_path: str) -> None:
        self.lock = RLock()
        self.indexing: dict[int, IndexJob] = {}
        self.dev_folders: dict[int, DevFolderJob] = {}
        self.empty_folders: dict[int, EmptyFolderJob] = {}
        self.dvds: dict[int, DvdJob] = {}
        self.converter: DvdConverter | None = None
        self.deletion: Deletion | None = None
        self.revision = 0
        """Changes whenever background work has changed the index, so that pages know when to load it again."""
        self.messages: deque[Message] = deque(maxlen=50)
        """Short messages that every open page shows once."""
        self.notices: dict[int, Message] = {}
        """Messages that stay visible until they are dismissed."""
        # Kept open, because connecting again for every folder that is opened would take too long.
        self._browsing_drives = RemoteDrives()
        self._browsing_lock = Lock()
        self._database_path = database_path
        self._stopped = Event()
        self._ids = count(1)
        self._unfinished: list[Thread] = []
        """Threads that change files on disk and have to end properly before the app quits."""

    def _start(self, target: Callable[[], None], must_finish: bool = False) -> None:
        thread = Thread(target=target, daemon=True)
        if must_finish:
            self._unfinished = [other for other in self._unfinished if other.is_alive()] + [thread]
        thread.start()

    def shut_down(self) -> None:
        """Stops all work. Waits until no file is being changed anymore, so nothing is left half done."""
        self._stopped.set()
        for job in [*self.dev_folders.values(), *self.empty_folders.values(), *self.dvds.values()]:
            job.cancelled.set()
        converter = self.converter
        if converter is not None:
            converter.stop()
        for thread in self._unfinished:
            thread.join()
        self.close_browsing_drives()

    # Browsing

    def get_browsing_drive(self, source: Source) -> RemoteDrive | None:
        """Returns the connection to the server of a source, or None if the source is on this computer."""
        if source.remote is None:
            return None
        with self._browsing_lock:
            return self._browsing_drives.get(source.remote)

    def close_browsing_drives(self) -> None:
        """Makes browsing connect again, because a connection does not work anymore or the login may have changed."""
        with self._browsing_lock:
            self._browsing_drives.close()

    def notify(self, title: str, text: str = "", severity: Severity = "info") -> None:
        self.messages.append(Message(next(self._ids), title, text, severity))

    def _add_notice(self, title: str, text: str, severity: Severity = "info") -> None:
        message = Message(next(self._ids), title, text, severity)
        self.notices[message.id] = message

    # Checking for conflicts

    def check_not_indexing(self, source: Source) -> None:
        if source.id in self.indexing:
            raise ConflictError(f"{source.name} is still being indexed, try again when it is done.")

    def check_no_overlapping_indexing(self, source: Source) -> None:
        # Indexing fails when files disappear, so sources that share files with this one must not be indexed either.
        for job in list(self.indexing.values()):
            if sources_overlap(source, job.source):
                raise ConflictError(f"{job.source.name} is still being indexed, try again when it is done.")

    def check_not_deleting_folders(self) -> None:
        if any(job.status == "deleting" for job in list(self.dev_folders.values())):
            raise ConflictError("Development folders are still being deleted, try again when that is done.")

    def check_not_converting(self, source: Source) -> None:
        if self.converter is not None and sources_overlap(source, self.converter.source):
            raise ConflictError("DVDs in this folder are being converted, try again when they are done.")

    # Deleting files

    @contextmanager
    def track_deletion(self, total: int) -> Generator[Deletion]:
        """Shows the progress of a deletion while it runs. The lock has to be held, so there is only one at a time."""
        self.deletion = Deletion(total)
        try:
            yield self.deletion
        finally:
            self.deletion = None

    # Indexing

    def start_indexing(self, source: Source) -> None:
        assert source.id is not None
        with self.lock:
            if source.id in self.indexing:
                raise ConflictError(f"{source.name} is already being indexed.")
            self.check_not_converting(source)
            self.check_not_deleting_folders()
            job = self.indexing[source.id] = IndexJob(source)
        self._start(lambda: self._index(job))

    def _index(self, job: IndexJob) -> None:
        source = job.source
        assert source.id is not None
        started = time.monotonic()

        def on_progress(done: int, total: int) -> None:
            job.done, job.total = done, total

        try:
            with closing(connect(self._database_path)) as connection:
                result = index_files(connection, source, on_progress, self._stopped)
                seconds = time.monotonic() - started
                file_count, size_bytes = get_source_totals(connection, source)
                # Read only now, so that changes made while indexing apply.
                settings = get_ntfy_settings(connection)
                summary = summarize_indexing(connection, source, result, seconds) if settings.topic else None
        except StoppedError:
            return
        except Exception as error:
            self._indexing_finished(source.id)
            self.notify(f"Indexing {source.name} failed", str(error), "error")
            return

        self._indexing_finished(source.id)
        self.notify(f"Indexed {source.name}", f"{plural(file_count, 'file')}, {format_size(size_bytes)}")
        if summary is not None:
            try:
                send_index_notification(settings, source, summary)
            except OSError as error:
                self.notify("Could not send phone notification", str(error), "error")

    def _indexing_finished(self, source_id: int) -> None:
        self.indexing.pop(source_id, None)
        self.revision += 1

    # Development folders

    def search_dev_folders(self, source: Source) -> None:
        assert source.id is not None
        with self.lock:
            previous = self.dev_folders.get(source.id)
            if previous is not None:
                if previous.status == "deleting":
                    return  # Shows the progress of deleting instead.
                previous.cancelled.set()
            self.check_no_overlapping_indexing(source)
            job = self.dev_folders[source.id] = DevFolderJob(source)
        self._start(lambda: self._search_dev_folders(job))

    def _search_dev_folders(self, job: DevFolderJob) -> None:
        folders: list[DevFolder] = []
        try:
            for folder in find_dev_folders(job.source, job.cancelled):
                if job.cancelled.is_set():
                    return
                folders.append(folder)
        except StoppedError:
            return
        except OSError as error:
            job.error = str(error)
            job.status = "failed"
            return
        job.folders = sorted(folders, key=lambda folder: (-folder.size_bytes, folder.path))
        job.status = "ready"

    def delete_dev_folders(self, source: Source, paths: set[str]) -> None:
        """Deletes folders that were found before. Other paths are refused, so only development folders can be deleted."""
        assert source.id is not None
        with self.lock:
            job = self.dev_folders.get(source.id)
            if job is None or job.status != "ready":
                raise ConflictError("The development folders have to be searched first.")
            folders = [folder for folder in job.folders if folder.path in paths]
            if not folders or len(folders) != len(paths):
                raise ConflictError("The list of folders is outdated, search again.")
            self.check_no_overlapping_indexing(source)
            job.delete_done, job.delete_total, job.current_path = 0, len(folders), ""
            job.status = "deleting"
        self._start(lambda: self._delete_dev_folders(job, folders), must_finish=True)

    def _delete_dev_folders(self, job: DevFolderJob, folders: list[DevFolder]) -> None:
        deleted: list[DevFolder] = []
        errors: list[str] = []
        try:
            with closing(connect(self._database_path)) as connection, RemoteDrives() as drives:
                for folder in folders:
                    if job.cancelled.is_set():
                        break
                    job.current_path = folder.path
                    try:
                        delete_dev_folder(connection, job.source, folder, drives)
                    except OSError as error:
                        errors.append(str(error))
                    else:
                        deleted.append(folder)
                    job.delete_done += 1
        except DatabaseError as error:
            errors.append(f"The index could not be updated: {error}")
        finally:
            gone = {folder.path for folder in deleted}
            job.folders = [folder for folder in job.folders if folder.path not in gone]
            job.status = "ready"
            self.revision += 1

        if deleted:
            self.notify(f"Deleted {plural(len(deleted), 'folder')}", format_size(sum(folder.size_bytes for folder in deleted)))
        if errors:
            more = f" … and {len(errors) - 1:,} more" if len(errors) > 1 else ""
            self.notify("Could not delete everything", errors[0] + more, "error")

    # Empty folders

    def search_empty_folders(self, source: Source) -> None:
        assert source.id is not None
        with self.lock:
            previous = self.empty_folders.get(source.id)
            if previous is not None:
                previous.cancelled.set()
            job = self.empty_folders[source.id] = EmptyFolderJob(source)
        self._start(lambda: self._search_empty_folders(job))

    def _search_empty_folders(self, job: EmptyFolderJob) -> None:
        try:
            job.folders = find_empty_folders(job.source, job.cancelled)
        except StoppedError:
            return
        except OSError as error:
            job.error = str(error)
            job.status = "failed"
            return
        job.status = "ready"

    # DVDs

    def search_dvds(self, source: Source) -> None:
        assert source.id is not None
        with self.lock:
            previous = self.dvds.get(source.id)
            if previous is not None:
                previous.cancelled.set()
            job = self.dvds[source.id] = DvdJob(source)
        self._start(lambda: self._search_dvds(job))

    def _search_dvds(self, job: DvdJob) -> None:
        dvds: list[Dvd] = []
        try:
            folders = find_dvd_folders(job.source)
            job.read_total = len(folders)
            for folder in folders:
                if job.cancelled.is_set():
                    return
                job.current_path = str(folder)
                dvds.append(read_dvd(folder))
                job.read_done += 1
        except OSError as error:
            job.error = str(error)
            job.status = "failed"
            return
        job.dvds = dvds
        job.status = "ready"

    def start_converting(self, source: Source, choices: dict[str, bool]) -> None:
        """Converts DVDs that were found before. The choices tell for each path whether to convert all of its titles."""
        assert source.id is not None
        with self.lock:
            if self.converter is not None:
                raise ConflictError("Other DVDs are still being converted.")
            job = self.dvds.get(source.id)
            if job is None or job.status != "ready":
                raise ConflictError("The DVDs have to be searched first.")
            dvds = [
                replace(dvd, all_titles=choices[dvd.path])
                for dvd in job.dvds if dvd.path in choices and dvd.error is None
            ]
            if not dvds or len(dvds) != len(choices):
                raise ConflictError("The list of DVDs is outdated, search again.")
            self.check_no_overlapping_indexing(source)
            converter = self.converter = DvdConverter(self._database_path, source, dvds)
            # The list is outdated as soon as the first folder is deleted.
            del self.dvds[source.id]
        self._start(lambda: self._convert(converter), must_finish=True)

    def _convert(self, converter: DvdConverter) -> None:
        try:
            converter.run()
        finally:
            self.converter = None
            self.revision += 1

        # Converting can take hours, so the results stay visible until they are dismissed.
        if converter.converted:
            old_bytes = sum(dvd.size_bytes for dvd in converter.converted)
            self._add_notice(
                f"Converted {plural(len(converter.converted), 'DVD')}",
                f"{format_size(old_bytes)} → {format_size(converter.new_bytes)}",
            )
        if converter.errors:
            self._add_notice(f"{plural(len(converter.errors), 'DVD')} had problems", "\n".join(converter.errors), "error")
        if converter.was_stopped:
            self.notify("Converting stopped", "DVDs that were not finished were kept.")

def split_path(path: str, source: Source) -> tuple[str, str]:
    """Splits a path into its folder, relative to the source if it is inside of it, and its name. The folder can be empty."""
    full_path = Path(path)
    source_path = Path(source.path)
    shown = full_path.relative_to(source_path) if full_path.is_relative_to(source_path) else full_path
    folder = str(shown.parent)
    return "" if folder == "." else folder, full_path.name
