from contextlib import closing
import time
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection, Error as DatabaseError, connect
from typing import cast

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import Button, Checkbox, DataTable, Footer, Header, Input, Label, OptionList, ProgressBar, Static, Tree
from textual.widgets.option_list import Option
from textual_fspicker import SelectDirectory

from filemanager.crawler import index_files
from filemanager.database import add_source, create_tables, delete_source, get_files, get_sources, has_text, reset_source, search_files, set_source_ocr
from filemanager.entities import File, SearchResult, Source
from filemanager.tasks import find_file_duplicates, remove_file, show_in_file_manager


THEME = "tokyo-night"

MAX_SEARCH_RESULTS = 100


def format_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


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

    .field-label {
        text-style: bold;
        margin-top: 1;
    }

    #ocr {
        margin-top: 1;
    }

    #error {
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

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = "✚ Add source"
            yield Label("A source is a folder whose files get indexed.", id="dialog-hint")
            yield Label("Name", classes="field-label")
            yield Input(placeholder="e.g. Local Downloads Folder", id="name")
            yield Label("Path", classes="field-label")
            with Horizontal(id="path-row"):
                yield Input(placeholder="e.g. ~/Downloads", id="path")
                yield Button("Browse…", id="browse")
            yield Checkbox("Read text in images (OCR), makes indexing slower", value=True, id="ocr")
            yield Label("", id="error")
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Add source", variant="primary", id="add")

    @on(Button.Pressed, "#add")
    @on(Input.Submitted)
    def submit(self) -> None:
        name = self.query_one("#name", Input).value.strip()
        raw_path = self.query_one("#path", Input).value.strip()
        error = self.query_one("#error", Label)

        if not name:
            error.update("✖ Please enter a name.")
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

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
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
        text-style: bold;
        margin: 1 0;
    }

    #warning {
        color: $text-muted;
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

    def __init__(self, title: str, message: str, subject: str, warning: str, button: str = "Delete") -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._subject = subject
        self._warning = warning
        self._button = button

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = f"🗑 {self._title}"
            yield Label(self._message)
            yield Label(self._subject, id="subject", markup=False)
            yield Label(self._warning, id="warning")
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button(self._button, variant="error", id="delete")

    def on_mount(self) -> None:
        # Focus Cancel so pressing enter by accident does not delete anything.
        self.query_one("#cancel", Button).focus()

    @on(Button.Pressed, "#delete")
    def action_confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(False)


