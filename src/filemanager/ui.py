from argparse import ArgumentParser
from collections import Counter
from collections.abc import Callable
from contextlib import closing
import time
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection, Error as DatabaseError, connect
from threading import Event
from typing import cast

from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.markup import escape
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import Button, Checkbox, DataTable, Footer, Header, Input, Label, OptionList, ProgressBar, RadioButton, RadioSet, SelectionList, Static, Tree
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection
from textual.widgets.tree import TreeNode
from textual.worker import Worker, get_current_worker  # pyright: ignore[reportUnknownVariableType]
from textual_fspicker import SelectDirectory

from filemanager.browser import delete_items, download_file, get_downloads_folder, list_items, show_item
from filemanager.crawler import index_files
from filemanager.database import add_source, create_tables, delete_source, get_default_database_path, get_files, get_ntfy_settings, get_source_totals, get_sources, has_text, reset_source, save_ntfy_settings, search_files, set_source_ocr
from filemanager.devfolders import GIT_FOLDER, delete_dev_folder, find_dev_folders
from filemanager.dvd import DvdConverter, find_dvd_folders, is_handbrake_installed, read_dvd
from filemanager.emptyfolders import delete_empty_folders, find_empty_folders
from filemanager.entities import DEFAULT_NTFY_SERVER, DeletionResult, DevFolder, Dvd, EmptyFolder, EmptyFolderDeletionResult, File, FileTypeStats, FolderContent, FolderGroup, FolderItem, IndexSummary, ItemDeletionResult, NtfySettings, RemoteLogin, RemoteProtocol, SearchResult, Source, StoppedError
from filemanager.filetypes import OTHER
from filemanager.folders import delete_duplicate_folders, find_duplicate_folders, get_freeable_bytes
from filemanager.formatting import format_duration, format_size, plural
from filemanager.notifications import is_valid_server_url, is_valid_topic, send_index_notification
from filemanager.ocr import OCR_MISSING_MESSAGE, is_ocr_installed
from filemanager.remote import DEFAULT_PORTS, RemoteDrives, UnknownHostKeyError, check_remote_folder, clean_host, forget_unused_password
from filemanager.remotedrive import RemoteDrive
from filemanager.remotelog import RemoteLogEntry, remote_log
from filemanager.tasks import delete_duplicates, find_cross_source_duplicates, find_file_duplicates, get_file_type_stats, show_file, sources_overlap, summarize_indexing
from filemanager.web import add_server_arguments, change_password, run_server


THEME = "tokyo-night"

MAX_SEARCH_RESULTS = 100

# Only emojis that all terminals show two cells wide, so that the names stay aligned.
FILE_TYPE_ICONS = {
    "Pictures": "📷",
    "Videos": "🎬",
    "Audio": "🎵",
    "PDFs": "📕",
    "Text documents": "📝",
    "Spreadsheets": "📊",
    "Presentations": "📈",
    "E-books": "📚",
    "Archives": "📦",
    "Source code": "💻",
    "Data and settings": "🔧",
    "Programs": "🚀",
    OTHER: "📄",
}


class StatCard(Vertical):
    """A small card showing one big number with a caption below it."""

    DEFAULT_CSS = """
    StatCard {
        width: 1fr;
        height: 5;
        margin: 0 1;
        padding: 0 2;
        border: round $primary 60%;
        background: $boost;
        content-align: center middle;
    }

    StatCard .value {
        width: 1fr;
        text-align: center;
        text-style: bold;
        color: $accent;
        margin-top: 1;
    }

    StatCard .caption {
        width: 1fr;
        text-align: center;
        color: $text-muted;
    }
    """

    def __init__(self, caption: str, id: str) -> None:
        super().__init__(id=id)
        self._caption = caption

    def compose(self) -> ComposeResult:
        yield Label("–", classes="value")
        yield Label(self._caption, classes="caption")

    def set_value(self, value: str) -> None:
        self.query_one(".value", Label).update(value)


class AddSourceScreen(ModalScreen[Source | None]):
    """Dialog asking for the name and path of a new source. Returns the (unsaved) source, or None when cancelled."""

    DEFAULT_CSS = """
    AddSourceScreen {
        align: center middle;
        background: $background 60%;
    }

    #dialog {
        width: 72;
        height: auto;
        max-height: 100%;
        overflow-y: auto;
        padding: 1 3;
        border: round $accent;
        border-title-color: $accent;
        border-title-style: bold;
        background: $surface;
    }

    #dialog-hint {
        color: $text-muted;
        margin-bottom: 1;
    }

    #remote-fields, #remote-fields Horizontal, #remote-fields Vertical {
        height: auto;
    }

    #host-field {
        width: 1fr;
    }

    #port-field {
        width: 14;
        margin-left: 1;
    }

    #username-field, #password-field {
        width: 1fr;
    }

    #password-field {
        margin-left: 1;
    }

    .field-label {
        text-style: bold;
        margin-top: 1;
    }

    #ocr {
        margin-top: 1;
    }

    #error {
        width: 100%;
        color: $error;
        height: auto;
        margin-top: 1;
    }

    #path-row {
        height: auto;
    }

    #path-row Input {
        width: 1fr;
    }

    #path-row Button {
        margin-left: 1;
        min-width: 14;
    }

    #buttons {
        height: auto;
        align-horizontal: right;
        margin-top: 1;
    }

    #buttons Button {
        margin-left: 2;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self) -> None:
        super().__init__()
        self._connecting = False

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = "✚ Add source"
            yield Label("A source is a folder whose files get indexed.", id="dialog-hint")
            yield Label("Name", classes="field-label")
            yield Input(placeholder="e.g. Local Downloads Folder", id="name")
            yield Checkbox("On a remote drive (SSH or Nextcloud)", value=False, id="is-remote")
            with Vertical(id="remote-fields") as remote_fields:
                remote_fields.display = False
                with RadioSet(id="protocol"):
                    yield RadioButton("SSH, like a Storage Box", value=True)
                    yield RadioButton("Nextcloud, like a Storage Share", id="is-webdav")
                with Horizontal():
                    with Vertical(id="host-field"):
                        yield Label("Server", classes="field-label")
                        yield Input(placeholder="u12345.your-storagebox.de", id="host")
                    with Vertical(id="port-field"):
                        yield Label("Port", classes="field-label")
                        yield Input(str(DEFAULT_PORTS["ssh"]), type="integer", id="port")
                with Horizontal():
                    with Vertical(id="username-field"):
                        yield Label("User name", classes="field-label")
                        yield Input(placeholder="u12345", id="username")
                    with Vertical(id="password-field"):
                        yield Label("Password", classes="field-label")
                        yield Input(placeholder="empty to use your SSH key", password=True, id="password")
            yield Label("Path", classes="field-label")
            with Horizontal(id="path-row"):
                yield Input(placeholder="e.g. ~/Downloads", id="path")
                yield Button("Browse…", id="browse")
            yield Checkbox("Read text in PDFs and images (downloads them)", value=False, id="read-text")
            if is_ocr_installed():
                yield Checkbox("Read text in images (OCR), makes indexing slower", value=True, id="ocr")
            else:
                yield Checkbox("Read text in images (OCR), not installed", value=False, disabled=True, id="ocr")
            yield Label("", id="error")
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Add source", variant="primary", id="add")

    def on_mount(self) -> None:
        self.query_one("#read-text", Checkbox).display = False

    @on(Checkbox.Changed, "#is-remote")
    def _is_remote_changed(self, event: Checkbox.Changed) -> None:
        self.query_one("#remote-fields", Vertical).display = event.value
        self.query_one("#read-text", Checkbox).display = event.value
        self.query_one("#ocr", Checkbox).display = not event.value
        self.query_one("#browse", Button).display = not event.value
        self.query_one("#path", Input).placeholder = "empty for the home folder" if event.value else "e.g. ~/Downloads"
        self.query_one("#error", Label).update("")

    @property
    def _protocol(self) -> RemoteProtocol:
        return "webdav" if self.query_one("#is-webdav", RadioButton).value else "ssh"

    @on(RadioSet.Changed, "#protocol")
    def _protocol_changed(self) -> None:
        is_webdav = self._protocol == "webdav"
        self.query_one("#port", Input).value = str(DEFAULT_PORTS[self._protocol])
        self.query_one("#host", Input).placeholder = "nx12345.your-storageshare.de" if is_webdav else "u12345.your-storagebox.de"
        self.query_one("#username", Input).placeholder = "your Nextcloud user" if is_webdav else "u12345"
        self.query_one("#password", Input).placeholder = "an app password" if is_webdav else "empty to use your SSH key"
        self.query_one("#error", Label).update("")

    @on(Button.Pressed, "#add")
    @on(Input.Submitted)
    def submit(self) -> None:
        if self._connecting:
            return
        name = self.query_one("#name", Input).value.strip()
        raw_path = self.query_one("#path", Input).value.strip()
        error = self.query_one("#error", Label)

        if not name:
            error.update("✖ Please enter a name.")
            return
        if self.query_one("#is-remote", Checkbox).value:
            self._submit_remote(name, raw_path)
            return
        if not raw_path:
            error.update("✖ Please enter a path.")
            return

        path = Path(raw_path).expanduser().resolve()
        if not path.is_dir():
            error.update(f"✖ {path} is not a directory.")
            return

        ocr_enabled = self.query_one("#ocr", Checkbox).value
        self.dismiss(Source(id=None, name=name, path=str(path), ocr_enabled=ocr_enabled))

    # Remote drives

    def _submit_remote(self, name: str, path: str, trusted_fingerprint: str | None = None) -> None:
        protocol = self._protocol
        username = self.query_one("#username", Input).value.strip()
        port = self.query_one("#port", Input).value.strip()
        password = self.query_one("#password", Input).value
        error = self.query_one("#error", Label)
        try:
            host = clean_host(protocol, self.query_one("#host", Input).value)
        except OSError as problem:
            error.update(f"✖ {problem}")
            return
        if not host or not username:
            error.update("✖ Please enter the server and the user name.")
            return
        if not port.isdecimal() or not 1 <= int(port) <= 65535:
            error.update("✖ Please enter a port between 1 and 65535.")
            return
        if protocol == "webdav" and not password:
            error.update("✖ Please enter an app password. You can create one in the security settings of Nextcloud.")
            return

        source = Source(
            id=None, name=name, path=path, ocr_enabled=self.query_one("#read-text", Checkbox).value,
            remote=RemoteLogin(host, int(port), username, uses_password=bool(password), protocol=protocol),
        )
        self._set_connecting(True)
        error.update(f"Connecting to {host}…")
        self._connect(source, password or None, trusted_fingerprint)

    def _set_connecting(self, connecting: bool) -> None:
        self._connecting = connecting
        self.query_one("#dialog", Vertical).disabled = connecting

    @work(thread=True)
    def _connect(self, source: Source, password: str | None, trusted_fingerprint: str | None) -> None:
        """Runs in a background thread, since servers can take a while to answer."""
        assert source.remote is not None
        try:
            source.path = check_remote_folder(source.remote, source.path, password, trusted_fingerprint)
        except OSError as error:
            self.app.call_from_thread(self._connecting_failed, source, error)  # pyright: ignore[reportUnknownMemberType]
        else:
            self.app.call_from_thread(self.dismiss, source)  # pyright: ignore[reportUnknownMemberType]

    def _connecting_failed(self, source: Source, error: OSError) -> None:
        self._set_connecting(False)
        label = self.query_one("#error", Label)
        if not isinstance(error, UnknownHostKeyError) or source.remote is None:
            label.update(Text(f"✖ {error}"))
            return
        label.update("")

        def on_answer(trusted: bool | None) -> None:
            if trusted:
                self._submit_remote(source.name, source.path, error.fingerprint)

        dialog = ConfirmDeleteScreen(
            title="Unknown server",
            message="You connect to this server for the first time:",
            subject=f"{source.remote.host}\n{error.fingerprint}",
            warning="Compare the fingerprint with the one that your provider shows. If they differ, someone could be intercepting the connection.",
            button="Trust this server",
            icon="🔑",
        )
        self.app.push_screen(dialog, on_answer)  # pyright: ignore[reportUnknownMemberType]

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        # The connection attempt ends by itself after a while. It could save the password after the dialog is closed.
        if not self._connecting:
            self.dismiss(None)

    @on(Button.Pressed, "#browse")
    def browse(self) -> None:
        # Start in the folder that is already typed in, if there is one, otherwise in the home folder.
        typed = Path(self.query_one("#path", Input).value.strip()).expanduser()
        start = typed if typed.is_dir() and str(typed) != "." else Path.home()
        self.app.push_screen(  # pyright: ignore[reportUnknownMemberType]
            SelectDirectory(start, title="Choose the folder to index", select_button="Choose"),
            self._on_folder_chosen,
        )

    def _on_folder_chosen(self, folder: Path | None) -> None:
        if folder is None:
            return

        self.query_one("#path", Input).value = str(folder)
        self.query_one("#error", Label).update("")

        # Suggest the folder's name as the source name unless one was entered already.
        name = self.query_one("#name", Input)
        if not name.value.strip():
            name.value = folder.name

        self.query_one("#add", Button).focus()


class SettingsScreen(ModalScreen[NtfySettings | None]):
    """Dialog for changing the settings. Returns the new (unsaved) settings, or None when cancelled."""

    DEFAULT_CSS = """
    SettingsScreen {
        align: center middle;
        background: $background 60%;
    }

    #dialog {
        width: 72;
        height: auto;
        padding: 1 3;
        border: round $accent;
        border-title-color: $accent;
        border-title-style: bold;
        background: $surface;
    }

    .hint {
        color: $text-muted;
        width: 1fr;
    }

    .field-label {
        text-style: bold;
        margin-top: 1;
    }

    #error {
        color: $error;
        width: 1fr;
        height: auto;
        margin-top: 1;
    }

    #buttons {
        height: auto;
        align-horizontal: right;
        margin-top: 1;
    }

    #buttons Button {
        margin-left: 2;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, settings: NtfySettings) -> None:
        super().__init__()
        self._settings = settings

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = "⚙ Settings"
            yield Label("Get a notification on your phone when indexing finishes. Subscribe to the same topic in the ntfy app.", classes="hint")
            yield Label("ntfy topic", classes="field-label")
            yield Input(self._settings.topic, placeholder="Leave empty to turn notifications off", id="topic")
            yield Label("On public servers, anyone who knows the topic can read it, so choose a name that is hard to guess.", classes="hint")
            yield Label("ntfy server URL", classes="field-label")
            yield Input(self._settings.server_url, placeholder=DEFAULT_NTFY_SERVER, id="server-url")
            yield Label(f"Leave empty to use {DEFAULT_NTFY_SERVER}.", classes="hint")
            yield Label("", id="error", markup=False)
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Save", variant="primary", id="save")

    @on(Button.Pressed, "#save")
    @on(Input.Submitted)
    def submit(self) -> None:
        topic = self.query_one("#topic", Input).value.strip()
        server_url = self.query_one("#server-url", Input).value.strip().rstrip("/") or DEFAULT_NTFY_SERVER
        error = self.query_one("#error", Label)

        if topic and not is_valid_topic(topic):
            error.update("✖ A topic can only have letters, digits, - and _, and at most 64 of them.")
            return
        if not is_valid_server_url(server_url):
            error.update("✖ Please enter a server URL like https://ntfy.example.com, without the topic.")
            return

        self.dismiss(NtfySettings(topic=topic, server_url=server_url))

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmDeleteScreen(ModalScreen[bool]):
    """Asks whether something should really be deleted. Returns True to delete."""

    DEFAULT_CSS = """
    ConfirmDeleteScreen {
        align: center middle;
        background: $background 60%;
    }

    #dialog {
        width: 72;
        height: auto;
        padding: 1 3;
        border: round $error;
        border-title-color: $error;
        border-title-style: bold;
        background: $surface;
    }

    #subject {
        width: 1fr;
        text-style: bold;
        margin: 1 0;
    }

    #warning {
        width: 1fr;
        color: $text-muted;
    }

    #danger {
        width: 1fr;
        color: $error;
        text-style: bold;
        margin-bottom: 1;
    }

    #consent {
        width: 1fr;
        height: auto;
        margin-top: 1;
    }

    /* Unchecked boxes show a dim X by default, which could look like the user had agreed already. */
    #consent > .toggle--button {
        color: $panel;
        background: $panel;
    }

    #consent.-on > .toggle--button {
        color: $text;
        background: $error;
    }

    #buttons {
        height: auto;
        align-horizontal: right;
        margin-top: 1;
    }

    #buttons Button {
        margin-left: 2;
    }
    """

    BINDINGS = [
        Binding("escape,n", "cancel", "Cancel"),
        Binding("y", "confirm", "Delete"),
    ]

    def __init__(
        self, title: str, message: str, subject: str, warning: str, button: str = "Delete", danger: str = "", consent: str = "",
        icon: str = "🗑",
    ) -> None:
        """With a consent text, a box with this text has to be checked before the dialog can be confirmed."""
        super().__init__()
        self._title = title
        self._message = message
        self._subject = subject
        self._warning = warning
        self._button = button
        self._danger = danger
        self._consent = consent
        self._icon = icon

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = f"{self._icon} {self._title}"
            yield Label(self._message)
            yield Label(self._subject, id="subject", markup=False)
            if self._danger:
                yield Label(self._danger, id="danger", markup=False)
            yield Label(self._warning, id="warning")
            if self._consent:
                yield Checkbox(Text(self._consent), value=False, id="consent")
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button(self._button, variant="error", id="delete", disabled=bool(self._consent))

    def on_mount(self) -> None:
        # Focus Cancel so pressing enter by accident does not delete anything.
        self.query_one("#cancel", Button).focus()

    @on(Checkbox.Changed, "#consent")
    def _consent_changed(self, event: Checkbox.Changed) -> None:
        self.query_one("#delete", Button).disabled = not event.value

    @on(Button.Pressed, "#delete")
    def action_confirm(self) -> None:
        if self._consent and not self.query_one("#consent", Checkbox).value:
            self.notify("Check the box first to agree to this.", severity="warning")
            return
        self.dismiss(True)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(False)


