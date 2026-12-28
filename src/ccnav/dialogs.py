"""The screens that appear on top of the list."""

from __future__ import annotations

from datetime import datetime, timezone

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static

from ccnav.claude_files import MAX_TITLE_LENGTH, clean_line
from ccnav.store import Store, TrashItem
from ccnav.view import ago, display_path

KEYS: list[tuple[str, str]] = [
    ("↑ ↓", "Move"),
    ("Enter, o", "Open the session in its directory, or go to it if it is already open"),
    ("O", "The same, in a new tab. Only inside tmux and cmux"),
    ("p", "Pin or unpin in its directory  ◆"),
    ("g", "Pin or unpin globally  ★"),
    ("r", "Rename"),
    ("d", "Move to the trash"),
    ("n", "New session in the selected directory"),
    ("c", "Copy the command that resumes the session"),
    ("Space", "Collapse or expand the directory"),
    ("z", "Collapse or expand all directories"),
    ("← →", "Collapse, expand"),
    ("/", "Search by title, first prompt or directory"),
    ("Esc", "Clear the search"),
    ("a", "Show or hide empty sessions and the ones made by scripts"),
    ("t", "Trash"),
    ("q", "Quit"),
]

HELP_NOTES: str = (
    "Open right now in another terminal:\n"
    "●  quiet    ◐  working    ▲  waiting for you\n"
    "ccnav can take you to them inside tmux and cmux.\n\n"
    "Pinned sessions keep a protected copy, so they survive Claude Code's automatic cleanup."
)


class Dialog(ModalScreen[object]):
    """A box in the middle of the screen that never outgrows the terminal."""

    DEFAULT_CSS = """
    Dialog {
        align: center middle;
        & > .box {
            width: 72;
            max-width: 100%;
            height: auto;
            max-height: 100%;
            padding: 1 2;
            background: $surface;
            border: round $primary;
            border-title-color: $text-primary;
            border-title-style: bold;
            border-subtitle-color: $text-muted;
            scrollbar-size-vertical: 1;
        }
        & Input, & Input:focus { height: 1; border: none; padding: 0 1; }
    }
    """

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def action_cancel(self) -> None:
        """Close without doing anything."""
        self.dismiss(None)

    def box(self, title: str, keys: str, only_text: bool = False) -> VerticalScroll:
        """Return the box, with its title and its keys in the border.

        A box with only text takes the focus, so the arrows scroll it.
        """
        box: VerticalScroll = VerticalScroll(classes="box", can_focus=only_text)
        box.border_title = Text(title)
        box.border_subtitle = Text(keys)
        return box


class ConfirmDialog(Dialog):
    """Ask before doing something. The result is ``True`` only on yes."""

    BINDINGS = [
        Binding("y", "accept", show=False),
        Binding("n,q", "cancel", show=False),
    ]

    def __init__(self, title: str, text: str) -> None:
        """Prepare the question."""
        super().__init__()
        self.question: str = title
        self.text: str = text

    def compose(self) -> ComposeResult:
        """Show the question."""
        with self.box(self.question, "y yes · n no", only_text=True):
            yield Static(Text(self.text))

    def action_accept(self) -> None:
        """Answer yes."""
        self.dismiss(True)


class RenameDialog(Dialog):
    """Ask for a new name. The result is the name, or ``None``."""

    def __init__(self, name: str) -> None:
        """Start from the current name."""
        super().__init__()
        self.current: str = name

    def compose(self) -> ComposeResult:
        """Show the name, ready to edit."""
        with self.box("Rename", "Enter save · Esc cancel"):
            yield Input(self.current, max_length=MAX_TITLE_LENGTH, select_on_focus=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Accept the name unless it is empty."""
        name: str = clean_line(event.value)
        if not name:
            self.notify("The name cannot be empty", severity="warning", markup=False)
            return
        self.dismiss(name)


class HelpDialog(Dialog):
    """List every key."""

    BINDINGS = [Binding("question_mark,q", "cancel", show=False)]

    def compose(self) -> ComposeResult:
        """Show the keys and what the marks mean."""
        keys: Table = Table.grid(padding=(0, 2, 0, 0))
        keys.add_column(no_wrap=True, style="bold")
        for key, label in KEYS:
            keys.add_row(key, label)
        with self.box("ccnav", "Esc close", only_text=True):
            yield Static(Group(keys, Text(f"\n{HELP_NOTES}", "dim")))


class TrashDialog(Dialog):
    """List the deleted sessions. The result tells whether any was restored."""

    DEFAULT_CSS = """
    TrashDialog {
        & > .box { width: 100; }
        & OptionList, & OptionList:focus {
            height: auto;
            background: transparent;
            border: none;
            padding: 0;
            text-wrap: nowrap;
            text-overflow: ellipsis;
        }
    }
    """

    BINDINGS = [
        Binding("d", "purge", show=False),
        Binding("t,q", "cancel", show=False),
    ]

    def __init__(self, store: Store) -> None:
        """Prepare the list."""
        super().__init__()
        self.store: Store = store
        self.items: list[TrashItem] = []
        self.restored: bool = False

    def compose(self) -> ComposeResult:
        """Show the deleted sessions."""
        with self.box("Trash", "Enter restore · d delete forever · Esc close"):
            yield Static("The trash is empty.", id="empty")
            yield OptionList(markup=False)

    def on_mount(self) -> None:
        """Fill the list."""
        self._reload()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Restore the chosen session."""
        item: TrashItem = self.items[event.option_index]
        try:
            self.store.restore(item)
        except OSError as error:
            self.notify(f"Could not restore it: {error}", severity="error", markup=False)
            return
        self.restored = True
        self.notify(f"Restored: {item.name}", markup=False)
        self._reload()

    def action_purge(self) -> None:
        """Delete the highlighted session for good, after asking."""
        index: int | None = self.query_one(OptionList).highlighted
        if index is None:
            return
        item: TrashItem = self.items[index]

        def purge(accepted: object) -> None:
            """Delete it once confirmed."""
            if accepted is not True:
                return
            try:
                self.store.purge(item)
            except OSError as error:
                self.notify(f"Could not delete it: {error}", severity="error", markup=False)
            self._reload()

        self.app.push_screen(
            ConfirmDialog("Delete forever?", f"{item.name}\n\nThis cannot be undone."), purge
        )

    def action_cancel(self) -> None:
        """Close, telling whether the list of sessions changed."""
        self.dismiss(self.restored)

    def _reload(self) -> None:
        """Read the trash again."""
        now: datetime = datetime.now(timezone.utc)
        self.items = self.store.trash_items()
        options: OptionList = self.query_one(OptionList)
        position: int = options.highlighted or 0
        options.clear_options()
        for item in self.items:
            directory: str = display_path(item.cwd) if item.cwd else item.folder
            line: Text = Text(f"{ago(item.deleted, now):<9}")
            line.append(clean_line(item.name))
            line.append(f"  {clean_line(directory)}", "dim")
            options.add_option(line)
        self.query_one("#empty").display = not self.items
        options.display = bool(self.items)
        if self.items:
            options.highlighted = min(position, len(self.items) - 1)
            options.focus()
