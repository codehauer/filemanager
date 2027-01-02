"""The web interface: a server, by default for this computer only, with an API and the pages built from the web folder."""

from argparse import ArgumentParser, ArgumentTypeError, Namespace
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, closing, suppress
from ipaddress import ip_address
import os
from pathlib import Path
import re
from socket import gethostname
from sqlite3 import Connection, Error as DatabaseError, connect
import sys
from typing import Annotated, Literal
from urllib.parse import quote
import webbrowser

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn

from filemanager.browser import delete_items, list_items, open_download, show_item
from filemanager.database import (
    add_source, create_tables, delete_source, get_default_database_path, get_file, get_ntfy_settings,
    get_password_hash, get_source_totals, get_sources, get_totals_by_source, has_text, reset_source, save_ntfy_settings,
    save_password_hash, search_files, set_source_ocr,
)
from filemanager.dvd import is_handbrake_installed
from filemanager.emptyfolders import delete_empty_folders
from filemanager.entities import DEFAULT_NTFY_SERVER, Dvd, File, ItemKind, NtfySettings, RemoteLogin, RemoteProtocol, Source
from filemanager.folders import delete_duplicate_folders, find_duplicate_folders, get_freeable_bytes
from filemanager.jobs import ConflictError, Jobs, Message, split_path
from filemanager.login import (
    MAX_PASSWORD_LENGTH, SESSION_SECONDS, LoginGuard, TooManyFailuresError, ask_for_password, hash_password, is_logged_in, log_out,
)
from filemanager.notifications import is_valid_server_url, is_valid_topic
from filemanager.ocr import OCR_MISSING_MESSAGE, is_ocr_installed
from filemanager.preview import PreviewKind, find_local_file, get_media_type, read_preview
from filemanager.remote import RemoteDrives, UnknownHostKeyError, check_remote_folder, clean_host, forget_unused_password
from filemanager.remotedrive import RemoteError
from filemanager.remotelog import remote_log
from filemanager.tasks import (
    delete_duplicates, find_cross_source_duplicates, find_file_duplicates, get_file_type_stats, show_file as show_file_of_source, sources_overlap,
)

PAGES_FOLDER = Path(__file__).parent / "webui"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
HOST_VARIABLE = "FILEMANAGER_HOST"
PORT_VARIABLE = "FILEMANAGER_PORT"
DOMAIN_VARIABLE = "FILEMANAGER_DOMAIN"
MAX_SEARCH_RESULTS = 100

REQUIRED_HEADER = "X-Filemanager"
SESSION_COOKIE = "filemanager_session"
# The only part of the API that can be used without being logged in.
SESSION_PATH = "/api/session"
# An SVG image that is opened in a tab of its own could run scripts, which must not be able to use the API.
SVG_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox; frame-ancestors 'none'"
# Browsers show PDFs with a viewer that keeps them away from the page, but has to be in a frame.
PDF_POLICY = "frame-ancestors 'self'"
# If one of them is there, the request came through a proxy, so probably from another computer.
PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP")
PASSWORD_MISSING_MESSAGE = "The web app needs a password before other computers can use it. Set one with: filemanager --set-password"

# What the API receives and returns

class LoginState(BaseModel):
    is_required: bool
    """Whether there is a password. Without one, the app can only be used on this computer."""
    is_logged_in: bool

class Login(BaseModel):
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)

class SourceData(BaseModel):
    id: int
    name: str
    path: str
    """The folder as it is shown to the user, with the server if it is remote."""
    is_remote: bool
    ocr_enabled: bool
    file_count: int
    size_bytes: int

class NewRemote(BaseModel):
    protocol: RemoteProtocol
    host: str
    port: int = Field(ge=1, le=65535)
    username: str
    password: str = ""
    """Empty to log in with an SSH key. Always needed for Nextcloud."""
    trusted_fingerprint: str | None = None
    """Set once the user has confirmed the key of an unknown server."""

class NewSource(BaseModel):
    name: str
    path: str
    ocr_enabled: bool = True
    remote: NewRemote | None = None

class OcrSetting(BaseModel):
    enabled: bool

class Features(BaseModel):
    is_ocr_installed: bool

class IndexProgress(BaseModel):
    source_id: int
    source_name: str
    done: int
    total: int | None

class ConversionProgress(BaseModel):
    source_name: str
    dvd_name: str
    number: int
    count: int
    progress: float
    eta_seconds: int | None
    is_stopping: bool

class DeletionProgress(BaseModel):
    done: int
    total: int
    current_name: str

class MessageData(BaseModel):
    id: int
    title: str
    text: str
    severity: Literal["info", "error"]

class Activity(BaseModel):
    revision: int
    indexing: list[IndexProgress]
    conversion: ConversionProgress | None
    deletion: DeletionProgress | None
    messages: list[MessageData]
    notices: list[MessageData]

class RemoteLogEntryData(BaseModel):
    id: int
    started: float
    server: str
    command: str
    status: Literal["running", "done", "failed", "stopped"]
    seconds: float
    detail: str

class ComparableSource(BaseModel):
    id: int
    name: str
    path: str
    reason: str | None
    """Why the source cannot be compared, or None if it can."""

class FileData(BaseModel):
    id: int
    source_id: int
    path: str
    folder: str
    name: str

class DuplicateGroup(BaseModel):
    size_bytes: int
    files: list[FileData]

class Duplicates(BaseModel):
    total_bytes: int
    """Size of all files in the sources, not only of the duplicates."""
    groups: list[DuplicateGroup]