class ChooseSourceScreen(ModalScreen[Source | None]):
    """Asks which source to compare another one with. Returns the chosen source, or None when cancelled."""

    DEFAULT_CSS = """
    ChooseSourceScreen {
        align: center middle;
        background: $background 60%;
    }

    #dialog {
        width: 72;
        height: auto;
        padding: 1 3;
        border: round $accent;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
        background: $surface;
    }

    #choices {
        height: auto;
        max-height: 16;
        margin-top: 1;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, source: Source, choices: list[tuple[Source, str | None]]) -> None:
        """Takes the other sources, each with the reason why it cannot be chosen or None if it can."""
        super().__init__()
        self._source = source
        self._choices = choices

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = "⇄ Compare sources"
            dialog.border_subtitle = "enter compare · esc cancel"
            yield Label(f"Find files of {self._source.name} that also exist in:", markup=False)
            yield OptionList(
                *(Option(self._choice_label(source, reason), disabled=reason is not None) for source, reason in self._choices),
                id="choices",
            )

    def _choice_label(self, source: Source, reason: str | None) -> Text:
        label = Text.assemble((source.name, "bold"), (f"  {source.location}", "dim"))
        if reason is not None:
            label.append(f"  ({reason})", "italic yellow")
        return label

    @on(OptionList.OptionSelected, "#choices")
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self._choices[event.option_index][0])

    def action_cancel(self) -> None:
        self.dismiss(None)


class DuplicatesScreen(Screen[None]):
    """
    Lists groups of duplicated files and allows deleting single copies or several selected ones at once.

    Shows either the duplicates within one source or, if there are several, the files that exist in all of them.
    """

    DEFAULT_CSS = """
    #stats {
        height: auto;
        margin: 1 1 0 1;
    }

    #savings {
        margin: 1 3 0 3;
        text-align: center;
    }

    #deletion {
        height: 1;
        margin: 1 3 0 3;
        align-horizontal: center;
        display: none;
    }

    #deletion Label {
        margin-right: 2;
    }

    DuplicatesScreen.-deleting #deletion {
        display: block;
    }

    DuplicatesScreen.-deleting #savings {
        display: none;
    }

    #duplicates-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #duplicates {
        background: transparent;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        # The tree would use space to fold groups, so this has to come first.
        Binding("space", "toggle_file", "Select", priority=True),
        Binding("1", "keep_source(0)", "Keep 1st source"),
        Binding("2", "keep_source(1)", "Keep 2nd source"),
        Binding("a", "keep_same_everywhere", "Same for all groups"),
        Binding("f", "show_folders", "Identical folders"),
        Binding("c", "clear_selection", "Clear selection"),
        Binding("delete,x", "delete_files", "Delete"),
    ]

    MAX_LISTED_FILES = 5
    """How many files the confirmation lists by name."""

    SAVINGS_BAR_WIDTH = 30

    TITLE_TEXT = "⧉ Duplicates"
    NOUN = "file"
    FULL_SELECTION_TEXT = "all copies selected"

    def __init__(
        self, database_path: str, connection: Connection, sources: list[Source], groups: list[list[File]],
        find_conflict: Callable[[], str | None],
    ) -> None:
        """find_conflict returns why folders cannot be deleted right now, or None if they can."""
        super().__init__()
        self._find_conflict = find_conflict
        self._database_path = database_path
        self._connection = connection
        self._selected: set[int | None] = set()
        """The ids of the selected files."""
        self._deleting = False
        self._sources = {source.id: source for source in sources}
        self._groups = groups
        names = " and ".join(source.name for source in sources)
        self._scope = f"in {names}" if len(sources) == 1 else f"across {names}"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Groups", id="stat-groups")
            yield StatCard("Duplicate files", id="stat-files")
            yield StatCard("Could be freed", id="stat-wasted")
        yield Static(id="savings")
        # Takes the place of the savings while files are being deleted.
        with Horizontal(id="deletion"):
            yield Label(id="deletion-count")
            yield ProgressBar(total=None, id="deletion-progress")

        with Container(id="duplicates-panel") as panel:
            panel.border_title = f"{self.TITLE_TEXT} {self._scope}"
            panel.border_subtitle = self._panel_hint()

            tree = Tree[File | None]("Duplicates", id="duplicates")
            tree.show_root = False
            tree.guide_depth = 3
            yield tree
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"Duplicates {self._scope}"
        self._rebuild()

    def _tree(self) -> Tree[File | None]:
        return cast(Tree[File | None], self.query_one("#duplicates", Tree))

    def _is_duplicate_group(self, group: list[File]) -> bool:
        """Whether a group still has several copies and, when comparing sources, one in each of them."""
        return len(group) > 1 and len({file.source_id for file in group}) == len(self._sources)

    def _rebuild(self) -> None:
        """
        Redraws the tree and the stat cards from self._groups, keeping the cursor at about the same line.

        Files that are not listed anymore are deselected.
        """
        self._groups = sorted(
            (group for group in self._groups if self._is_duplicate_group(group)),
            key=lambda group: group[0].size_bytes * (len(group) - 1),
            reverse=True,
        )

        self._selected &= {file.id for group in self._groups for file in group}

        tree = self._tree()
        cursor_line = tree.cursor_line
        tree.clear()

        for group in self._groups:
            node = tree.root.add(self._group_label(group), expand=True)
            for file in group:
                node.add_leaf(self._file_label(file), data=file)
        self._update_hint()

        if cursor_line >= 0:
            self.call_after_refresh(lambda: setattr(tree, "cursor_line", min(cursor_line, tree.last_line)))

        wasted = self._get_wasted_bytes()
        self.query_one("#stat-groups", StatCard).set_value(str(len(self._groups)))
        self.query_one("#stat-files", StatCard).set_value(str(sum(len(group) for group in self._groups)))
        self.query_one("#stat-wasted", StatCard).set_value(format_size(wasted))
        self.query_one("#savings", Static).update(self._savings_text(wasted))

    def _get_wasted_bytes(self) -> int:
        return sum(group[0].size_bytes * (len(group) - 1) for group in self._groups)

    def _group_label(self, group: list[File]) -> Text:
        size = group[0].size_bytes
        label = Text.assemble(
            ("● ", "bold magenta"),
            (f"{len(group)} copies", "bold"),
            ("  ·  ", "dim"),
            (f"{format_size(size)} each", "cyan"),
            ("  ·  ", "dim"),
            (f"{format_size(size * (len(group) - 1))} wasted", "yellow"),
        )
        if self._is_fully_selected(group):
            label.append(f"  ⚠ {self.FULL_SELECTION_TEXT}", "bold red")
        return label

    def _file_label(self, file: File) -> Text:
        source = self._sources[file.source_id]
        source_path = Path(source.path)
        path = Path(file.path)
        shown = path.relative_to(source_path) if path.is_relative_to(source_path) else path
        folder = "" if str(shown.parent) == "." else f"{shown.parent}/"
        label = Text("☑ ", "bold red") if file.id in self._selected else Text("☐ ", "dim")
        if len(self._sources) > 1:
            name_width = max(cell_len(source.name) for source in self._sources.values())
            label.append(set_cell_size(source.name, name_width), "green").append("  ")
        return label.append(folder, "dim").append(shown.name, "bold")

    def _savings_text(self, wasted: int) -> Text:
        """Compares the size of the sources now with their size if only one copy of each duplicate was kept."""
        total = sum(get_source_totals(self._connection, source)[1] for source in self._sources.values())
        share = wasted / total if total else 0
        filled = round(share * self.SAVINGS_BAR_WIDTH)
        if wasted:
            filled = max(1, filled)
        percent = "<1%" if 0 < share < 0.01 else f"{share:.0%}"
        return Text.assemble(
            ("Now ", "dim"), (format_size(total), "bold"),
            ("  →  without duplicates ", "dim"), (format_size(total - wasted), "bold green"),
            "   ", ("█" * filled, "yellow"), ("░" * (self.SAVINGS_BAR_WIDTH - filled), "dim"),
            (f" {percent} saved", "bold yellow"),
        )

    def action_back(self) -> None:
        if self._deleting:
            self.notify("Files are still being deleted.", severity="warning")
            return
        self.dismiss(None)

    # Selecting

    def _is_fully_selected(self, group: list[File]) -> bool:
        return all(file.id in self._selected for file in group)

    def _panel_hint(self) -> str:
        files = [file for group in self._groups for file in group if file.id in self._selected]
        keep = ""
        if len(self._sources) > 1:
            names = [f"{number} keep {escape(source.name)}" for number, source in enumerate(self._sources.values(), 1)]
            keep = " · ".join([*names, "a same for all"]) + " · "
        if not files:
            return f"{keep or 'biggest savings first · '}space select · x delete {self.NOUN}"
        size = format_size(sum(file.size_bytes for file in files))
        return f"{plural(len(files), self.NOUN)} selected, {size} · {keep}c clear · x delete selected"

    def _update_hint(self) -> None:
        self.query_one("#duplicates-panel", Container).border_subtitle = self._panel_hint()

    def action_toggle_file(self) -> None:
        node = self._tree().cursor_node
        if node is None:
            return
        if node.data is None:
            node.toggle()
        else:
            self._toggle_file(node)

    @on(Tree.NodeSelected, "#duplicates")
    def _node_chosen(self, event: Tree.NodeSelected[File | None]) -> None:
        """Enter and clicks select files too."""
        if event.node.data is not None:
            self._toggle_file(event.node)

    def _toggle_file(self, node: TreeNode[File | None]) -> None:
        file = node.data
        if file is None or self._deleting:
            return
        self._selected ^= {file.id}
        node.set_label(self._file_label(file))
        if node.parent is not None:
            group = [child.data for child in node.parent.children if child.data is not None]
            node.parent.set_label(self._group_label(group))
        self._update_hint()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("keep_source", "keep_same_everywhere"):
            return len(self._sources) > 1
        return super().check_action(action, parameters)

    def _current_group_node(self) -> TreeNode[File | None] | None:
        """Returns the group under the cursor, or the one of the file under it."""
        node = self._tree().cursor_node
        return node if node is None or node.data is None else node.parent

    def _keep_only(self, group: list[File], source_id: int | None) -> None:
        """Selects exactly the copies outside of this source, so that only its own ones would be left."""
        for file in group:
            if file.source_id == source_id:
                self._selected.discard(file.id)
            else:
                self._selected.add(file.id)

    def action_keep_source(self, index: int) -> None:
        """Keeps the copies of one source in the current group. Doing it again deselects the others."""
        node = self._current_group_node()
        if node is None or self._deleting:
            return
        source_id = list(self._sources)[index]
        group = [child.data for child in node.children if child.data is not None]
        if self._find_kept_source(group) == source_id:
            self._selected -= {file.id for file in group}
        else:
            self._keep_only(group, source_id)
        for child in node.children:
            if child.data is not None:
                child.set_label(self._file_label(child.data))
        node.set_label(self._group_label(group))
        self._update_hint()

    def _find_kept_source(self, group: list[File]) -> int | None:
        """Returns the id of the source whose copies are the only ones that are not selected, if there is one."""
        for source_id in self._sources:
            if all((file.id in self._selected) == (file.source_id != source_id) for file in group):
                return source_id
        return None

    def action_keep_same_everywhere(self) -> None:
        """Keeps the copies of the same source in all groups as in the current one."""
        node = self._current_group_node()
        if node is None or self._deleting:
            return
        source_id = self._find_kept_source([child.data for child in node.children if child.data is not None])
        if source_id is None:
            self.notify("Press 1 or 2 first to choose which source to keep in this group.", severity="warning")
            return
        for group in self._groups:
            self._keep_only(group, source_id)
        self._rebuild()
        self.notify(f"Keeping the copies in {self._sources[source_id].name} in all groups. Press x to delete the others.", markup=False)

    def action_clear_selection(self) -> None:
        if self._selected and not self._deleting:
            self._selected.clear()
            self._rebuild()

    # Deleting

    def action_delete_files(self) -> None:
        """Deletes the selected files or, if none are selected, the one under the cursor."""
        if self._deleting:
            return
        files = [file for group in self._groups for file in group if file.id in self._selected]
        if not files:
            node = self._tree().cursor_node
            if node is None or node.data is None:
                self.notify(f"Select a {self.NOUN} (not a group) to delete it.", severity="warning")
                return
            files = [node.data]

        lost_groups = [group for group in self._groups if self._is_fully_selected(group)]
        # Only these files may be deleted without leaving a copy.
        approved_ids = {file.id for group in lost_groups for file in group if file.id is not None}

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._deleting = True
                total = self._count_files(files)
                self.query_one("#deletion-progress", ProgressBar).update(total=total, progress=0)
                self._show_progress(0, total)
                self.add_class("-deleting")
                self._delete_files(files, approved_ids)

        self.app.push_screen(self._confirmation(files, lost_groups), on_answer)  # pyright: ignore[reportUnknownMemberType]

    def _count_files(self, files: list[File]) -> int:
        """Returns how many files the progress counts."""
        return len(files)

    def _describe_origins(self, files: list[File]) -> str:
        """Tells how many of the files are in each source, if there are several."""
        if len(self._sources) == 1:
            return ""
        counts = Counter(file.source_id for file in files)
        origins = [f"{counts[id]:,} from {source.name}" for id, source in self._sources.items() if id is not None and counts[id]]
        return f" ({', '.join(origins)})"

    def _confirmation(self, files: list[File], lost_groups: list[list[File]]) -> ConfirmDeleteScreen:
        if len(files) == 1:
            return ConfirmDeleteScreen(
                title="Delete file",
                message="This file will be deleted from disk and removed from the index:",
                subject=f"{files[0].path} ({format_size(files[0].size_bytes)})",
                warning="This cannot be undone.",
            )

        size = format_size(sum(file.size_bytes for file in files))
        subject = f"{plural(len(files), 'file')}, {size}{self._describe_origins(files)}"
        danger = consent = ""
        if lost_groups:
            names = [f"• {Path(group[0].path).name} ({len(group)} copies)" for group in lost_groups[:self.MAX_LISTED_FILES]]
            if len(lost_groups) > len(names):
                names.append(f"… and {len(lost_groups) - len(names):,} more")
            danger = "\n".join([
                f"⚠ You selected ALL copies in {plural(len(lost_groups), 'group')}. No copy {self._scope} will be left of:", *names,
            ])
            consent = f"Yes, delete all copies in {plural(len(lost_groups), 'group')}"
        return ConfirmDeleteScreen(
            title="Delete selected files",
            message="These files will be deleted from disk and from the index:",
            subject=subject,
            warning="This cannot be undone.",
            danger=danger,
            consent=consent,
        )

    @work(thread=True)
    def _delete_files(self, files: list[File], approved_ids: set[int]) -> None:
        """Runs in a background thread with its own connection, since comparing many large files takes a while."""
        last_update = 0.0

        def on_progress(done: int, _: File) -> None:
            nonlocal last_update
            now = time.monotonic()
            if now - last_update >= 0.1:
                last_update = now
                self.app.call_from_thread(self._show_progress, done, len(files))  # pyright: ignore[reportUnknownMemberType]

        source_ids = [source_id for source_id in self._sources if source_id is not None]
        try:
            with closing(connect(self._database_path)) as connection:
                result = delete_duplicates(connection, files, source_ids, approved_ids, on_progress)
        except DatabaseError as error:
            result = DeletionResult(kept=[(file, str(error)) for file in files])
        self.app.call_from_thread(self._files_deleted, result)  # pyright: ignore[reportUnknownMemberType]

    def _show_progress(self, done: int, total: int) -> None:
        self.query_one("#deletion-count", Label).update(f"Deleting file {done + 1:,} of {total:,}")
        self.query_one("#deletion-progress", ProgressBar).update(progress=done)
        self.query_one("#duplicates-panel", Container).border_subtitle = "deleting files…"

    def _files_deleted(self, result: DeletionResult) -> None:
        self._deleting = False
        self.remove_class("-deleting")
        deleted_ids = {file.id for file in result.deleted}
        self._groups = [[file for file in group if file.id not in deleted_ids] for group in self._groups]
        self._rebuild()

        if result.deleted:
            what = Path(result.deleted[0].path).name if len(result.deleted) == 1 else plural(len(result.deleted), "file")
            size = format_size(sum(file.size_bytes for file in result.deleted))
            self.notify(f"Freed {size}", title=f"Deleted {what}", markup=False)
        if result.kept:
            file, reason = result.kept[0]
            more = f"\n… and {len(result.kept) - 1:,} more" if len(result.kept) > 1 else ""
            self.notify(
                f"{file.path}\n{reason}{more}", title=f"{plural(len(result.kept), 'file')} not deleted",
                severity="error", markup=False,
            )
        if not self._groups:
            self.notify(f"No duplicates left {self._scope}.", title="All clean ✔")
            self.dismiss(None)

    # Folders

    def action_show_folders(self) -> None:
        """Lists whole folders that are identical."""
        if self._deleting:
            return
        sources = list(self._sources.values())
        try:
            groups = find_duplicate_folders(self._connection, sources)
        except ValueError as error:
            self.notify(str(error), severity="error", markup=False)
            return
        if not groups:
            self.notify(f"No identical folders {self._scope}.", markup=False)
            return
        screen = DuplicateFoldersScreen(self._database_path, self._connection, sources, groups, self._find_conflict)
        self.app.push_screen(screen, self._folders_closed)  # pyright: ignore[reportUnknownMemberType]

    def _folders_closed(self, _: None) -> None:
        # Files in deleted folders are gone.
        sources = list(self._sources.values())
        self._groups = (
            find_file_duplicates(self._connection, sources[0]) if len(sources) == 1
            else find_cross_source_duplicates(self._connection, sources[0], sources[1])
        )
        self._rebuild()
        if not self._groups:
            self.dismiss(None)