class DuplicatesScreen(Screen[None]):
    """Lists the groups of duplicated files within a source and allows deleting single copies."""

    DEFAULT_CSS = """
    #stats {
        height: auto;
        margin: 1 1 0 1;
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
        Binding("delete,x", "delete_file", "Delete file"),
    ]

    def __init__(self, connection: Connection, source: Source, groups: list[list[File]]) -> None:
        super().__init__()
        self._connection = connection
        self._source = source
        self._groups = groups

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Groups", id="stat-groups")
            yield StatCard("Duplicate files", id="stat-files")
            yield StatCard("Could be freed", id="stat-wasted")

        with Container(id="duplicates-panel") as panel:
            panel.border_title = f"⧉ Duplicates in {self._source.name}"
            panel.border_subtitle = "biggest savings first · x delete file"

            tree = Tree[File | None]("Duplicates", id="duplicates")
            tree.show_root = False
            tree.guide_depth = 3
            yield tree
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"Duplicates in {self._source.name}"
        self._rebuild()

    def _tree(self) -> Tree[File | None]:
        return cast(Tree[File | None], self.query_one("#duplicates", Tree))

    def _rebuild(self) -> None:
        """Redraws the tree and the stat cards from self._groups, keeping the cursor at about the same line."""
        self._groups = sorted(
            (group for group in self._groups if len(group) > 1),
            key=lambda group: group[0].size_bytes * (len(group) - 1),
            reverse=True,
        )

        tree = self._tree()
        cursor_line = tree.cursor_line
        tree.clear()
        source_path = Path(self._source.path)

        for group in self._groups:
            size = group[0].size_bytes
            label = Text.assemble(
                ("● ", "bold magenta"),
                (f"{len(group)} copies", "bold"),
                ("  ·  ", "dim"),
                (f"{format_size(size)} each", "cyan"),
                ("  ·  ", "dim"),
                (f"{format_size(size * (len(group) - 1))} wasted", "yellow"),
            )
            node = tree.root.add(label, expand=True)

            for file in group:
                path = Path(file.path)
                shown = path.relative_to(source_path) if path.is_relative_to(source_path) else path
                folder = "" if str(shown.parent) == "." else f"{shown.parent}/"
                node.add_leaf(Text.assemble((folder, "dim"), (shown.name, "bold")), data=file)

        if cursor_line >= 0:
            self.call_after_refresh(lambda: setattr(tree, "cursor_line", min(cursor_line, tree.last_line)))

        wasted = sum(group[0].size_bytes * (len(group) - 1) for group in self._groups)
        self.query_one("#stat-groups", StatCard).set_value(str(len(self._groups)))
        self.query_one("#stat-files", StatCard).set_value(str(sum(len(group) for group in self._groups)))
        self.query_one("#stat-wasted", StatCard).set_value(format_size(wasted))

    def action_back(self) -> None:
        self.dismiss(None)

    def action_delete_file(self) -> None:
        node = self._tree().cursor_node
        file = node.data if node is not None else None
        if file is None:
            self.notify("Select a file (not a group) to delete it.", severity="warning")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._delete(file)

        dialog = ConfirmDeleteScreen(
            title="Delete file",
            message="This file will be deleted from disk and removed from the index:",
            subject=f"{file.path} ({format_size(file.size_bytes)})",
            warning="This cannot be undone.",
        )
        self.app.push_screen(dialog, on_answer)  # pyright: ignore[reportUnknownMemberType]

    def _delete(self, file: File) -> None:
        try:
            remove_file(self._connection, file)
        except OSError as error:
            self.notify(str(error), title="Could not delete file", severity="error")
            return

        self._groups = [[other for other in group if other.id != file.id] for group in self._groups]
        self._rebuild()
        self.notify(f"Freed {format_size(file.size_bytes)}", title=f"Deleted {Path(file.path).name}")

        if not self._groups:
            self.notify(f"No duplicates left in {self._source.name}.", title="All clean ✔")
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
            self._show_file(Path(file.path))

    @work(thread=True)
    def _show_file(self, path: Path) -> None:
        """Runs in a background thread, because starting the file manager can take a moment."""
        try:
            show_in_file_manager(path)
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
        Binding("s,slash", "search", "Search"),
        Binding("o", "toggle_ocr", "OCR on/off"),
        Binding("r", "reset_source", "Reset index"),
        Binding("x,delete", "delete_source", "Delete source"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, database_path: str = "database.db") -> None:
        super().__init__()
        self._database_path = database_path
        self._connection = connect(database_path)
        create_tables(self._connection)
        # Sources that are currently being indexed, with their progress as (files done, total files)
        # once the files have been listed.
        self._indexing: dict[int, tuple[int, int] | None] = {}
        self._stats: dict[int, SourceStats] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="stats"):
            yield StatCard("Sources", id="stat-sources")
            yield StatCard("Files indexed", id="stat-files")
            yield StatCard("Total size", id="stat-size")

        with Container(id="sources-panel") as panel:
            panel.border_title = "▤ Sources"
            panel.border_subtitle = "a add · i index · d duplicates · s search · o OCR · r reset · x delete"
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

    def on_unmount(self) -> None:
        self._connection.close()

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
                Text(source.path, style="dim"),
                Text("on", style="green") if source.ocr_enabled else Text("off", style="dim"),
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
        self.notify(
            "Applies to newly indexed images. Files already in the index stay as they are.",
            title=f"OCR {'enabled' if enabled else 'disabled'} for {source.name}",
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
            subject=f"{source.name} ({plural(file_count, 'indexed file')})\n{source.path}",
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
            subject=f"{source.name} ({plural(self._source_stats(source).file_count, 'indexed file')})\n{source.path}",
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

    # (Re)indexing a source

    def action_index_source(self) -> None:
        source = self._selected_source()
        if source is None or source.id is None:
            self.notify("Add or select a source first.", severity="warning")
            return
        if source.id in self._indexing:
            self.notify(f"{source.name} is already being indexed.", severity="warning")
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
                index_files(connection, source, on_progress)
        except Exception as error:
            self.call_from_thread(self._indexing_finished, source, error)
        else:
            self.call_from_thread(self._indexing_finished, source, None)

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
            self.notify(str(error), title=f"Indexing {source.name} failed", severity="error")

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

        # Refresh the file counts once the screen is closed, since files may have been deleted there.
        self.push_screen(DuplicatesScreen(self._connection, source, groups), lambda _: self.refresh_sources())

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
    FileManagerApp().run()


if __name__ == "__main__":
    main()