class DuplicateSelection(BaseModel):
    source_ids: list[int] = Field(min_length=1, max_length=2)
    file_ids: list[int]
    approved_ids: list[int] = []
    """The files that may be deleted without leaving a copy, because the user explicitly agreed to it."""

class DuplicateFolderGroup(DuplicateGroup):
    """The files are the folders here."""
    file_count: int
    names_differ: bool

class DuplicateFolders(BaseModel):
    total_bytes: int
    """Size of all files in the sources, not only of the duplicates."""
    freeable_bytes: int
    development_count: int
    """How many groups there are with development folders, whether they are included or not."""
    groups: list[DuplicateFolderGroup]

class ChosenFolder(BaseModel):
    source_id: int
    path: str

class DuplicateFolderSelection(BaseModel):
    source_ids: list[int] = Field(min_length=1, max_length=2)
    folders: list[ChosenFolder] = Field(min_length=1)

class KeptFile(BaseModel):
    path: str
    reason: str

class DeletedDuplicates(BaseModel):
    deleted_ids: list[int]
    kept: list[KeptFile]

class DeletedFolders(BaseModel):
    deleted_paths: list[str]
    freed_bytes: int
    kept: list[KeptFile]

class TypeStats(BaseModel):
    name: str
    file_count: int
    size_bytes: int
    suffixes: list[tuple[str, int]]

class Statistics(BaseModel):
    types: list[TypeStats]

class SnippetPart(BaseModel):
    text: str
    is_match: bool

class SearchResultData(BaseModel):
    file: FileData
    size_bytes: int
    snippet: list[SnippetPart]

class SearchResults(BaseModel):
    is_searchable: bool
    is_limited: bool
    results: list[SearchResultData]

class ItemData(BaseModel):
    name: str
    kind: ItemKind
    size_bytes: int
    modified: float

class FolderItems(BaseModel):
    items: list[ItemData]
    unreadable_count: int

class PreviewData(BaseModel):
    kind: PreviewKind
    size_bytes: int
    modified: float
    text: str
    """Only for texts. Everything else has to be loaded separately."""
    is_truncated: bool

class ChosenItem(BaseModel):
    name: str = Field(min_length=1)
    is_folder: bool

class ItemLocation(BaseModel):
    folder: str
    name: str = Field(min_length=1)

class ItemSelection(BaseModel):
    folder: str
    items: list[ChosenItem] = Field(min_length=1)

class FailedItem(BaseModel):
    name: str
    reason: str

class DeletedItems(BaseModel):
    deleted: list[str]
    failed: list[FailedItem]

class DevFolderData(BaseModel):
    path: str
    name: str
    parent: str
    file_count: int
    size_bytes: int

class DevFolders(BaseModel):
    status: Literal["idle", "searching", "ready", "deleting", "failed"]
    folders: list[DevFolderData] = []
    error: str = ""
    delete_done: int = 0
    delete_total: int = 0
    current_path: str = ""

class DevFolderSelection(BaseModel):
    paths: list[str]

class EmptyFolderData(BaseModel):
    path: str
    name: str
    parent: str
    subfolder_count: int

class EmptyFolders(BaseModel):
    status: Literal["idle", "searching", "ready", "failed"]
    folders: list[EmptyFolderData] = []
    error: str = ""

class EmptyFolderSelection(BaseModel):
    paths: list[str] = Field(min_length=1)

class DeletedEmptyFolders(BaseModel):
    deleted_paths: list[str]
    kept: list[KeptFile]

class DvdData(BaseModel):
    path: str
    folder: str
    name: str
    size_bytes: int
    title_count: int
    main_seconds: float
    all_seconds: float
    unreadable_titles: int
    error: str | None

class Dvds(BaseModel):
    status: Literal["idle", "searching", "ready", "failed"]
    dvds: list[DvdData] = []
    error: str = ""
    read_done: int = 0
    read_total: int = 0
    current_path: str = ""

class DvdChoice(BaseModel):
    path: str
    all_titles: bool

class DvdSelection(BaseModel):
    dvds: list[DvdChoice]

class SettingsData(BaseModel):
    ntfy_topic: str
    ntfy_server_url: str

class FolderEntry(BaseModel):
    name: str
    path: str

class FolderListing(BaseModel):
    path: str
    parent: str | None
    home: str
    folders: list[FolderEntry]

# Shared by all requests

def get_jobs(request: Request) -> Jobs:
    return request.app.state.jobs

def get_connection(request: Request) -> Iterator[Connection]:
    # Every request gets its own connection. FastAPI may use different threads for one request, but never at the same time.
    with closing(connect(request.app.state.database_path, check_same_thread=False)) as connection:
        yield connection

JobsDependency = Annotated[Jobs, Depends(get_jobs)]
ConnectionDependency = Annotated[Connection, Depends(get_connection)]

def find_source(connection: Connection, source_id: int) -> Source:
    source = next((source for source in get_sources(connection) if source.id == source_id), None)
    if source is None:
        raise HTTPException(404, "This source does not exist anymore.")
    return source

def to_source_data(source: Source, totals: tuple[int, int]) -> SourceData:
    assert source.id is not None
    return SourceData(
        id=source.id, name=source.name, path=source.location, is_remote=source.remote is not None, ocr_enabled=source.ocr_enabled,
        file_count=totals[0], size_bytes=totals[1],
    )

def to_file_data(file: File, source: Source) -> FileData:
    assert file.id is not None
    folder, name = split_path(file.path, source)
    return FileData(id=file.id, source_id=file.source_id, path=file.path, folder=folder, name=name)