class DuplicateFoldersScreen(DuplicatesScreen, ModalScreen[None]):
    """
    Lists groups of identical folders and allows deleting the copies, like DuplicatesScreen does for files.

    Covers the whole screen, but is modal so that the app's keys cannot start indexing while something is deleted.
    """

    DEFAULT_CSS = """
    DuplicateFoldersScreen {
        background: $background;
    }

    DuplicateFoldersScreen.-deleting #deletion {
        display: block;
    }

    DuplicateFoldersScreen.-deleting #savings {
        display: none;
    }
    """

    BINDINGS = [
        Binding("f", "back", "Back to files"),
        Binding("h", "toggle_development", "Show or hide dev folders"),
    ]

    TITLE_TEXT = "🗀 Identical folders"
    NOUN = "folder"
    FULL_SELECTION_TEXT = "all copies selected, one will be kept"

    def __init__(
        self, database_path: str, connection: Connection, sources: list[Source], groups: list[FolderGroup],
        find_conflict: Callable[[], str | None],
    ) -> None:
        super().__init__(database_path, connection, sources, [], find_conflict)
        self._shows_development = False
        self._folder_groups: dict[str, FolderGroup] = {}
        """The groups that are shown, by the hash of their folders."""
        self._use_groups(groups)

    def _use_groups(self, found: list[FolderGroup]) -> None:
        self._hidden_count = 0 if self._shows_development else sum(group.is_development for group in found)
        shown = [group for group in found if self._shows_development or not group.is_development]
        self._folder_groups = {group.folders[0].hash: group for group in shown}
        self._groups = [list[File](group.folders) for group in shown]

    def _reload(self) -> None:
        self._use_groups(find_duplicate_folders(self._connection, list(self._sources.values())))
        self._rebuild()

    def _get_wasted_bytes(self) -> int:
        # Groups can overlap, because a folder can have more copies than the one it is in.
        return get_freeable_bytes(list(self._folder_groups.values()))

    def _group_label(self, group: list[File]) -> Text:
        label = super()._group_label(group)
        details = self._folder_groups[group[0].hash]
        label.append("  ·  ", "dim").append(plural(details.file_count, "file"), "cyan")
        if details.names_differ:
            label.append("  ·  names inside differ", "yellow")
        return label

    def _file_label(self, file: File) -> Text:
        return super()._file_label(file).append("/", "bold")

    def _panel_hint(self) -> str:
        hidden = f" · h show {self._hidden_count:,} more with dev folders" if self._hidden_count else ""
        return super()._panel_hint() + hidden

    def action_toggle_development(self) -> None:
        if not self._deleting:
            self._shows_development = not self._shows_development
            self._reload()

    def action_delete_files(self) -> None:
        conflict = self._find_conflict()
        if conflict is not None:
            self.notify(conflict, severity="warning", markup=False)
            return
        super().action_delete_files()

    def _count_files(self, files: list[File]) -> int:
        return sum(self._folder_groups[folder.hash].file_count for folder in files)

    def _confirmation(self, files: list[File], lost_groups: list[list[File]]) -> ConfirmDeleteScreen:
        size = format_size(sum(folder.size_bytes for folder in files))
        file_count = plural(self._count_files(files), "file")
        notes = ["Each one is compared with its copy on disk first, and the last copy is always kept."]
        if any(self._folder_groups[folder.hash].names_differ for folder in files):
            notes.append("⚠ In some of them, files or folders have other names than in the copy. These names will be lost.")
        return ConfirmDeleteScreen(
            title="Delete folder" if len(files) == 1 else "Delete selected folders",
            message="This folder will be deleted with everything in it:" if len(files) == 1
            else "These folders will be deleted with everything in them:",
            subject=f"{files[0].path} ({file_count}, {size})" if len(files) == 1
            else f"{plural(len(files), 'folder')} with {file_count}, {size}{self._describe_origins(files)}",
            warning="\n".join([*notes, "This cannot be undone."]),
        )

    @work(thread=True)
    def _delete_files(self, files: list[File], approved_ids: set[int]) -> None:
        """Runs in a background thread with its own connection, since reading large folders takes a while."""
        last_update = 0.0

        def on_progress(done: int, total: int, _: str) -> None:
            nonlocal last_update
            now = time.monotonic()
            if now - last_update >= 0.1:
                last_update = now
                self.app.call_from_thread(self._show_progress, done, total)  # pyright: ignore[reportUnknownMemberType]

        chosen = {(folder.source_id, folder.path) for folder in files}
        try:
            with closing(connect(self._database_path)) as connection:
                result = delete_duplicate_folders(connection, list(self._sources.values()), chosen, on_progress)
        except (ValueError, DatabaseError) as error:
            result = DeletionResult(kept=[(folder, str(error)) for folder in files])
        self.app.call_from_thread(self._files_deleted, result)  # pyright: ignore[reportUnknownMemberType]

    def _show_progress(self, done: int, total: int) -> None:
        self.query_one("#deletion-count", Label).update(f"Comparing and deleting: {done:,} of {plural(total, 'file')}")
        self.query_one("#deletion-progress", ProgressBar).update(progress=done)
        self.query_one("#duplicates-panel", Container).border_subtitle = "deleting folders…"

    def _files_deleted(self, result: DeletionResult) -> None:
        self._deleting = False
        self.remove_class("-deleting")
        self._reload()
        if result.deleted:
            size = format_size(sum(folder.size_bytes for folder in result.deleted))
            self.notify(f"Freed {size}", title=f"Deleted {plural(len(result.deleted), 'folder')}", markup=False)
        if result.kept:
            folder, reason = result.kept[0]
            more = f"\n… and {len(result.kept) - 1:,} more" if len(result.kept) > 1 else ""
            self.notify(
                f"{folder.path}\n{reason}{more}", title=f"{plural(len(result.kept), 'folder')} not deleted",
                severity="error", markup=False,
            )
        if not self._groups and not self._hidden_count:
            self.notify(f"No identical folders left {self._scope}.", title="All clean ✔", markup=False)
            self.dismiss(None)


class StatisticsScreen(Screen[None]):
    """Shows how many files of each type, like pictures or videos, a source has."""

    DEFAULT_CSS = """
    StatisticsScreen #stats {
        height: auto;
        margin: 1 1 0 1;
    }

    #types-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #types {
        height: 1fr;
        background: transparent;
    }
    """

    BINDINGS = [Binding("escape,t", "back", "Back")]

    BAR_WIDTH = 20
    SHOWN_SUFFIXES = 4

    def __init__(self, source: Source, stats: list[FileTypeStats]) -> None:
        super().__init__()
        self._source = source
        self._stats = stats

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Files indexed", id="stat-files")
            yield StatCard("Total size", id="stat-size")
            yield StatCard("File types", id="stat-types")

        with Container(id="types-panel") as panel:
            panel.border_title = Text(f"▦ File types in {self._source.name}")
            yield DataTable[Text](id="types", cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"Statistics of {self._source.name}"
        total_files = sum(stats.file_count for stats in self._stats)
        self.query_one("#stat-files", StatCard).set_value(f"{total_files:,}")
        self.query_one("#stat-size", StatCard).set_value(format_size(sum(stats.size_bytes for stats in self._stats)))
        self.query_one("#stat-types", StatCard).set_value(str(len(self._stats)))

        table = cast(DataTable[Text], self.query_one("#types", DataTable))
        table.add_columns("Type", Text("Files", justify="right"), Text("Size", justify="right"), "Share of files", "Extensions")
        for stats in self._stats:
            table.add_row(
                Text(f"{FILE_TYPE_ICONS.get(stats.name, FILE_TYPE_ICONS[OTHER])} {stats.name}", style="bold"),
                Text(f"{stats.file_count:,}", style="green", justify="right"),
                Text(format_size(stats.size_bytes), style="cyan", justify="right"),
                self._share_cell(stats.file_count / total_files),
                self._suffixes_cell(stats),
            )

    def _share_cell(self, share: float) -> Text:
        filled = max(1, round(share * self.BAR_WIDTH))
        percent = "<1%" if share < 0.01 else f"{share:.0%}"
        return Text.assemble(("█" * filled, "magenta"), ("░" * (self.BAR_WIDTH - filled), "dim"), f" {percent:>4}")

    def _suffixes_cell(self, stats: FileTypeStats) -> Text:
        parts = [f"{suffix or 'none'} {count:,}" for suffix, count in stats.suffixes.most_common(self.SHOWN_SUFFIXES)]
        if len(stats.suffixes) > self.SHOWN_SUFFIXES:
            parts.append("…")
        return Text(" · ".join(parts), style="dim")

    def action_back(self) -> None:
        self.dismiss(None)


class DevFoldersScreen(ModalScreen[None]):
    """
    Lists the development folders of a source, like node_modules, and deletes the selected ones at once.

    Covers the whole screen, but is modal so that the app's keys cannot start indexing while folders are deleted.
    """

    DEFAULT_CSS = """
    DevFoldersScreen {
        background: $background;
    }

    DevFoldersScreen #stats {
        height: auto;
        margin: 1 1 0 1;
    }

    #folders-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #folders {
        height: 1fr;
        border: none;
        background: transparent;
    }

    #folders-message {
        width: 1fr;
        height: 1fr;
        content-align: center middle;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("a", "toggle_all", "All / none"),
        Binding("t", "toggle_type", "All / none of this type"),
        Binding("x,delete", "delete_folders", "Delete selected"),
    ]

    def __init__(self, database_path: str, source: Source) -> None:
        super().__init__()
        self._stopped = Event()
        self._database_path = database_path
        self._source = source
        self._folders: list[DevFolder] = []
        self._busy = True
        """Whether folders are being searched or deleted."""
        self._deleting = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Folders selected", id="stat-folders")
            yield StatCard("Files", id="stat-files")
            yield StatCard("Size", id="stat-size")
        with Container(id="folders-panel") as panel:
            panel.border_title = Text(f"⌦ Development folders in {self._source.name}")
            panel.border_subtitle = "biggest first · space select · t type · a all · x delete selected"
            yield SelectionList[int](id="folders")
            yield Static(id="folders-message", markup=False)
        yield Footer()

    def on_unmount(self) -> None:
        self._stopped.set()

    def on_mount(self) -> None:
        self.sub_title = f"Development folders in {self._source.name}"
        self._show_message("Searching for development folders…")
        self._find_folders()

    def _list(self) -> SelectionList[int]:
        return cast(SelectionList[int], self.query_one("#folders", SelectionList))

    def _show_message(self, message: str) -> None:
        """Shows a message instead of the list."""
        self._list().display = False
        label = self.query_one("#folders-message", Static)
        label.update(message)
        label.display = True

    # Searching

    @work(thread=True)
    def _find_folders(self) -> None:
        worker = cast(Worker[None], get_current_worker())
        folders: list[DevFolder] = []
        error: OSError | None = None
        try:
            for folder in find_dev_folders(self._source, self._stopped):
                if worker.is_cancelled:
                    return
                folders.append(folder)
        except StoppedError:
            return
        except OSError as caught:
            error = caught
        if not worker.is_cancelled:
            self.app.call_from_thread(self._folders_found, folders, error)  # pyright: ignore[reportUnknownMemberType]

    def _folders_found(self, folders: list[DevFolder], error: OSError | None) -> None:
        self._busy = False
        if error is not None:
            self.notify(str(error), title="Could not search for folders", severity="error", markup=False)
            self.dismiss(None)
            return
        self._show_folders(folders, {folder.path for folder in folders})

    def _show_folders(self, folders: list[DevFolder], selected: set[str]) -> None:
        self._folders = sorted(folders, key=lambda folder: (-folder.size_bytes, folder.path))
        name_width = max((cell_len(folder.name) for folder in folders), default=0)
        folder_list = self._list()
        folder_list.clear_options()
        folder_list.add_options([
            Selection(self._folder_label(folder, name_width), index, folder.path in selected)
            for index, folder in enumerate(self._folders)
        ])
        self._update_stats()

        if not self._folders:
            self._show_message("No development folders found.")
            return
        self.query_one("#folders-message", Static).display = False
        folder_list.display = True
        folder_list.highlighted = 0
        folder_list.focus()

    def _folder_label(self, folder: DevFolder, name_width: int) -> Text:
        parent = Path(folder.path).relative_to(self._source.path).parent
        return Text.assemble(
            (set_cell_size(folder.name, name_width), "bold yellow" if folder.name == GIT_FOLDER else "bold"),
            f"  {format_size(folder.size_bytes):>10}  ",
            ("in this folder" if str(parent) == "." else str(parent), "dim"),
        )

    # Selecting

    def _selected(self) -> list[DevFolder]:
        return [self._folders[index] for index in sorted(self._list().selected)]

    @on(SelectionList.SelectedChanged, "#folders")
    def _update_stats(self) -> None:
        selected = self._selected()
        self.query_one("#stat-folders", StatCard).set_value(f"{len(selected):,} of {len(self._folders):,}")
        self.query_one("#stat-files", StatCard).set_value(f"{sum(folder.file_count for folder in selected):,}")
        self.query_one("#stat-size", StatCard).set_value(format_size(sum(folder.size_bytes for folder in selected)))

    def _toggle(self, indexes: set[int]) -> None:
        """Selects all of these folders, or deselects them if they are all selected already."""
        folder_list = self._list()
        change = folder_list.deselect if indexes <= set(folder_list.selected) else folder_list.select
        for index in indexes:
            change(index)

    def action_toggle_all(self) -> None:
        if not self._busy:
            self._toggle(set(range(len(self._folders))))

    def action_toggle_type(self) -> None:
        highlighted = self._list().highlighted
        if self._busy or highlighted is None:
            return
        name = self._folders[highlighted].name
        self._toggle({index for index, folder in enumerate(self._folders) if folder.name == name})

    # Deleting

    def action_delete_folders(self) -> None:
        if self._busy:
            return
        selected = self._selected()
        if not selected:
            self.notify("Select at least one folder to delete.", severity="warning")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._busy = self._deleting = True
                self._show_message("Deleting…")
                self._delete_folders(selected)

        counts = Counter(folder.name for folder in selected)
        warning = "This cannot be undone."
        if GIT_FOLDER in counts:
            warning = (
                "Deleting .git folders loses the history of these repositories, "
                "including commits that were never pushed. This cannot be undone."
            )
        dialog = ConfirmDeleteScreen(
            title="Delete development folders",
            message=f"{plural(len(selected), 'folder')} will be deleted from disk and removed from the index:",
            subject=f"{', '.join(f'{count:,} × {name}' for name, count in counts.most_common())}\n"
            f"{format_size(sum(folder.size_bytes for folder in selected))} in {self._source.location}",
            warning=warning,
        )
        self.app.push_screen(dialog, on_answer)  # pyright: ignore[reportUnknownMemberType]

    @work(thread=True)
    def _delete_folders(self, folders: list[DevFolder]) -> None:
        """Runs in a background thread with its own connection, since large folders take a while to delete."""
        worker = cast(Worker[None], get_current_worker())
        deleted: list[DevFolder] = []
        errors: list[str] = []
        try:
            with closing(connect(self._database_path)) as connection, RemoteDrives() as drives:
                for number, folder in enumerate(folders, start=1):
                    if worker.is_cancelled:
                        return
                    self.app.call_from_thread(  # pyright: ignore[reportUnknownMemberType]
                        self._show_message, f"Deleting folder {number:,} of {len(folders):,}…\n\n{folder.path}"
                    )
                    try:
                        delete_dev_folder(connection, self._source, folder, drives)
                    except OSError as error:
                        errors.append(str(error))
                    else:
                        deleted.append(folder)
        except DatabaseError as error:
            errors.append(f"The index could not be updated: {error}")
        if not worker.is_cancelled:
            self.app.call_from_thread(self._folders_deleted, deleted, errors)  # pyright: ignore[reportUnknownMemberType]

    def _folders_deleted(self, deleted: list[DevFolder], errors: list[str]) -> None:
        self._busy = self._deleting = False
        if deleted:
            self.notify(
                format_size(sum(folder.size_bytes for folder in deleted)),
                title=f"Deleted {plural(len(deleted), 'folder')}",
            )
        if errors:
            more = f"\n… and {len(errors) - 1:,} more" if len(errors) > 1 else ""
            self.notify(errors[0] + more, title="Could not delete everything", severity="error", markup=False)

        # Folders that could not be deleted stay listed, but have to be selected again.
        gone = {folder.path for folder in deleted}
        remaining = [folder for folder in self._folders if folder.path not in gone]
        if remaining:
            self._show_folders(remaining, set())
        else:
            self.dismiss(None)

    def action_back(self) -> None:
        if self._deleting:
            self.notify("Folders are still being deleted.", severity="warning")
            return
        self.dismiss(None)


class EmptyFoldersScreen(ModalScreen[None]):
    """
    Lists the empty folders of a source and deletes the selected ones at once.

    Covers the whole screen, but is modal so that the app's keys cannot start indexing while folders are deleted.
    """

    DEFAULT_CSS = """
    EmptyFoldersScreen {
        background: $background;
    }

    EmptyFoldersScreen #stats {
        height: auto;
        margin: 1 1 0 1;
    }

    #folders-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #folders {
        height: 1fr;
        border: none;
        background: transparent;
    }

    #folders-message {
        width: 1fr;
        height: 1fr;
        content-align: center middle;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("a", "toggle_all", "All / none"),
        Binding("x,delete", "delete_folders", "Delete selected"),
    ]

    def __init__(self, source: Source) -> None:
        super().__init__()
        self._stopped = Event()
        self._source = source
        self._folders: list[EmptyFolder] = []
        self._busy = True
        """Whether folders are being searched or deleted."""
        self._deleting = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Folders selected", id="stat-folders")
            yield StatCard("Empty folders in them", id="stat-subfolders")
        with Container(id="folders-panel") as panel:
            panel.border_title = Text(f"⌦ Empty folders in {self._source.name}")
            panel.border_subtitle = "space select · a all · x delete selected"
            yield SelectionList[int](id="folders")
            yield Static(id="folders-message", markup=False)
        yield Footer()

    def on_unmount(self) -> None:
        self._stopped.set()

    def on_mount(self) -> None:
        self.sub_title = f"Empty folders in {self._source.name}"
        self._show_message("Searching for empty folders…")
        self._find_folders()

    def _list(self) -> SelectionList[int]:
        return cast(SelectionList[int], self.query_one("#folders", SelectionList))

    def _show_message(self, message: str) -> None:
        """Shows a message instead of the list."""
        self._list().display = False
        label = self.query_one("#folders-message", Static)
        label.update(message)
        label.display = True

    # Searching

    @work(thread=True)
    def _find_folders(self) -> None:
        worker = cast(Worker[None], get_current_worker())
        folders: list[EmptyFolder] = []
        error: OSError | None = None
        try:
            folders = find_empty_folders(self._source, self._stopped)
        except StoppedError:
            return
        except OSError as caught:
            error = caught
        if not worker.is_cancelled:
            self.app.call_from_thread(self._folders_found, folders, error)  # pyright: ignore[reportUnknownMemberType]

    def _folders_found(self, folders: list[EmptyFolder], error: OSError | None) -> None:
        self._busy = False
        if error is not None:
            self.notify(str(error), title="Could not search for folders", severity="error", markup=False)
            self.dismiss(None)
            return
        self._show_folders(folders, is_selected=True)

    def _show_folders(self, folders: list[EmptyFolder], is_selected: bool) -> None:
        self._folders = folders
        folder_list = self._list()
        folder_list.clear_options()
        folder_list.add_options([
            Selection(self._folder_label(folder), index, is_selected) for index, folder in enumerate(folders)
        ])
        self._update_stats()

        if not folders:
            self._show_message("No empty folders found.")
            return
        self.query_one("#folders-message", Static).display = False
        folder_list.display = True
        folder_list.highlighted = 0
        folder_list.focus()

    def _folder_label(self, folder: EmptyFolder) -> Text:
        path = str(Path(folder.path).relative_to(self._source.path))
        # Line breaks and control characters in a name would break the layout.
        shown = "".join(char if char.isprintable() else "�" for char in path)
        count = f"  with {plural(folder.subfolder_count, 'empty folder')} in it" if folder.subfolder_count else ""
        return Text.assemble((f"{shown}/", "bold"), (count, "dim"))

    # Selecting

    def _selected(self) -> list[EmptyFolder]:
        return [self._folders[index] for index in sorted(self._list().selected)]

    @on(SelectionList.SelectedChanged, "#folders")
    def _update_stats(self) -> None:
        selected = self._selected()
        self.query_one("#stat-folders", StatCard).set_value(f"{len(selected):,} of {len(self._folders):,}")
        self.query_one("#stat-subfolders", StatCard).set_value(f"{sum(folder.subfolder_count for folder in selected):,}")

    def action_toggle_all(self) -> None:
        if self._busy:
            return
        folder_list = self._list()
        if len(folder_list.selected) == len(self._folders):
            folder_list.deselect_all()
        else:
            folder_list.select_all()

    # Deleting

    def action_delete_folders(self) -> None:
        if self._busy:
            return
        selected = self._selected()
        if not selected:
            self.notify("Select at least one folder to delete.", severity="warning")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._busy = self._deleting = True
                self._show_message("Deleting…")
                self._delete_folders(selected)

        subfolder_count = sum(folder.subfolder_count for folder in selected)
        contained = f", with {plural(subfolder_count, 'empty folder')} in them" if subfolder_count else ""
        dialog = ConfirmDeleteScreen(
            title="Delete empty folders",
            message=f"These will be deleted from {'disk' if self._source.remote is None else 'the server'}:",
            subject=f"{plural(len(selected), 'folder')}{contained}\n{self._source.location}",
            warning="Folders that are not empty anymore are kept. This cannot be undone.",
        )
        self.app.push_screen(dialog, on_answer)  # pyright: ignore[reportUnknownMemberType]

    @work(thread=True)
    def _delete_folders(self, folders: list[EmptyFolder]) -> None:
        worker = cast(Worker[None], get_current_worker())

        def on_progress(done: int, name: str) -> None:
            if not worker.is_cancelled:
                self.app.call_from_thread(  # pyright: ignore[reportUnknownMemberType]
                    self._show_message, f"Deleting folder {done + 1:,} of {len(folders):,}…\n\n{name}"
                )

        result = delete_empty_folders(self._source, folders, on_progress, self._stopped)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._folders_deleted, result)  # pyright: ignore[reportUnknownMemberType]

    def _folders_deleted(self, result: EmptyFolderDeletionResult) -> None:
        self._busy = self._deleting = False
        if result.deleted:
            self.notify("", title=f"Deleted {plural(len(result.deleted), 'empty folder')}")
        if result.failed:
            more = f"\n… and {len(result.failed) - 1:,} more" if len(result.failed) > 1 else ""
            self.notify(result.failed[0][1] + more, title="Could not delete everything", severity="error", markup=False)

        # Folders that could not be deleted stay listed, but have to be selected again.
        gone = {folder.path for folder in result.deleted}
        remaining = [folder for folder in self._folders if folder.path not in gone]
        if remaining:
            self._show_folders(remaining, is_selected=False)
        else:
            self.dismiss(None)

    def action_back(self) -> None:
        if self._deleting:
            self.notify("Folders are still being deleted.", severity="warning")
            return
        self.dismiss(None)