def to_message_data(message: Message) -> MessageData:
    return MessageData(id=message.id, title=message.title, text=message.text, severity=message.severity)

api = APIRouter(prefix="/api")

# Login

@api.get("/session")
def read_login_state(request: Request, connection: ConnectionDependency) -> LoginState:
    return LoginState(
        is_required=get_password_hash(connection) is not None,
        is_logged_in=find_login_problem(request, connection) is None,
    )

@api.post("/session", status_code=204)
def log_in(data: Login, request: Request, response: Response, connection: ConnectionDependency) -> None:
    guard: LoginGuard = request.app.state.login_guard
    client = "" if request.client is None else request.client.host
    try:
        token = guard.log_in(connection, data.password, client)
    except TooManyFailuresError as error:
        raise HTTPException(429, str(error)) from None
    if token is None:
        raise HTTPException(401, "The password is wrong.")
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
        # The domain is only meant to be used with HTTPS, even if the proxy does not tell that it was used.
        secure=request.url.scheme == "https" or request.url.hostname == request.app.state.domain,
    )

@api.delete("/session", status_code=204)
def end_session(request: Request, response: Response, connection: ConnectionDependency) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token is not None:
        log_out(connection, token)
    response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="strict")

def find_login_problem(request: Request, connection: Connection) -> str | None:
    """Returns why a request must not use the API, or None if it may."""
    if get_password_hash(connection) is not None:
        return None if is_logged_in(connection, request.cookies.get(SESSION_COOKIE)) else "Please log in."
    # The password can also be removed while the server is running, which must not open it to everyone.
    is_from_proxy = any(header in request.headers for header in PROXY_HEADERS)
    return PASSWORD_MISSING_MESSAGE if request.app.state.requires_password or is_from_proxy else None

# Background work

@api.get("/activity")
def read_activity(jobs: JobsDependency) -> Activity:
    converter = jobs.converter
    conversion = None
    if converter is not None:
        conversion = ConversionProgress(
            source_name=converter.source.name,
            dvd_name=Path(converter.dvds[converter.current].path).name,
            number=converter.current + 1,
            count=len(converter.dvds),
            progress=converter.progress,
            eta_seconds=converter.eta_seconds,
            is_stopping=converter.was_stopped,
        )
    # Read only once, since it can end at any time.
    deletion = jobs.deletion
    return Activity(
        revision=jobs.revision,
        indexing=[
            IndexProgress(source_id=source_id, source_name=job.source.name, done=job.done, total=job.total)
            for source_id, job in list(jobs.indexing.items())
        ],
        conversion=conversion,
        deletion=None if deletion is None else DeletionProgress(
            done=deletion.done, total=deletion.total, current_name=deletion.current_name,
        ),
        messages=[to_message_data(message) for message in list(jobs.messages)],
        notices=[to_message_data(message) for message in list(jobs.notices.values())],
    )

@api.delete("/notices/{notice_id}", status_code=204)
def dismiss_notice(notice_id: int, jobs: JobsDependency) -> None:
    jobs.notices.pop(notice_id, None)

@api.get("/remote-log")
def read_remote_log() -> list[RemoteLogEntryData]:
    """Lists what is running on servers and what was run last, for the console of the pages."""
    return [
        RemoteLogEntryData(
            id=entry.id, started=entry.started, server=entry.server, command=entry.command,
            status=entry.status, seconds=entry.seconds, detail=entry.detail,
        )
        for entry in remote_log.get_entries()
    ]

# Optional features

@api.get("/features")
def read_features() -> Features:
    return Features(is_ocr_installed=is_ocr_installed())

# Sources

@api.get("/sources")
def list_sources(connection: ConnectionDependency) -> list[SourceData]:
    totals = get_totals_by_source(connection)
    return [to_source_data(source, totals.get(source.id or 0, (0, 0))) for source in get_sources(connection)]

@api.post("/sources", status_code=201)
def create_source(data: NewSource, connection: ConnectionDependency, jobs: JobsDependency) -> SourceData:
    name = data.name.strip()
    raw_path = data.path.strip()
    if not name:
        raise HTTPException(422, "Please enter a name.")
    if data.remote is not None:
        source = create_remote_source(name, raw_path, data.ocr_enabled, data.remote, jobs)
        return to_source_data(add_source(connection, source), (0, 0))
    if not raw_path:
        raise HTTPException(422, "Please choose a folder.")
    path = expand_path(raw_path)
    if not path.is_dir():
        raise HTTPException(422, f"{path} is not a directory.")
    ocr_enabled = data.ocr_enabled and is_ocr_installed()
    source = add_source(connection, Source(id=None, name=name, path=str(path), ocr_enabled=ocr_enabled))
    return to_source_data(source, (0, 0))

def create_remote_source(name: str, path: str, reads_text: bool, remote: NewRemote, jobs: Jobs) -> Source:
    try:
        host = clean_host(remote.protocol, remote.host)
    except OSError as error:
        raise HTTPException(422, str(error)) from error
    username = remote.username.strip()
    if not host or not username:
        raise HTTPException(422, "Please enter the server and the user name.")
    if remote.protocol == "webdav" and not remote.password:
        raise HTTPException(422, "Please enter an app password.")
    login = RemoteLogin(host, remote.port, username, uses_password=bool(remote.password), protocol=remote.protocol)
    folder = check_remote_folder(login, path, remote.password or None, remote.trusted_fingerprint)
    jobs.close_browsing_drives()  # They could still use an old password.
    return Source(id=None, name=name, path=folder, ocr_enabled=reads_text, remote=login)