class FilesScreen(ModalScreen[None]):
    """
    Browses the files and folders of a source as they are on disk right now, and deletes them.

    Covers the whole screen, but is modal so that the app's keys cannot start indexing while something is deleted.
    """

    DEFAULT_CSS = """
    FilesScreen {
        background: $background;
    }

    #items-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #items {
        height: 1fr;
        border: none;
        background: transparent;
    }

    #items-message {
        width: 1fr;
        height: 1fr;
        content-align: center middle;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("backspace,left", "go_up", "Up"),
        Binding("space", "toggle_item", "Select"),
        Binding("a", "toggle_all", "All / none"),
        Binding("v", "view_file", "View in file manager"),
        Binding("d", "download_file", "Download"),
        Binding("r", "reload", "Reload"),
        Binding("x,delete", "delete_items", "Delete"),
    ]

    def __init__(
        self, database_path: str, source: Source, find_conflict: Callable[[], str | None], download: Callable[[str, str], None],
    ) -> None:
        """
        find_conflict returns why nothing can be deleted right now, or None if it can. download gets the folder and name of
        a file on the server, and continues in the background when this screen is closed.
        """
        super().__init__()
        self._database_path = database_path
        self._source = source
        self._find_conflict = find_conflict
        self._download = download
        # Kept open, because connecting again for every folder would take too long. Only used by one thread at a time.
        self._drives = RemoteDrives()
        self._folder = ""
        self._items: list[FolderItem] = []
        self._selected: set[str] = set()
        self._busy = False
        """Whether a folder is being loaded or something is being deleted."""
        self._deleting = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Container(id="items-panel") as panel:
            panel.border_subtitle = "enter open · backspace up · space select · x delete"
            yield OptionList(id="items")
            yield Static(id="items-message", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"Files in {self._source.name}"
        self._open("")

    def on_unmount(self) -> None:
        if not self._busy:
            self._drives.close()

    def _show_message(self, message: str) -> None:
        """Shows a message instead of the list."""
        self.query_one("#items", OptionList).display = False
        label = self.query_one("#items-message", Static)
        label.update(message)
        label.display = True

    # Opening folders

    def _open(self, folder: str, highlighted: str | None = None) -> None:
        """Loads a folder, given by its path within the source, and moves the cursor to the item with the given name."""
        self._busy = True
        self._show_message("Opening the folder…")
        self._load(folder, highlighted)

    @work(thread=True)
    def _load(self, folder: str, highlighted: str | None) -> None:
        content: FolderContent | None = None
        error = ""
        try:
            content = list_items(self._source, folder, self._get_drive())
        except OSError as caught:
            error = str(caught)
            self._drives.close()  # The connection may not work anymore.
        worker = cast(Worker[None], get_current_worker())
        if worker.is_cancelled:
            self._drives.close()
            return
        self.app.call_from_thread(self._loaded, folder, content, error, highlighted)  # pyright: ignore[reportUnknownMemberType]

    def _get_drive(self) -> RemoteDrive | None:
        return None if self._source.remote is None else self._drives.get(self._source.remote)

    def _loaded(self, folder: str, content: FolderContent | None, error: str, highlighted: str | None) -> None:
        self._busy = False
        self._folder = folder
        self._selected.clear()
        self._items = [] if content is None else content.items
        title = f"▤ {self._source.name}/{folder}"
        self.query_one("#items-panel", Container).border_title = Text(title)
        if content is None:
            self._show_message(f"Could not open the folder.\n\n{error}\n\nPress r to try again.")
            return
        if content.unreadable_count:
            self.notify(
                "Their names are not valid UTF-8. Deleting this folder would delete them too.",
                title=f"{plural(content.unreadable_count, 'item')} not shown", severity="warning",
            )
        if not self._items:
            self._show_message("There are no files or folders in here.")
            return
        option_list = self.query_one("#items", OptionList)
        option_list.clear_options()
        option_list.add_options([Option(self._label(item)) for item in self._items])
        self.query_one("#items-message", Static).display = False
        option_list.display = True
        names = [item.name for item in self._items]
        option_list.highlighted = names.index(highlighted) if highlighted in names else 0
        option_list.focus()

    def _label(self, item: FolderItem) -> Text:
        is_selected = item.name in self._selected
        # Line breaks and control characters in a name would break the layout.
        name = "".join(char if char.isprintable() else "�" for char in item.name)
        modified = time.strftime("%Y-%m-%d %H:%M", time.localtime(item.modified)) if item.modified > 0 else ""
        size = "" if item.kind == "folder" else format_size(item.size_bytes)
        label = Text.assemble(
            ("■ " if is_selected else "□ ", "bold red" if is_selected else "dim"),
            (f"{size:>10}  {modified:16}  ", "dim"),
            (f"{name}/", "bold cyan") if item.kind == "folder" else name,
            (" (link)", "dim") if item.kind == "link" else "",
        )
        label.no_wrap = True
        label.overflow = "ellipsis"
        return label

    def action_go_up(self) -> None:
        if not self._busy and self._folder:
            parent, _, name = self._folder.rpartition("/")
            self._open(parent, name)

    def action_reload(self) -> None:
        if not self._busy:
            item = self._highlighted()
            self._open(self._folder, item.name if item else None)

    @on(OptionList.OptionSelected, "#items")
    def _item_chosen(self, event: OptionList.OptionSelected) -> None:
        if self._busy:
            return
        item = self._items[event.option_index]
        if item.kind == "folder":
            self._open(f"{self._folder}/{item.name}" if self._folder else item.name)
        else:
            self._toggle([event.option_index])

    # Viewing and downloading

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Only offers viewing for files on this computer, and downloading for the ones on a server."""
        if action == "view_file":
            return self._source.remote is None
        if action == "download_file":
            return self._source.remote is not None
        return True

    def action_view_file(self) -> None:
        item = self._highlighted()
        if self._busy or item is None:
            return
        if item.kind == "folder":
            self.notify("Choose a file to view.", severity="warning")
            return
        self._show_file(self._folder, item.name)

    @work(thread=True)
    def _show_file(self, folder: str, name: str) -> None:
        """Runs in a background thread, because starting the file manager can take a moment."""
        try:
            show_item(self._source, folder, name)
        except OSError as error:
            self.app.call_from_thread(  # pyright: ignore[reportUnknownMemberType]
                self.notify, str(error), title="Could not show file", severity="error", markup=False
            )

    def action_download_file(self) -> None:
        item = self._highlighted()
        if self._busy or item is None:
            return
        if item.kind != "file":
            self.notify("Only files can be downloaded.", severity="warning")
            return
        self._download(self._folder, item.name)

    # Selecting

    def _highlighted(self) -> FolderItem | None:
        index = self.query_one("#items", OptionList).highlighted
        return self._items[index] if index is not None and index < len(self._items) else None

    def _toggle(self, indexes: list[int]) -> None:
        """Selects all of these items, or deselects them if they are all selected already."""
        names = {self._items[index].name for index in indexes}
        if names <= self._selected:
            self._selected -= names
        else:
            self._selected |= names
        option_list = self.query_one("#items", OptionList)
        for index in indexes:
            option_list.replace_option_prompt_at_index(index, self._label(self._items[index]))

    def action_toggle_item(self) -> None:
        index = self.query_one("#items", OptionList).highlighted
        if not self._busy and self._items and index is not None:
            self._toggle([index])

    def action_toggle_all(self) -> None:
        if not self._busy:
            self._toggle(list(range(len(self._items))))

    # Deleting

    def action_delete_items(self) -> None:
        """Deletes the selected items, or the one under the cursor if none are selected."""
        if self._busy or not self._items:
            return
        highlighted = self._highlighted()
        items = [item for item in self._items if item.name in self._selected] or ([highlighted] if highlighted else [])
        if not items:
            return
        conflict = self._find_conflict()
        if conflict is not None:
            self.notify(conflict, severity="warning", markup=False)
            return

        def on_answer(confirmed: bool | None) -> None:
            if not confirmed:
                return
            # Indexing can have finished, but not started, while the dialog was open.
            self._busy = self._deleting = True
            self._show_message("Deleting…")
            self._delete(items)

        files = [item for item in items if item.kind != "folder"]
        folder_count = len(items) - len(files)
        size = format_size(sum(item.size_bytes for item in files))
        if len(items) == 1:
            path = f"{self._folder}/{items[0].name}" if self._folder else items[0].name
            subject = f"{path}/" if folder_count else f"{path} ({size})"
        else:
            parts = [plural(folder_count, "folder")] if folder_count else []
            parts += [f"{plural(len(files), 'file')} ({size})"] if files else []
            subject = " and ".join(parts)
        dialog = ConfirmDeleteScreen(
            title="Delete selected items" if len(items) > 1 else "Delete folder" if folder_count else "Delete file",
            message=f"{'These' if len(items) > 1 else 'This'} will be deleted from "
            f"{'disk' if self._source.remote is None else 'the server'} and removed from the index:",
            subject=subject,
            warning=f"{'Folders are deleted with everything in them. ' if folder_count else ''}This cannot be undone.",
        )
        self.app.push_screen(dialog, on_answer)  # pyright: ignore[reportUnknownMemberType]

    @work(thread=True)
    def _delete(self, items: list[FolderItem]) -> None:
        """Runs in a background thread with its own connection, since large folders take a while to delete."""
        worker = cast(Worker[None], get_current_worker())

        def on_progress(done: int, name: str) -> None:
            if not worker.is_cancelled:
                self.app.call_from_thread(  # pyright: ignore[reportUnknownMemberType]
                    self._show_message, f"Deleting {done + 1:,} of {len(items):,}…\n\n{name}"
                )

        result = ItemDeletionResult()
        error = ""
        try:
            with closing(connect(self._database_path)) as connection:
                chosen = {item.name: item.kind == "folder" for item in items}
                result = delete_items(connection, self._source, self._folder, chosen, self._get_drive(), on_progress)
        except (OSError, DatabaseError) as caught:
            error = str(caught)
        if result.failed:
            name, reason = result.failed[0]
            more = f"\n… and {len(result.failed) - 1:,} more" if len(result.failed) > 1 else ""
            error = f"{name}\n{reason}{more}"
        if not worker.is_cancelled:
            self.app.call_from_thread(self._deleted, result.deleted, error)  # pyright: ignore[reportUnknownMemberType]

    def _deleted(self, deleted: list[str], error: str) -> None:
        self._busy = self._deleting = False
        if deleted:
            self.notify(deleted[0] if len(deleted) == 1 else "", title=f"Deleted {plural(len(deleted), 'item')}", markup=False)
        if error:
            self.notify(error, title="Could not delete everything", severity="error", markup=False)
        # Keeps the cursor where it was.
        gone = set(deleted)
        index = self.query_one("#items", OptionList).highlighted or 0
        following = [item.name for item in [*self._items[index:], *reversed(self._items[:index])] if item.name not in gone]
        self._open(self._folder, following[0] if following else None)

    def action_back(self) -> None:
        if self._deleting:
            self.notify("Files are still being deleted.", severity="warning")
            return
        self.dismiss(None)


class DvdScreen(ModalScreen[list[Dvd] | None]):
    """
    Lists the DVD folders of a source. Returns the ones to convert, or None when cancelled.

    Covers the whole screen, but is modal so that the app's keys do not work while it is open.
    """

    DEFAULT_CSS = """
    DvdScreen {
        background: $background;
    }

    DvdScreen #stats {
        height: auto;
        margin: 1 1 0 1;
    }

    #dvds-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #dvds {
        height: 1fr;
        border: none;
        background: transparent;
    }

    #dvds-message {
        width: 1fr;
        height: 1fr;
        content-align: center middle;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("a", "toggle_all", "All / none"),
        Binding("t", "toggle_titles", "Main title / all titles"),
        Binding("c", "convert", "Convert selected"),
    ]

    def __init__(self, source: Source) -> None:
        super().__init__()
        self._source = source
        self._dvds: list[Dvd] = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("DVDs selected", id="stat-dvds")
            yield StatCard("Playing time", id="stat-duration")
            yield StatCard("Size", id="stat-size")
        with Container(id="dvds-panel") as panel:
            panel.border_title = Text(f"◉ DVDs in {self._source.name}")
            panel.border_subtitle = "space select · a all · t main title or all titles · c convert selected"
            yield SelectionList[int](id="dvds")
            yield Static(id="dvds-message", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"DVDs in {self._source.name}"
        self._show_message("Searching for DVDs…")
        self._find_dvds()

    def _list(self) -> SelectionList[int]:
        return cast(SelectionList[int], self.query_one("#dvds", SelectionList))

    def _show_message(self, message: str) -> None:
        """Shows a message instead of the list."""
        self._list().display = False
        label = self.query_one("#dvds-message", Static)
        label.update(message)
        label.display = True

    # Searching

    @work(thread=True)
    def _find_dvds(self) -> None:
        worker = cast(Worker[None], get_current_worker())
        dvds: list[Dvd] = []
        error: OSError | None = None
        try:
            folders = find_dvd_folders(self._source)
            for number, folder in enumerate(folders, start=1):
                if worker.is_cancelled:
                    return
                self.app.call_from_thread(  # pyright: ignore[reportUnknownMemberType]
                    self._show_message, f"Reading DVD {number:,} of {len(folders):,}…\n\n{folder}"
                )
                dvds.append(read_dvd(folder))
        except OSError as caught:
            error = caught
        if not worker.is_cancelled:
            self.app.call_from_thread(self._dvds_found, dvds, error)  # pyright: ignore[reportUnknownMemberType]

    def _dvds_found(self, dvds: list[Dvd], error: OSError | None) -> None:
        if error is not None:
            self.notify(str(error), title="Could not search for DVDs", severity="error", markup=False)
            self.dismiss(None)
            return
        if not dvds:
            self._show_message("No folders with a VIDEO_TS folder found.")
            return

        self._dvds = dvds
        # DVDs with unreadable titles could be missing their film, so they have to be selected on purpose.
        self._show_dvds({index for index, dvd in enumerate(dvds) if dvd.error is None and not dvd.unreadable_titles}, 0)
        self.query_one("#dvds-message", Static).display = False
        self._list().display = True
        self._list().focus()

    def _show_dvds(self, selected: set[int], highlighted: int) -> None:
        dvd_list = self._list()
        dvd_list.clear_options()
        dvd_list.add_options([
            Selection(self._dvd_label(dvd), index, index in selected, disabled=dvd.error is not None)
            for index, dvd in enumerate(self._dvds)
        ])
        dvd_list.highlighted = highlighted
        self._update_stats()

    def _dvd_label(self, dvd: Dvd) -> Text:
        path = Path(dvd.path)
        shown = path.relative_to(self._source.path)
        folder = "" if str(shown.parent) == "." else f"{shown.parent}/"
        label = Text.assemble((folder, "dim"), (path.name, "bold"), f"  {format_size(dvd.size_bytes)}")
        if dvd.error is not None:
            label.append(f"  ✖ {dvd.error}", "italic")
            return label

        label.append(f"  {format_duration(sum(title.seconds for title in dvd.chosen_titles))}")
        left_out = len(dvd.titles) - len(dvd.chosen_titles)
        if left_out:
            label.append(f"  main title, without {plural(left_out, 'shorter title')}", "dim")
        elif len(dvd.titles) > 1:
            label.append(f"  all {len(dvd.titles)} titles", "bold")
        if dvd.unreadable_titles:
            label.append(f"  ⚠ {plural(dvd.unreadable_titles, 'unreadable title')}", "bold")
        return label

    # Selecting

    def _selected(self) -> list[Dvd]:
        return [self._dvds[index] for index in sorted(self._list().selected)]

    @on(SelectionList.SelectedChanged, "#dvds")
    def _update_stats(self) -> None:
        selected = self._selected()
        seconds = sum(title.seconds for dvd in selected for title in dvd.chosen_titles)
        self.query_one("#stat-dvds", StatCard).set_value(f"{len(selected):,} of {len(self._dvds):,}")
        self.query_one("#stat-duration", StatCard).set_value(format_duration(seconds) if seconds else "–")
        self.query_one("#stat-size", StatCard).set_value(format_size(sum(dvd.size_bytes for dvd in selected)))

    def action_toggle_all(self) -> None:
        dvd_list = self._list()
        indexes = {index for index, dvd in enumerate(self._dvds) if dvd.error is None}
        change = dvd_list.deselect if indexes <= set(dvd_list.selected) else dvd_list.select
        for index in indexes:
            change(index)

    def action_toggle_titles(self) -> None:
        highlighted = self._list().highlighted
        if highlighted is None:
            return
        dvd = self._dvds[highlighted]
        if len(dvd.titles) < 2:
            self.notify("This DVD has only one title.", severity="warning")
            return
        dvd.all_titles = not dvd.all_titles
        self._show_dvds(set(self._list().selected), highlighted)

    # Converting

    def action_convert(self) -> None:
        if not self._dvds:
            return
        selected = self._selected()
        if not selected:
            self.notify("Select at least one DVD to convert.", severity="warning")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self.dismiss(selected)

        left_out = sum(len(dvd.titles) - len(dvd.chosen_titles) for dvd in selected)
        unreadable = sum(dvd.unreadable_titles for dvd in selected)
        warning = "Each folder is only deleted after its mp4 was checked to be complete. This cannot be undone."
        if left_out:
            warning += f"\n\n{plural(left_out, 'shorter title')} (extras, trailers or episodes) will be lost. Press t on a DVD to keep all of its titles."
        if unreadable:
            warning += f"\n\n⚠ {plural(unreadable, 'title')} could not be read and will be lost."
        dialog = ConfirmDeleteScreen(
            title="Convert DVDs and delete the originals",
            message="These DVDs will be converted to mp4 and then deleted from disk:",
            subject=f"{plural(len(selected), 'DVD')}, {format_size(sum(dvd.size_bytes for dvd in selected))} in {self._source.path}",
            warning=warning,
            button="Convert",
        )
        self.app.push_screen(dialog, on_answer)  # pyright: ignore[reportUnknownMemberType]

    def action_back(self) -> None:
        self.dismiss(None)


class SearchScreen(Screen[None]):
    """Searches the text content of the files within a source while typing. Results can be shown in the file manager."""

    DEFAULT_CSS = """
    #query {
        margin: 1 2 0 2;
    }

    #results-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #results {
        height: 1fr;
        border: none;
        background: transparent;
    }

    #message {
        width: 1fr;
        height: 1fr;
        content-align: center middle;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("down", "focus_results", "Results"),
    ]

    def __init__(self, connection: Connection, source: Source) -> None:
        super().__init__()
        self._connection = connection
        self._source = source
        self._search_timer: Timer | None = None
        self._results: dict[str, File] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Input(placeholder='Search text, use "quotes" for exact phrases', id="query")
        with Container(id="results-panel") as panel:
            panel.border_title = f"⌕ Search in {self._source.name}"
            yield OptionList(id="results")
            yield Static(id="message", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"Search in {self._source.name}"
        self._search()
        self.query_one("#query", Input).focus()

    @on(Input.Changed, "#query")
    def _query_changed(self) -> None:
        # Wait for a short pause in typing instead of searching for every single letter.
        if self._search_timer is not None:
            self._search_timer.stop()
        self._search_timer = self.set_timer(0.2, self._search)

    def _search(self) -> None:
        text = self.query_one("#query", Input).value
        try:
            results = search_files(self._connection, self._source, text, MAX_SEARCH_RESULTS)
            searchable = has_text(self._connection, self._source)
        except DatabaseError as error:
            self.notify(str(error), title="Search failed", severity="error")
            return

        option_list = self.query_one("#results", OptionList)
        option_list.clear_options()
        option_list.add_options([Option(self._result_label(result), id=str(result.file.id)) for result in results])
        self._results = {str(result.file.id): result.file for result in results}
        option_list.display = bool(results)

        if not searchable:
            message = "No text has been indexed in this source yet."
        elif not text.strip():
            message = "Type to search the text of the PDFs and images in this source."
        else:
            message = "No files found."
        label = self.query_one("#message", Static)
        label.update(message)
        label.display = not results

        count = f"first {MAX_SEARCH_RESULTS} files" if len(results) == MAX_SEARCH_RESULTS else plural(len(results), "file")
        self.query_one("#results-panel", Container).border_subtitle = f"{count} · best matches first · enter show in file manager" if results else ""

    def _result_label(self, result: SearchResult) -> Text:
        path = Path(result.file.path)
        source_path = Path(self._source.path)
        shown = path.relative_to(source_path) if path.is_relative_to(source_path) else path
        folder = "" if str(shown.parent) == "." else f"{shown.parent}/"

        label = Text.assemble((folder, "dim"), (shown.name, "bold"), (f"  {format_size(result.file.size_bytes)}", "cyan"), "\n")
        for text, is_match in result.snippet:
            # Line breaks and control characters from the file would break the layout.
            clean = "".join(char if char.isprintable() else " " for char in text)
            label.append(clean, "bold yellow" if is_match else "dim")
        label.append("\n")
        return label

    @on(Input.Submitted, "#query")
    def action_focus_results(self) -> None:
        option_list = self.query_one("#results", OptionList)
        if option_list.option_count > 0:
            if option_list.highlighted is None:
                option_list.highlighted = 0
            option_list.focus()

    @on(OptionList.OptionSelected, "#results")
    def _result_selected(self, event: OptionList.OptionSelected) -> None:
        file = self._results.get(event.option_id or "")
        if file is not None:
            self._show_file(file)

    @work(thread=True)
    def _show_file(self, file: File) -> None:
        """Runs in a background thread, because starting the file manager can take a moment."""
        try:
            show_file(file, self._source)
        except OSError as error:
            self.app.call_from_thread(  # pyright: ignore[reportUnknownMemberType]
                self.notify, str(error), title="Could not show file", severity="error", markup=False
            )

    def action_back(self) -> None:
        self.dismiss(None)


class IndexProgress(Horizontal):
    """One line of the indexing panel: source name, progress bar and file counter."""

    DEFAULT_CSS = """
    IndexProgress {
        height: 1;
    }

    IndexProgress .name {
        width: 24;
        text-style: bold;
    }

    IndexProgress ProgressBar {
        width: 1fr;
    }

    IndexProgress .counter {
        width: 26;
        color: $text-muted;
        text-align: right;
    }
    """

    def __init__(self, source: Source) -> None:
        super().__init__(id=f"progress-{source.id}")
        self._source = source

    def compose(self) -> ComposeResult:
        yield Label(self._source.name, classes="name")
        # Without a total the bar pulses, which is shown while the files are still being listed.
        yield ProgressBar(total=None, show_eta=True)
        yield Label("listing files…", classes="counter")

    def set_progress(self, done: int, total: int) -> None:
        self.query_one(ProgressBar).update(total=max(total, 1), progress=done if total else 1)
        self.query_one(".counter", Label).update(f"{done:,} / {total:,} files")


@dataclass
class SourceStats:
    file_count: int = 0
    size_bytes: int = 0


class RemoteConsole(VerticalScroll):
    """Shows the commands and requests on servers. It is added below whichever screen is open."""

    DEFAULT_CSS = """
    RemoteConsole {
        dock: bottom;
        height: 14;
        padding: 0 1;
        border: round $secondary;
        border-title-color: $secondary;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
        background: $surface;
    }

    RemoteConsole > Static {
        height: auto;
    }
    """

    ICONS = {"running": ("⟳", "yellow"), "done": ("✔", "green"), "failed": ("✖", "red"), "stopped": ("■", "dim")}

    def compose(self) -> ComposeResult:
        yield Static(id="remote-log")

    def on_mount(self) -> None:
        self.border_title = "❯ Server console"
        self.border_subtitle = "F12 hide"
        self._shown: list[RemoteLogEntry] | None = None
        self._refresh_entries()
        self.set_interval(0.3, self._refresh_entries)

    def _refresh_entries(self) -> None:
        entries = remote_log.get_entries()
        if entries == self._shown:
            return
        # Only follows new entries if the user has not scrolled up to read older ones.
        follow = self._shown is None or self.scroll_y >= self.max_scroll_y - 1
        self._shown = entries
        text = Text("\n").join(self._line(entry) for entry in entries)
        self.query_one("#remote-log", Static).update(
            text if entries else Text("Nothing was run on a server since the app was started.", style="dim")
        )
        if follow:
            self.call_after_refresh(self.scroll_end, animate=False)

    def _line(self, entry: RemoteLogEntry) -> Text:
        icon, style = self.ICONS[entry.status]
        line = Text.assemble(
            (time.strftime("%H:%M:%S", time.localtime(entry.started)), "dim"), " ", (icon, style),
            (f" {entry.seconds:6.2f}s ", "dim"), (entry.server, "cyan"), " ", entry.command,
        )
        if entry.detail:
            line.append(f"  → {entry.detail}", "red" if entry.status == "failed" else "dim")
        return line


class FileManagerApp(App[None]):
    TITLE = "filemanager"
    SUB_TITLE = "Sources"

    CSS = """
    #stats {
        height: auto;
        margin: 1 1 0 1;
    }

    #sources-panel {
        height: 1fr;
        margin: 1 2;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #sources {
        height: 1fr;
        background: transparent;
    }

    #dvd-panel {
        height: auto;
        margin: 0 2 1 2;
        padding: 0 1;
        border: round $warning;
        border-title-color: $warning;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
    }

    #dvd-panel Horizontal {
        height: 1;
    }

    #dvd-name {
        width: 1fr;
        text-style: bold;
    }

    #dvd-progress {
        width: 44;
    }

    #dvd-eta {
        width: 20;
        color: $text-muted;
        text-align: right;
    }

    #progress-panel {
        height: auto;
        margin: 0 2 1 2;
        padding: 0 1;
        border: round $warning;
        border-title-color: $warning;
        border-title-style: bold;
    }

    #empty {
        width: 1fr;
        height: 1fr;
        content-align: center middle;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("a", "add_source", "Add source"),
        Binding("i", "index_source", "(Re)index"),
        Binding("d", "show_duplicates", "Duplicates"),
        Binding("c", "compare_sources", "Compare"),
        Binding("b", "browse_files", "Files"),
        Binding("t", "show_statistics", "Statistics"),
        Binding("s,slash", "search", "Search"),
        Binding("f", "show_dev_folders", "Dev folders"),
        Binding("e", "show_empty_folders", "Empty folders"),
        Binding("v", "convert_dvds", "Convert DVDs"),
        Binding("o", "toggle_ocr", "OCR on/off"),
        Binding("r", "reset_source", "Reset index"),
        Binding("x,delete", "delete_source", "Delete source"),
        Binding("comma", "settings", "Settings"),
        Binding("l", "toggle_console", "Server console"),
        # With priority it also works on the other screens, which do not pass on their keys to the app.
        Binding("f12", "toggle_console", "Server console", show=False, priority=True),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, database_path: str) -> None:
        super().__init__()
        self._database_path = database_path
        self._connection = connect(database_path)
        create_tables(self._connection)
        # Sources that are currently being indexed, with their progress as (files done, total files)
        # once the files have been listed.
        self._indexing: dict[int, tuple[int, int] | None] = {}
        self._stats: dict[int, SourceStats] = {}
        self._converter: DvdConverter | None = None
        self._converter_timer: Timer | None = None
        self._stopped = Event()
        self._is_console_shown = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Sources", id="stat-sources")
            yield StatCard("Files indexed", id="stat-files")
            yield StatCard("Total size", id="stat-size")

        with Container(id="sources-panel") as panel:
            panel.border_title = "▤ Sources"
            panel.border_subtitle = "a add · i index · d duplicates · c compare · b files · t statistics · s search · f dev folders · e empty folders · v DVDs · o OCR · r reset · x delete · , settings · l server console"
            yield DataTable[Text](id="sources", cursor_type="row", zebra_stripes=True)
            yield Static(
                Text.assemble(
                    ("No sources yet\n\n", "bold"),
                    "Press ",
                    (" a ", "bold reverse"),
                    " to add the first folder you want to index.",
                ),
                id="empty",
            )
        with Vertical(id="progress-panel") as progress:
            progress.border_title = "⟳ Indexing"
            progress.display = False
        with Vertical(id="dvd-panel") as dvd_panel:
            dvd_panel.border_title = "◉ Converting DVDs"
            dvd_panel.border_subtitle = "v stop"
            dvd_panel.display = False
            with Horizontal():
                yield Label("", id="dvd-name", markup=False)
                yield ProgressBar(total=1, show_eta=False, id="dvd-progress")
                yield Label("", id="dvd-eta")
        yield Footer()

    def on_mount(self) -> None:
        self.theme = THEME
        table = self._table()
        table.add_column("Name", key="name")
        table.add_column("Path", key="path")
        table.add_column("OCR", key="ocr")
        table.add_column(Text("Files"), key="files")
        table.add_column(Text("Size"), key="size")
        self.refresh_sources()
        self.set_interval(0.2, self._update_console)

    def on_unmount(self) -> None:
        self._stopped.set()
        if self._converter is not None:
            self._converter.stop()
        self._connection.close()

    # The console with the commands on servers

    def action_toggle_console(self) -> None:
        self._is_console_shown = not self._is_console_shown
        self._update_console()

    def _update_console(self) -> None:
        """Shows or hides the console on all screens, including ones that were opened since. Dialogs are left alone."""
        for screen in self.screen_stack:
            if not screen.is_mounted or screen.query("#dialog"):
                continue
            consoles = screen.query(RemoteConsole)
            if self._is_console_shown and not consoles:
                screen.mount(RemoteConsole())
            elif not self._is_console_shown and consoles:
                consoles.remove()

    # Loading and displaying sources

    def load_sources(self) -> list[Source]:
        return get_sources(self._connection)

    def load_stats(self) -> dict[int, SourceStats]:
        """Number and total size of the indexed files of each source."""
        stats: dict[int, SourceStats] = {}
        for file in get_files(self._connection):
            source_stats = stats.setdefault(file.source_id, SourceStats())
            source_stats.file_count += 1
            source_stats.size_bytes += file.size_bytes
        return stats

    def refresh_sources(self) -> None:
        table = self._table()
        selected = self._selected_source()
        sources = self.load_sources()
        self._stats = self.load_stats()

        table.clear()
        for source in sources:
            table.add_row(
                Text(source.name, style="bold"),
                Text(source.location, style="dim"),
                Text("on", style="green") if source.ocr_enabled and (source.remote is not None or is_ocr_installed()) else Text("off", style="dim"),
                self._file_count_cell(source),
                self._size_cell(source),
                key=str(source.id),
            )

        if selected is not None and str(selected.id) in table.rows:
            table.move_cursor(row=table.get_row_index(str(selected.id)))

        table.display = bool(sources)
        self.query_one("#empty", Static).display = not sources

        self.query_one("#stat-sources", StatCard).set_value(str(len(sources)))
        self.query_one("#stat-files", StatCard).set_value(f"{sum(s.file_count for s in self._stats.values()):,}")
        self.query_one("#stat-size", StatCard).set_value(format_size(sum(s.size_bytes for s in self._stats.values())))

    def _source_stats(self, source: Source) -> SourceStats:
        return self._stats.get(source.id, SourceStats()) if source.id is not None else SourceStats()

    def _file_count_cell(self, source: Source) -> Text:
        if source.id in self._indexing:
            progress = self._indexing[source.id]
            if progress is None or progress[1] == 0:
                return Text("⟳ indexing…", style="italic yellow")
            done, total = progress
            return Text(f"⟳ {done * 100 // total}%", style="italic yellow")
        count = self._source_stats(source).file_count
        if count == 0:
            return Text("not indexed", style="dim italic")
        return Text(f"{count:,}", style="green")

    def _size_cell(self, source: Source) -> Text:
        stats = self._source_stats(source)
        if stats.file_count == 0:
            return Text("–", style="dim")
        return Text(format_size(stats.size_bytes), style="cyan")

    # Adding a source

    def action_add_source(self) -> None:
        self.push_screen(AddSourceScreen(), self._on_source_entered)

    def _on_source_entered(self, source: Source | None) -> None:
        if source is None:
            return

        saved = add_source(self._connection, source)

        self.refresh_sources()
        self._table().move_cursor(row=self._table().get_row_index(str(saved.id)))
        self.notify("Press i to index it.", title=f"Added {saved.name}")

    # Turning OCR on or off for a source

    def action_toggle_ocr(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.remote is None and not is_ocr_installed():
            self.notify(OCR_MISSING_MESSAGE, title="OCR is not installed", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is still being indexed, try again when it is done.", severity="warning")
            return

        enabled = not source.ocr_enabled
        try:
            set_source_ocr(self._connection, source, enabled)
        except DatabaseError as error:
            self.notify(str(error), title=f"Could not change {source.name}", severity="error")
            return

        self.refresh_sources()
        files, setting = ("images", "OCR") if source.remote is None else ("PDFs and images", "Reading text")
        self.notify(
            f"Applies to newly indexed {files}. Files already in the index stay as they are.",
            title=f"{setting} {'enabled' if enabled else 'disabled'} for {source.name}",
        )

    # Resetting the index of a source

    def action_reset_source(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is still being indexed, try again when it is done.", severity="warning")
            return
        file_count = self._source_stats(source).file_count
        if file_count == 0:
            self.notify(f"{source.name} has no indexed files.", severity="warning")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._reset_source(source)

        dialog = ConfirmDeleteScreen(
            title="Reset index",
            message="All files of this source will be removed from the index:",
            subject=f"{source.name} ({plural(file_count, 'indexed file')})\n{source.location}",
            warning="The source and the files on disk are kept. Indexing it again can take a while.",
            button="Reset",
        )
        self.push_screen(dialog, on_answer)

    def _reset_source(self, source: Source) -> None:
        try:
            reset_source(self._connection, source)
        except DatabaseError as error:
            self.notify(str(error), title=f"Could not reset {source.name}", severity="error")
            return

        self.refresh_sources()
        self.notify("Press i to index it again.", title=f"Reset {source.name}")

    # Deleting a source

    def action_delete_source(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is still being indexed, try again when it is done.", severity="warning")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._delete_source(source)

        dialog = ConfirmDeleteScreen(
            title="Delete source",
            message="This source will be removed from the index:",
            subject=f"{source.name} ({plural(self._source_stats(source).file_count, 'indexed file')})\n{source.location}",
            warning="The files on disk are kept. To get the source back, add and index it again.",
        )
        self.push_screen(dialog, on_answer)

    def _delete_source(self, source: Source) -> None:
        try:
            delete_source(self._connection, source)
        except DatabaseError as error:
            self.notify(str(error), title=f"Could not delete {source.name}", severity="error")
            return

        self.refresh_sources()
        self.notify("The files on disk were kept.", title=f"Deleted {source.name}")
        forget_unused_password(source, self.load_sources())

    # Settings

    def action_settings(self) -> None:
        self.push_screen(SettingsScreen(get_ntfy_settings(self._connection)), self._on_settings_entered)

    def _on_settings_entered(self, settings: NtfySettings | None) -> None:
        if settings is None:
            return
        try:
            save_ntfy_settings(self._connection, settings)
        except DatabaseError as error:
            self.notify(str(error), title="Could not save settings", severity="error")
            return

        if settings.topic:
            message = f"Finished indexing is sent to {settings.topic} on {settings.server_url}."
        else:
            message = "Phone notifications are turned off."
        self.notify(message, title="Settings saved", markup=False)

    # (Re)indexing a source

    def action_index_source(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is already being indexed.", severity="warning")
            return
        if self._converter is not None and sources_overlap(source, self._converter.source):
            self.notify("DVDs in this folder are being converted, try again when they are done.", severity="warning")
            return

        self._indexing[source.id] = None
        self._table().update_cell(str(source.id), "files", self._file_count_cell(source))
        panel = self.query_one("#progress-panel", Vertical)
        panel.mount(IndexProgress(source))
        panel.display = True
        self.index_source(source)

    @work(thread=True)
    def index_source(self, source: Source) -> None:
        """Runs in a background thread so the UI stays responsive while indexing."""
        started = time.monotonic()
        summary: IndexSummary | None = None
        try:
            # A sqlite3 connection can only be used in the thread that created it,
            # so this thread opens its own connection instead of reusing the UI's.
            last_update = 0.0

            def on_progress(done: int, total: int) -> None:
                # Updating the UI for every single file would slow indexing down, so at most 10 times a second.
                nonlocal last_update
                now = time.monotonic()
                if done in (0, total) or now - last_update >= 0.1:
                    last_update = now
                    self.call_from_thread(self._indexing_progress, source, done, total)

            with closing(connect(self._database_path)) as connection:
                result = index_files(connection, source, on_progress, self._stopped)
                seconds = time.monotonic() - started
                # Read only now, so that changes made while indexing apply.
                settings = get_ntfy_settings(connection)
                if settings.topic:
                    summary = summarize_indexing(connection, source, result, seconds)
        except StoppedError:
            return
        except Exception as error:
            self.call_from_thread(self._indexing_finished, source, error)
        else:
            self.call_from_thread(self._indexing_finished, source, None)
            if summary is not None:
                self._send_notification(settings, source, summary)

    def _send_notification(self, settings: NtfySettings, source: Source, summary: IndexSummary) -> None:
        """Runs in the indexing thread, since the server can take a while to answer."""
        try:
            send_index_notification(settings, source, summary)
        except OSError as error:
            self.call_from_thread(
                self.notify, str(error), title="Could not send phone notification", severity="error", markup=False
            )

    def _indexing_progress(self, source: Source, done: int, total: int) -> None:
        if source.id is None or source.id not in self._indexing:
            return
        self._indexing[source.id] = (done, total)
        self._table().update_cell(str(source.id), "files", self._file_count_cell(source))
        self.query_one(f"#progress-{source.id}", IndexProgress).set_progress(done, total)

    def _indexing_finished(self, source: Source, error: Exception | None) -> None:
        if source.id is not None:
            self._indexing.pop(source.id, None)
            self.query_one(f"#progress-{source.id}", IndexProgress).remove()
        self.query_one("#progress-panel", Vertical).display = bool(self._indexing)
        self.refresh_sources()

        if error is None:
            stats = self._source_stats(source)
            self.notify(
                f"{plural(stats.file_count, 'file')}, {format_size(stats.size_bytes)}",
                title=f"Indexed {source.name}",
            )
        else:
            self.notify(str(error), title=f"Indexing {source.name} failed", severity="error", markup=False)

    # Showing duplicates

    def action_show_duplicates(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is still being indexed, try again when it is done.", severity="warning")
            return

        groups = find_file_duplicates(self._connection, source)
        if not groups:
            self.notify(f"No duplicates found in {source.name}.", title="All clean ✔")
            return

        self._open_duplicates([source], groups)

    def _open_duplicates(self, sources: list[Source], groups: list[list[File]]) -> None:
        def find_conflict() -> str | None:
            return next((conflict for conflict in map(self._find_deletion_conflict, sources) if conflict is not None), None)

        screen = DuplicatesScreen(self._database_path, self._connection, sources, groups, find_conflict)
        # Refresh the file counts once the screen is closed, since files may have been deleted there.
        self.push_screen(screen, lambda _: self.refresh_sources())

    # Showing statistics

    def action_show_statistics(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is still being indexed, try again when it is done.", severity="warning")
            return

        stats = get_file_type_stats(self._connection, source)
        if not stats:
            self.notify(f"{source.name} has no indexed files. Press i to index it.", severity="warning")
            return
        self.push_screen(StatisticsScreen(source, stats))

    # Browsing files

    def action_browse_files(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        # Refresh the file counts once the screen is closed, since files may have been deleted there.
        self.push_screen(
            FilesScreen(
                self._database_path, source, lambda: self._find_deletion_conflict(source),
                lambda folder, name: self._start_download(source, folder, name),
            ),
            lambda _: self.refresh_sources(),
        )

    def _start_download(self, source: Source, folder: str, name: str) -> None:
        self.notify(name, title="Downloading…", markup=False)
        self._download_file(source, folder, name)

    @work(thread=True)
    def _download_file(self, source: Source, folder: str, name: str) -> None:
        """Belongs to the app instead of the screen, so that it continues when the screen is closed. Ends when the app is quit."""
        try:
            target = download_file(source, folder, name, get_downloads_folder(), self._stopped)
        except StoppedError:
            return
        except OSError as error:
            text, title, severity = str(error), f"Could not download {name}", "error"
        else:
            text, title, severity = str(target), "Downloaded", "information"
        if not self._stopped.is_set():
            self.call_from_thread(self.notify, text, title=title, severity=severity, markup=False)  # pyright: ignore[reportUnknownMemberType]

    def _find_deletion_conflict(self, source: Source) -> str | None:
        """Returns why files of a source must not be deleted right now, or None if they can be."""
        # Indexing fails when files disappear, so sources that share files with this one must not be indexed either.
        for other in self.load_sources():
            if other.id in self._indexing and sources_overlap(source, other):
                return f"{other.name} is still being indexed, try again when it is done."
        if self._converter is not None and sources_overlap(source, self._converter.source):
            return "DVDs in this folder are being converted, try again when they are done."
        return None

    # Deleting development folders

    def action_show_dev_folders(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        # Indexing fails when files disappear, so sources that share files with this one must not be indexed either.
        for other in self.load_sources():
            if other.id in self._indexing and sources_overlap(source, other):
                self.notify(f"{other.name} is still being indexed, try again when it is done.", severity="warning")
                return

        # Refresh the file counts once the screen is closed, since files may have been deleted there.
        self.push_screen(DevFoldersScreen(self._database_path, source), lambda _: self.refresh_sources())

    # Deleting empty folders

    def action_show_empty_folders(self) -> None:
        source = self._selected_source()
        if source is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        conflict = self._find_deletion_conflict(source)
        if conflict is not None:
            self.notify(conflict, severity="warning", markup=False)
            return
        self.push_screen(EmptyFoldersScreen(source))

    # Converting DVDs

    def action_convert_dvds(self) -> None:
        if self._converter is not None:
            self._ask_to_stop_converting("Stop converting", self._converter.stop)
            return
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.remote is not None:
            self.notify("DVDs can only be converted if they are on this computer.", severity="warning")
            return
        if not is_handbrake_installed():
            self.notify("Install HandBrakeCLI to convert DVDs.", title="HandBrake not found", severity="error")
            return

        def on_chosen(dvds: list[Dvd] | None) -> None:
            if dvds:
                self._start_converting(source, dvds)

        self.push_screen(DvdScreen(source), on_chosen)

    def _start_converting(self, source: Source, dvds: list[Dvd]) -> None:
        # Indexing fails when files disappear, so sources that share files with this one must not be indexed meanwhile.
        for other in self.load_sources():
            if other.id in self._indexing and sources_overlap(source, other):
                self.notify(f"{other.name} is still being indexed, try again when it is done.", severity="warning")
                return
        self._converter = DvdConverter(self._database_path, source, dvds)
        self._show_conversion()
        self.query_one("#dvd-panel", Vertical).display = True
        self._run_converter(self._converter)
        self._converter_timer = self.set_interval(0.5, self._show_conversion)

    @work(thread=True)
    def _run_converter(self, converter: DvdConverter) -> None:
        # Does not touch the UI, which reads the progress with a timer instead. So quitting never has to wait for it.
        converter.run()

    def _show_conversion(self) -> None:
        converter = self._converter
        if converter is None:
            return
        if converter.is_done:
            self._conversion_finished(converter)
            return
        dvd = converter.dvds[converter.current]
        self.query_one("#dvd-name", Label).update(f"{converter.current + 1} of {len(converter.dvds)}  {Path(dvd.path).name}")
        self.query_one("#dvd-progress", ProgressBar).update(total=1, progress=converter.progress)
        eta = converter.eta_seconds
        self.query_one("#dvd-eta", Label).update("" if eta is None else f"{format_duration(eta)} left")

    def _conversion_finished(self, converter: DvdConverter) -> None:
        self._converter = None
        if self._converter_timer is not None:
            self._converter_timer.stop()
        self.query_one("#dvd-panel", Vertical).display = False
        self.refresh_sources()

        # Converting can take hours, so these stay visible until they are clicked.
        timeout = 7 * 24 * 60 * 60
        if converter.converted:
            old_bytes = sum(dvd.size_bytes for dvd in converter.converted)
            self.notify(
                f"{format_size(old_bytes)} → {format_size(converter.new_bytes)}",
                title=f"Converted {plural(len(converter.converted), 'DVD')}",
                timeout=timeout,
            )
        if converter.errors:
            self.notify(
                "\n".join(converter.errors),
                title=f"{plural(len(converter.errors), 'DVD')} had problems",
                severity="error", timeout=timeout, markup=False,
            )
        if converter.was_stopped:
            self.notify("DVDs that were not finished were kept.", title="Converting stopped")

    def _ask_to_stop_converting(self, title: str, on_confirmed: Callable[[], None]) -> None:
        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                on_confirmed()

        dialog = ConfirmDeleteScreen(
            title=title,
            message="DVDs are still being converted.",
            subject="The progress of the current DVD will be lost.",
            warning="Its folder is kept, and so are the DVDs that were not started yet.",
            button="Stop",
        )
        self.push_screen(dialog, on_answer)

    async def action_quit(self) -> None:
        if self._converter is None or isinstance(self.screen, ConfirmDeleteScreen):
            self.exit()
        else:
            self._ask_to_stop_converting("Quit", self.exit)

    # Comparing two sources

    def action_compare_sources(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is still being indexed, try again when it is done.", severity="warning")
            return
        if self._source_stats(source).file_count == 0:
            self.notify(f"{source.name} has no indexed files. Press i to index it.", severity="warning")
            return

        others = [other for other in self.load_sources() if other.id != source.id]
        if not others:
            self.notify("Add a second source to compare this one with.", severity="warning")
            return

        def on_chosen(other: Source | None) -> None:
            if other is not None:
                self._compare_sources(source, other)

        choices = [(other, self._reason_not_comparable(source, other)) for other in others]
        self.push_screen(ChooseSourceScreen(source, choices), on_chosen)

    def _reason_not_comparable(self, source: Source, other: Source) -> str | None:
        if other.id in self._indexing:
            return "being indexed"
        if self._source_stats(other).file_count == 0:
            return "not indexed"
        if sources_overlap(source, other):
            return "folders overlap"
        return None

    def _compare_sources(self, first: Source, second: Source) -> None:
        try:
            groups = find_cross_source_duplicates(self._connection, first, second)
        except (DatabaseError, ValueError) as error:
            self.notify(str(error), title="Could not compare sources", severity="error")
            return
        if not groups:
            self.notify(f"{first.name} and {second.name} have no files in common.", title="All clean ✔")
            return

        self._open_duplicates([first, second], groups)

    # Searching

    def action_search(self) -> None:
        source = self._selected_source()
        if source is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        self.push_screen(SearchScreen(self._connection, source))

    # Helpers

    def _table(self) -> DataTable[Text]:
        return cast(DataTable[Text], self.query_one("#sources", DataTable))

    def _selected_source(self) -> Source | None:
        table = self._table()
        if table.row_count == 0:
            return None

        row_key = table.ordered_rows[table.cursor_row].key
        if row_key.value is None:
            return None

        return next((source for source in self.load_sources() if str(source.id) == row_key.value), None)


def main() -> None:
    parser = ArgumentParser(prog="filemanager", description="Finds and deletes duplicate files.")
    parser.add_argument("--web", action="store_true", help="open the web app in the browser instead of the terminal app")
    add_server_arguments(parser)
    arguments = parser.parse_args()
    if change_password(arguments):
        return
    if arguments.web:
        run_server(arguments.host, arguments.port, not arguments.no_browser, arguments.domain)
    else:
        FileManagerApp(get_default_database_path()).run()


if __name__ == "__main__":
    main()