@api.delete("/sources/{source_id}", status_code=204)
def remove_source(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    with jobs.lock:
        source = find_source(connection, source_id)
        jobs.check_not_indexing(source)
        delete_source(connection, source)
        forget_unused_password(source, get_sources(connection))
    if source.remote is not None:
        jobs.close_browsing_drives()

@api.put("/sources/{source_id}/ocr", status_code=204)
def change_ocr(source_id: int, data: OcrSetting, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    with jobs.lock:
        source = find_source(connection, source_id)
        if data.enabled and source.remote is None and not is_ocr_installed():
            raise HTTPException(409, OCR_MISSING_MESSAGE)
        jobs.check_not_indexing(source)
        set_source_ocr(connection, source, data.enabled)

@api.post("/sources/{source_id}/index", status_code=202)
def start_indexing(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    with jobs.lock:
        jobs.start_indexing(find_source(connection, source_id))

@api.delete("/sources/{source_id}/index", status_code=204)
def reset_index(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    with jobs.lock:
        source = find_source(connection, source_id)
        jobs.check_not_indexing(source)
        reset_source(connection, source)

@api.get("/sources/{source_id}/statistics")
def read_statistics(source_id: int, connection: ConnectionDependency) -> Statistics:
    stats = get_file_type_stats(connection, find_source(connection, source_id))
    return Statistics(
        types=[
            TypeStats(name=s.name, file_count=s.file_count, size_bytes=s.size_bytes, suffixes=s.suffixes.most_common())
            for s in stats
        ],
    )

@api.get("/sources/{source_id}/search")
def search(source_id: int, connection: ConnectionDependency, q: str = "") -> SearchResults:
    source = find_source(connection, source_id)
    results = search_files(connection, source, q, MAX_SEARCH_RESULTS)
    return SearchResults(
        is_searchable=has_text(connection, source),
        is_limited=len(results) == MAX_SEARCH_RESULTS,
        results=[
            SearchResultData(
                file=to_file_data(result.file, source),
                size_bytes=result.file.size_bytes,
                snippet=[SnippetPart(text=text, is_match=is_match) for text, is_match in result.snippet],
            )
            for result in results
        ],
    )

# Duplicates

@api.get("/sources/{source_id}/comparable")
def list_comparable_sources(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> list[ComparableSource]:
    source = find_source(connection, source_id)
    totals = get_totals_by_source(connection)

    def find_reason(other: Source) -> str | None:
        if other.id in jobs.indexing:
            return "being indexed"
        if other.id not in totals:
            return "not indexed"
        if sources_overlap(source, other):
            return "folders overlap"
        return None

    return [
        ComparableSource(id=other.id, name=other.name, path=other.location, reason=find_reason(other))
        for other in get_sources(connection) if other.id is not None and other.id != source_id
    ]

SourceIds = Annotated[list[int], Query(alias="source", min_length=1, max_length=2)]

@api.get("/duplicates")
def list_duplicates(source_ids: SourceIds, connection: ConnectionDependency, jobs: JobsDependency) -> Duplicates:
    """Lists the duplicates within one source or, with two sources, the files that exist in both. Biggest savings first."""
    sources = {source_id: find_source(connection, source_id) for source_id in source_ids}
    for source in sources.values():
        jobs.check_not_indexing(source)

    if len(sources) == 1:
        groups = find_file_duplicates(connection, *sources.values())
    else:
        try:
            groups = find_cross_source_duplicates(connection, *sources.values())
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
    groups.sort(key=lambda group: group[0].size_bytes * (len(group) - 1), reverse=True)
    return Duplicates(
        total_bytes=sum(get_source_totals(connection, source)[1] for source in sources.values()),
        groups=[
            DuplicateGroup(size_bytes=group[0].size_bytes, files=[to_file_data(file, sources[file.source_id]) for file in group])
            for group in groups
        ],
    )

@api.post("/duplicates/delete")
def delete_selected_duplicates(
    data: DuplicateSelection, connection: ConnectionDependency, jobs: JobsDependency
) -> DeletedDuplicates:
    """Deletes files from disk. The last copy in the given sources is kept, unless deleting it was approved."""
    # Requests run in parallel. Without the lock, deleting two copies at once could find each other's copy and lose both.
    with jobs.lock:
        jobs.check_not_deleting_folders()
        for source_id in data.source_ids:
            jobs.check_no_overlapping_indexing(find_source(connection, source_id))
        files: list[File] = []
        for file_id in dict.fromkeys(data.file_ids):
            file = get_file(connection, file_id)
            if file is None or file.source_id not in data.source_ids:
                raise HTTPException(409, "The list is outdated, so nothing was deleted. Reload the page and try again.")
            files.append(file)
        with jobs.track_deletion(len(files)) as progress:
            result = delete_duplicates(
                connection, files, data.source_ids, set(data.approved_ids),
                lambda done, file: progress.report(done, Path(file.path).name),
            )
    return DeletedDuplicates(
        deleted_ids=[file.id for file in result.deleted if file.id is not None],
        kept=[KeptFile(path=file.path, reason=reason) for file, reason in result.kept],
    )

@api.get("/duplicate-folders")
def list_duplicate_folders(
    source_ids: SourceIds, connection: ConnectionDependency, jobs: JobsDependency, development: bool = False,
) -> DuplicateFolders:
    """Lists identical folders within one source or, with two sources, the ones that exist in both. Biggest savings first."""
    sources = {source_id: find_source(connection, source_id) for source_id in source_ids}
    for source in sources.values():
        jobs.check_not_indexing(source)
    try:
        found = find_duplicate_folders(connection, list(sources.values()))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    groups = [group for group in found if development or not group.is_development]
    return DuplicateFolders(
        total_bytes=sum(get_source_totals(connection, source)[1] for source in sources.values()),
        freeable_bytes=get_freeable_bytes(groups),
        development_count=sum(group.is_development for group in found),
        groups=[
            DuplicateFolderGroup(
                size_bytes=group.size_bytes, file_count=group.file_count, names_differ=group.names_differ,
                files=[to_file_data(folder, sources[folder.source_id]) for folder in group.folders],
            )
            for group in groups
        ],
    )

@api.post("/duplicate-folders/delete")
def delete_selected_folders(
    data: DuplicateFolderSelection, connection: ConnectionDependency, jobs: JobsDependency
) -> DeletedFolders:
    """Deletes folders with everything in them. The last copy in the given sources is always kept."""
    # The lock keeps indexing and other deletions from starting until this is done.
    with jobs.lock:
        sources = {source_id: find_source(connection, source_id) for source_id in data.source_ids}
        jobs.check_not_deleting_folders()
        for source in sources.values():
            jobs.check_no_overlapping_indexing(source)
            jobs.check_not_converting(source)
        with jobs.track_deletion(0) as progress:
            def report(done: int, total: int, name: str) -> None:
                progress.total = total
                progress.report(done, name)

            chosen = {(folder.source_id, folder.path) for folder in data.folders}
            try:
                result = delete_duplicate_folders(connection, list(sources.values()), chosen, report)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
    return DeletedFolders(
        deleted_paths=[folder.path for folder in result.deleted],
        freed_bytes=sum(folder.size_bytes for folder in result.deleted),
        kept=[KeptFile(path=folder.path, reason=reason) for folder, reason in result.kept],
    )

@api.post("/files/{file_id}/show", status_code=204)
def show_file(file_id: int, connection: ConnectionDependency) -> None:
    file = get_file(connection, file_id)
    if file is None:
        raise HTTPException(404, "This file is not in the index anymore.")
    show_file_of_source(file, find_source(connection, file.source_id))

# Browsing

@api.get("/sources/{source_id}/files")
def list_folder_items(source_id: int, connection: ConnectionDependency, jobs: JobsDependency, folder: str = "") -> FolderItems:
    """Lists what is in a folder right now. The folder is relative to the source."""
    source = find_source(connection, source_id)
    try:
        content = list_items(source, folder, jobs.get_browsing_drive(source))
    except RemoteError:
        jobs.close_browsing_drives()
        raise
    return FolderItems(
        items=[ItemData(name=i.name, kind=i.kind, size_bytes=i.size_bytes, modified=i.modified) for i in content.items],
        unreadable_count=content.unreadable_count,
    )

@api.post("/sources/{source_id}/files/show", status_code=204)
def show_folder_item(source_id: int, data: ItemLocation, connection: ConnectionDependency) -> None:
    show_item(find_source(connection, source_id), data.folder, data.name)

@api.get("/sources/{source_id}/files/download")
def download_folder_item(
    source_id: int, connection: ConnectionDependency, name: Annotated[str, Query(min_length=1)], folder: str = "",
) -> StreamingResponse:
    """Passes on a file from a server to the browser, without saving it here."""
    size, parts = open_download(find_source(connection, source_id), folder, name)
    headers = {"Content-Length": str(size), "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}"}
    return StreamingResponse(parts, media_type="application/octet-stream", headers=headers)

@api.get("/sources/{source_id}/files/preview")
def preview_file(
    source_id: int, connection: ConnectionDependency, jobs: JobsDependency, name: Annotated[str, Query(min_length=1)],
    folder: str = "",
) -> PreviewData:
    """Tells how a file can be shown, and returns its text if it is one."""
    source = find_source(connection, source_id)
    try:
        preview = read_preview(source, folder, name, jobs.get_browsing_drive(source))
    except RemoteError:
        jobs.close_browsing_drives()
        raise
    return PreviewData(
        kind=preview.kind, size_bytes=preview.size_bytes, modified=preview.modified, text=preview.text,
        is_truncated=preview.is_truncated,
    )

@api.get("/sources/{source_id}/files/content")
def read_file_content(
    source_id: int, request: Request, connection: ConnectionDependency, name: Annotated[str, Query(min_length=1)],
    folder: str = "",
) -> Response:
    """Sends an image, PDF, video or audio file, so that the browser can show it. Supports ranges, which seeking needs."""
    source = find_source(connection, source_id)
    media = get_media_type(name)
    if media is None:
        raise HTTPException(415, "Browsers cannot show this type of file.")
    kind, media_type = media
    headers = {
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(name, safe='')}",
        # Keeps other websites from showing the files.
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if kind == "pdf":
        headers["Content-Security-Policy"] = PDF_POLICY
    elif media_type == "image/svg+xml":
        headers["Content-Security-Policy"] = SVG_POLICY
    if source.remote is None:
        return FileResponse(find_local_file(source, folder, name), media_type=media_type, headers=headers)

    # Every request connects to the server again, so PDF viewers should not ask for many small parts.
    requested = request.headers.get("Range") if kind in ("video", "audio") else None
    chosen: tuple[int, int] | None = None

    def choose_range(size: int) -> tuple[int, int] | None:
        nonlocal chosen
        chosen = parse_range(requested, size)
        return chosen

    size, parts = open_download(source, folder, name, choose_range)
    headers["Accept-Ranges"] = "bytes" if kind in ("video", "audio") else "none"
    if chosen is None:
        headers["Content-Length"] = str(size)
        return StreamingResponse(parts, media_type=media_type, headers=headers)
    start, end = chosen
    headers |= {"Content-Length": str(end - start), "Content-Range": f"bytes {start}-{end - 1}/{size}"}
    return StreamingResponse(parts, 206, media_type=media_type, headers=headers)

def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """
    Returns the first byte that a Range header asks for and the one to stop before.

    Returns None if the whole file should be sent, which is always allowed, so unusual ranges are not supported.
    """
    match = re.fullmatch(r"bytes=([0-9]{1,18})-([0-9]{1,18})?", header or "")
    if match is None:
        return None
    start = int(match[1])
    end = size if match[2] is None else min(int(match[2]) + 1, size)
    return (start, end) if start < end else None

@api.post("/sources/{source_id}/files/delete")
def delete_folder_items(
    source_id: int, data: ItemSelection, connection: ConnectionDependency, jobs: JobsDependency
) -> DeletedItems:
    """Deletes files and folders from disk, and from the index of all sources."""
    # The lock keeps indexing and other deletions from starting until this is done.
    with jobs.lock:
        source = find_source(connection, source_id)
        jobs.check_not_deleting_folders()
        jobs.check_no_overlapping_indexing(source)
        jobs.check_not_converting(source)
        items = {item.name: item.is_folder for item in data.items}
        # Not the connection for browsing, which could be closed in the middle of it.
        with RemoteDrives() as drives, jobs.track_deletion(len(items)) as progress:
            drive = None if source.remote is None else drives.get(source.remote)
            result = delete_items(connection, source, data.folder, items, drive, progress.report)
    return DeletedItems(deleted=result.deleted, failed=[FailedItem(name=name, reason=reason) for name, reason in result.failed])

# Development folders

@api.post("/sources/{source_id}/dev-folders/search", status_code=202)
def search_dev_folders(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    jobs.search_dev_folders(find_source(connection, source_id))

@api.get("/sources/{source_id}/dev-folders")
def list_dev_folders(source_id: int, jobs: JobsDependency) -> DevFolders:
    job = jobs.dev_folders.get(source_id)
    if job is None:
        return DevFolders(status="idle")
    # Read before the folders, which are always complete once the status says so.
    status = job.status
    return DevFolders(
        status=status,
        folders=[
            DevFolderData(
                path=folder.path, name=folder.name, parent=split_path(folder.path, job.source)[0],
                file_count=folder.file_count, size_bytes=folder.size_bytes,
            )
            for folder in job.folders
        ] if status == "ready" else [],
        error=job.error,
        delete_done=job.delete_done,
        delete_total=job.delete_total,
        current_path=job.current_path,
    )

@api.post("/sources/{source_id}/dev-folders/delete", status_code=202)
def delete_dev_folders(source_id: int, data: DevFolderSelection, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    jobs.delete_dev_folders(find_source(connection, source_id), set(data.paths))

# Empty folders

@api.post("/sources/{source_id}/empty-folders/search", status_code=202)
def search_empty_folders(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    jobs.search_empty_folders(find_source(connection, source_id))

@api.get("/sources/{source_id}/empty-folders")
def list_empty_folders(source_id: int, jobs: JobsDependency) -> EmptyFolders:
    job = jobs.empty_folders.get(source_id)
    if job is None:
        return EmptyFolders(status="idle")
    # Read before the folders, which are always complete once the status says so.
    status = job.status
    folders: list[EmptyFolderData] = []
    for folder in job.folders if status == "ready" else []:
        parent, name = split_path(folder.path, job.source)
        folders.append(EmptyFolderData(path=folder.path, name=name, parent=parent, subfolder_count=folder.subfolder_count))
    return EmptyFolders(status=status, folders=folders, error=job.error)

@api.post("/sources/{source_id}/empty-folders/delete")
def delete_selected_empty_folders(
    source_id: int, data: EmptyFolderSelection, connection: ConnectionDependency, jobs: JobsDependency
) -> DeletedEmptyFolders:
    """Deletes folders that were found before. Each one is checked again, and kept if it is not empty anymore."""
    # The lock keeps indexing and other deletions from starting until this is done.
    with jobs.lock:
        source = find_source(connection, source_id)
        jobs.check_not_deleting_folders()
        jobs.check_no_overlapping_indexing(source)
        jobs.check_not_converting(source)
        job = jobs.empty_folders.get(source_id)
        if job is None or job.status != "ready":
            raise ConflictError("The empty folders have to be searched first.")
        paths = set(data.paths)
        folders = [folder for folder in job.folders if folder.path in paths]
        if len(folders) != len(paths):
            raise ConflictError("The list of folders is outdated, search again.")
        with jobs.track_deletion(len(folders)) as progress:
            result = delete_empty_folders(source, folders, progress.report)
        gone = {folder.path for folder in result.deleted}
        job.folders = [folder for folder in job.folders if folder.path not in gone]
    return DeletedEmptyFolders(
        deleted_paths=[folder.path for folder in result.deleted],
        kept=[KeptFile(path=folder.path, reason=reason) for folder, reason in result.failed],
    )

# DVDs

@api.post("/sources/{source_id}/dvds/search", status_code=202)
def search_dvds(source_id: int, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    if not is_handbrake_installed():
        raise HTTPException(409, "HandBrake was not found. Install HandBrakeCLI to convert DVDs.")
    if jobs.converter is not None:
        raise ConflictError("DVDs are still being converted.")
    jobs.search_dvds(find_source(connection, source_id))

@api.get("/sources/{source_id}/dvds")
def list_dvds(source_id: int, jobs: JobsDependency) -> Dvds:
    job = jobs.dvds.get(source_id)
    if job is None:
        return Dvds(status="idle")
    status = job.status
    return Dvds(
        status=status,
        dvds=[to_dvd_data(dvd, job.source) for dvd in job.dvds] if status == "ready" else [],
        error=job.error,
        read_done=job.read_done,
        read_total=job.read_total,
        current_path=job.current_path,
    )

def to_dvd_data(dvd: Dvd, source: Source) -> DvdData:
    folder, name = split_path(dvd.path, source)
    return DvdData(
        path=dvd.path, folder=folder, name=name, size_bytes=dvd.size_bytes, title_count=len(dvd.titles),
        main_seconds=max((title.seconds for title in dvd.titles), default=0),
        all_seconds=sum(title.seconds for title in dvd.titles),
        unreadable_titles=dvd.unreadable_titles, error=dvd.error,
    )

@api.post("/sources/{source_id}/dvds/convert", status_code=202)
def convert_dvds(source_id: int, data: DvdSelection, connection: ConnectionDependency, jobs: JobsDependency) -> None:
    jobs.start_converting(find_source(connection, source_id), {dvd.path: dvd.all_titles for dvd in data.dvds})

@api.post("/conversion/stop", status_code=202)
def stop_converting(jobs: JobsDependency) -> None:
    converter = jobs.converter
    if converter is not None:
        converter.stop()

# Settings

@api.get("/settings")
def read_settings(connection: ConnectionDependency) -> SettingsData:
    settings = get_ntfy_settings(connection)
    return SettingsData(ntfy_topic=settings.topic, ntfy_server_url=settings.server_url)

@api.put("/settings")
def change_settings(data: SettingsData, connection: ConnectionDependency) -> SettingsData:
    topic = data.ntfy_topic.strip()
    server_url = data.ntfy_server_url.strip().rstrip("/") or DEFAULT_NTFY_SERVER
    if topic and not is_valid_topic(topic):
        raise HTTPException(422, "A topic can only have letters, digits, - and _, and at most 64 of them.")
    if not is_valid_server_url(server_url):
        raise HTTPException(422, "Please enter a server URL like https://ntfy.example.com, without the topic.")
    save_ntfy_settings(connection, NtfySettings(topic=topic, server_url=server_url))
    return SettingsData(ntfy_topic=topic, ntfy_server_url=server_url)

# Choosing a folder

def expand_path(text: str) -> Path:
    try:
        return Path(text).expanduser().resolve()
    except (RuntimeError, ValueError) as error:  # An unknown user after ~, or characters that no path can have.
        raise HTTPException(422, f"{text} is not a valid path.") from error

@api.get("/folders")
def list_folders(path: str = "") -> FolderListing:
    """Lists the folders in a folder, or in the home folder if there is no such folder."""
    folder = expand_path(path) if path.strip() else Path.home()
    if not folder.is_dir():
        folder = Path.home()
    entries: list[FolderEntry] = []
    with os.scandir(folder) as scanned:
        for entry in scanned:
            try:
                if entry.is_dir():
                    entries.append(FolderEntry(name=entry.name, path=entry.path))
            except OSError:
                continue
    entries.sort(key=lambda entry: entry.name.casefold())
    parent = None if folder.parent == folder else str(folder.parent)
    return FolderListing(path=str(folder), parent=parent, home=str(Path.home()), folders=entries)

@api.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
def unknown_api_path(path: str) -> None:
    raise HTTPException(404, "Not found.")

# The server

def _is_ip_address(host: str) -> bool:
    try:
        ip_address(host)
    except ValueError:
        return False
    return True

def create_app(database_path: str, host: str = DEFAULT_HOST, domain: str | None = None) -> FastAPI:
    """
    The host is the one that the server is bound to, the domain the one of a proxy in front of it. The pages can be
    opened with both names.
    """
    with closing(connect(database_path)) as connection:
        create_tables(connection)
    jobs = Jobs(database_path)
    own_name = gethostname().lower()
    allowed_names = {"localhost", host.lower(), own_name, f"{own_name}.local"}
    if domain is not None:
        allowed_names.add(domain)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        jobs.shut_down()

    # The generated documentation is turned off, because its pages load scripts from the internet.
    app = FastAPI(title="filemanager", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.jobs = jobs
    app.state.database_path = database_path
    app.state.login_guard = LoginGuard()
    app.state.domain = domain
    app.state.requires_password = domain is not None

    def find_problem(request: Request) -> str | None:
        with closing(connect(database_path)) as connection:
            return find_login_problem(request, connection)

    @app.middleware("http")
    async def protect(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """
        Only lets logged in users use the API, and keeps other websites in the same browser from using it, because it can
        delete files. The pages themselves are public, they contain no data.

        A website can point its own domain to this computer, but then the host is wrong: it is neither an IP address
        nor a name of this computer. It can also send requests here directly, but not with a custom header. Neither
        can it show the pages in a frame to steal clicks.
        """
        requested_host = request.url.hostname or ""
        if requested_host not in allowed_names and not _is_ip_address(requested_host):
            return JSONResponse({"detail": "Open this page with the IP address or name of the computer it runs on."}, 403)
        if request.method not in ("GET", "HEAD") and REQUIRED_HEADER not in request.headers:
            return JSONResponse({"detail": f"The {REQUIRED_HEADER} header is missing."}, 403)
        path: str = request.scope["path"]
        is_api = path == "/api" or path.startswith("/api/")
        if is_api and path != SESSION_PATH:
            problem = await run_in_threadpool(find_problem, request)
            if problem is not None:
                return JSONResponse({"detail": problem}, 401)
        response = await call_next(request)
        if is_api:
            response.headers["Cache-Control"] = "no-store"
        # Some files have a policy of their own.
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def answer_error(status: int) -> Callable[[Request, Exception], JSONResponse]:
        return lambda _, error: JSONResponse({"detail": str(error)}, status)

    def ask_for_trust(_: Request, error: Exception) -> JSONResponse:
        assert isinstance(error, UnknownHostKeyError)
        return JSONResponse({"detail": str(error), "fingerprint": error.fingerprint}, 409)

    app.add_exception_handler(ConflictError, answer_error(409))
    app.add_exception_handler(UnknownHostKeyError, ask_for_trust)
    app.add_exception_handler(OSError, answer_error(500))
    app.add_exception_handler(DatabaseError, answer_error(500))

    app.include_router(api)
    app.mount("/assets", StaticFiles(directory=PAGES_FOLDER / "assets", check_dir=False))

    @app.get("/{path:path}")
    def show_page(path: str) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Every other address is a page, which the script in index.html takes care of."""
        index = PAGES_FOLDER / "index.html"
        if not index.is_file():
            return PlainTextResponse("The pages are not built yet. Run: npm --prefix web install && npm --prefix web run build", 503)
        # Without this, browsers could keep using an old version that refers to scripts that no longer exist.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app

def add_server_arguments(parser: ArgumentParser) -> None:
    """Arguments win over environment variables. Empty variables count as not set, as an empty host means all networks."""
    parser.add_argument(
        "--host", default=os.environ.get(HOST_VARIABLE) or DEFAULT_HOST,
        help=f"address the web app is bound to, 0.0.0.0 for all networks (default: ${HOST_VARIABLE} or {DEFAULT_HOST}, only this computer)",
    )
    parser.add_argument(
        "--port", type=int, default=os.environ.get(PORT_VARIABLE) or DEFAULT_PORT,
        help=f"port of the web app (default: ${PORT_VARIABLE} or {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--domain", type=_parse_domain, default=os.environ.get(DOMAIN_VARIABLE) or None,
        help=f"domain of a proxy with HTTPS that passes requests on to the web app (default: ${DOMAIN_VARIABLE})",
    )
    parser.add_argument("--no-browser", action="store_true", help="only start the server of the web app")
    passwords = parser.add_mutually_exclusive_group()
    passwords.add_argument("--set-password", action="store_true", help="set the password of the web app, log out all browsers and quit")
    passwords.add_argument("--remove-password", action="store_true", help="remove the password of the web app and quit")

def _parse_domain(text: str) -> str:
    domain = text.strip().lower()
    if not domain or any(character in domain for character in "/: "):
        raise ArgumentTypeError(f"{text!r} is not a domain. Enter it without https:// and port, like files.example.com")
    return domain

def change_password(arguments: Namespace) -> bool:
    """Sets or removes the password if the arguments ask for it, and returns whether they did."""
    if not arguments.set_password and not arguments.remove_password:
        return False
    try:
        password_hash = hash_password(ask_for_password()) if arguments.set_password else None
    except ValueError as error:
        sys.exit(str(error))
    except (EOFError, KeyboardInterrupt):
        sys.exit("The password was not changed.")
    with closing(connect(get_default_database_path())) as connection:
        create_tables(connection)
        save_password_hash(connection, password_hash)
    print("The password was removed." if password_hash is None else "The password was set. All browsers have to log in again.")
    return True

def _get_url(address: str, port: int) -> str:
    """Where this computer can open the web app if it is bound to the address."""
    if address == DEFAULT_HOST or ip_address(address).is_unspecified:
        return f"http://localhost:{port}"
    return f"http://[{address}]:{port}" if ":" in address else f"http://{address}:{port}"

def run_server(host: str, port: int, open_browser: bool, domain: str | None = None) -> None:
    """Runs the web app until it is quit with Ctrl+C."""
    database_path = get_default_database_path()
    app = create_app(database_path, host, domain)
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    socket = config.bind_socket()
    # The host can be a name, so what counts is the address that it turned out to be.
    address, bound_port = socket.getsockname()[:2]
    is_in_network = not ip_address(address).is_loopback
    app.state.requires_password = is_in_network or domain is not None
    with closing(connect(database_path)) as connection:
        has_password = get_password_hash(connection) is not None
    if app.state.requires_password and not has_password:
        socket.close()
        sys.exit(PASSWORD_MISSING_MESSAGE)
    # The browser can connect from now on and just waits until the server has started.
    socket.listen()
    url = _get_url(address, bound_port)
    print(f"filemanager is running on {url} (press Ctrl+C to quit)")
    if domain is not None:
        print(f"The proxy has to make it available on https://{domain}")
    if is_in_network:
        print("Warning: Other computers can reach it without encryption, so others in the network could read the password.")
        print("On the internet, only use it behind a proxy with HTTPS. The README describes how.")
    if open_browser:
        webbrowser.open(url)
    with suppress(KeyboardInterrupt):  # Raised again by uvicorn after it has shut down properly.
        uvicorn.Server(config).run(sockets=[socket])

def main() -> None:
    parser = ArgumentParser(prog="filemanager-web", description="Opens filemanager in the browser.")
    add_server_arguments(parser)
    arguments = parser.parse_args()
    if not change_password(arguments):
        run_server(arguments.host, arguments.port, not arguments.no_browser, arguments.domain)

if __name__ == "__main__":
    main()
