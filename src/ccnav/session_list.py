"""The scrolling list of sessions, drawn line by line to fit any width."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone

from rich.cells import cell_len, set_cell_size
from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.geometry import Region, Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip

from ccnav.claude_files import OpenSession, Session
from ccnav.store import State
from ccnav.view import PINNED, Header, Note, Row, SessionRow, ago, display_path

MARKS_WIDTH: int = 4
DATE_WIDTH: int = 9
SHORT_DATE_WIDTH: int = 40
DIRECTORY_WIDTH: int = 56


def fit(text: str, width: int) -> str:
    """Cut a text to a number of cells, ending in an ellipsis."""
    if cell_len(text) <= width:
        return text
    return "" if width < 1 else set_cell_size(text, width - 1).rstrip() + "…"


def fit_path(path: str, width: int) -> str:
    """Cut a path to a number of cells, keeping its end."""
    if cell_len(path) <= width:
        return path
    if width < 1:
        return ""
    start: int = len(path)
    while start > 0 and cell_len(path[start - 1 :]) < width:
        start -= 1
    return f"…{path[start:]}"


class SessionList(ScrollView, can_focus=True):
    """Show the rows and keep track of the selected one."""

    BINDINGS = [
        Binding("up", "move(-1)", show=False),
        Binding("down", "move(1)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
        Binding("home", "edge(1)", show=False),
        Binding("end", "edge(-1)", show=False),
    ]

    COMPONENT_CLASSES = {
        "list--cursor",
        "list--dim",
        "list--header",
        "list--current",
        "list--pin",
        "list--open",
        "list--working",
        "list--waiting",
    }

    DEFAULT_CSS = """
    SessionList {
        height: 1fr;
        width: 1fr;
        scrollbar-size-vertical: 1;
        overflow-x: hidden;
        & > .list--cursor { background: $primary 25%; }
        &:focus > .list--cursor { background: $primary 45%; }
        & > .list--dim { color: $foreground 60%; }
        & > .list--header { color: $text-primary; text-style: bold; }
        & > .list--current { color: $text-success; text-style: bold; }
        & > .list--pin { color: $text-warning; }
        & > .list--open { color: $text-success; }
        & > .list--working { color: $text-primary; }
        & > .list--waiting { color: $text-error; }
    }
    """

    class Moved(Message):
        """The selected row changed."""

    class Chosen(Message):
        """The selected row was double clicked."""

    def __init__(self, state: State) -> None:
        """Create an empty list."""
        super().__init__(id="sessions")
        self.rows: list[Row] = []
        self.index: int = 0
        self.state: State = state
        self.opened: Mapping[str, OpenSession] = {}

    @property
    def row(self) -> Row | None:
        """Return the selected row."""
        return self.rows[self.index] if self.index < len(self.rows) else None

    @property
    def session(self) -> Session | None:
        """Return the selected session, if a session is selected."""
        return self.row.session if isinstance(self.row, SessionRow) else None

    def update_rows(self, rows: list[Row], state: State, opened: Mapping[str, OpenSession]) -> None:
        """Replace the rows without scrolling back to a selection that was out of sight."""
        top: int = self.scroll_offset.y
        in_sight: bool = 0 <= self.index - top < self.scrollable_content_region.height
        self.set_rows(rows, state, opened)
        if not in_sight:
            self.scroll_to(y=top, animate=False, force=True, immediate=True)

    def set_rows(self, rows: list[Row], state: State, opened: Mapping[str, OpenSession]) -> None:
        """Replace the rows, keeping the selection on the same row or near it."""
        previous: Row | None = self.row
        self.rows = rows
        self.state = state
        self.opened = opened
        self._fit_to_rows()
        if isinstance(previous, SessionRow) and self.select(previous.key, previous.session.id):
            return
        if isinstance(previous, Header) and self.select(previous.key):
            return
        self._go_to(self._nearest(min(self.index, len(rows) - 1), previous))

    def select(self, key: str, session_id: str | None = None) -> bool:
        """Select a session of a section, or its header, if it is in the list."""
        for index, row in enumerate(self.rows):
            if row.key != key or isinstance(row, Note):
                continue
            if (row.session.id if isinstance(row, SessionRow) else None) == session_id:
                self._go_to(index)
                return True
        return False

    def select_first(self, key: str | None = None) -> None:
        """Select the first session of a section, or of the whole list."""
        for row in self.rows:
            if isinstance(row, SessionRow) and key in (None, row.key):
                self.select(row.key, row.session.id)
                return
        if key is not None:
            self.select(key)

    def action_move(self, step: int) -> None:
        """Move the selection one row, skipping the ones that cannot be selected."""
        self._go_to(self._seek(self.index + step, step, self.index))

    def action_page(self, direction: int) -> None:
        """Move the selection one screen."""
        distance: int = max(1, self.scrollable_content_region.height - 1)
        target: int = max(0, min(len(self.rows) - 1, self.index + direction * distance))
        back: int = self._seek(target, -direction, self.index)
        self._go_to(self._seek(target, direction, back))

    def action_edge(self, direction: int) -> None:
        """Move the selection to the start or the end of the list."""
        self._go_to(self._seek(0 if direction > 0 else len(self.rows) - 1, direction, self.index))

    def on_click(self, event: events.Click) -> None:
        """Select the clicked row. A double click opens it."""
        index: int = event.y + self.scroll_offset.y
        if not 0 <= index < len(self.rows) or isinstance(self.rows[index], Note):
            return
        self._go_to(index)
        if event.chain == 2:
            self.post_message(self.Chosen())

    def on_resize(self) -> None:
        """Keep the selected row visible after the terminal changes size."""
        self._fit_to_rows()
        self._reveal()

    def render_line(self, y: int) -> Strip:
        """Draw one line of the visible part."""
        index: int = y + self.scroll_offset.y
        width: int = self.scrollable_content_region.width
        if index >= len(self.rows):
            return Strip.blank(width, self.rich_style)
        base: Style = self.rich_style
        if index == self.index:
            base += self.get_component_rich_style("list--cursor")
        text: Text = self._draw(self.rows[index], width)
        text.truncate(width, pad=True)
        text.end = ""
        return Strip(text.render(self.app.console), width).apply_style(base)

    def _draw(self, row: Row, width: int) -> Text:
        """Draw a row in the given width."""
        if isinstance(row, SessionRow):
            return self._draw_session(row, width)
        if isinstance(row, Note):
            return Text(f"    {fit(row.text, width - 4)}" if row.text else "", self._style("dim"))
        arrow: str = "▸" if row.collapsed else "▾"
        count: str = f"  {row.count}"
        suffix: str = "  (current)" if row.current and width >= SHORT_DATE_WIDTH else ""
        room: int = width - 3 - len(count) - len(suffix)
        text: Text = Text(f" {arrow} ", self._style("dim"))
        if row.key == PINNED:
            text.append(fit(row.label, room), self._style("pin") + Style(bold=True))
        else:
            style: str = "current" if row.current else "header"
            text.append(fit_path(row.label, room), self._style(style))
        text.append(suffix + count, self._style("dim"))
        return text

    def _draw_session(self, row: SessionRow, width: int) -> Text:
        """Draw a session: marks, name, directory if it helps, and date."""
        session: Session = row.session
        date: str = ago(session.updated, datetime.now(timezone.utc))
        if width < SHORT_DATE_WIDTH:
            date = date.removesuffix(" ago")
        date_width: int = DATE_WIDTH if width >= SHORT_DATE_WIDTH else len(date) + 1
        directory: str = ""
        if row.key == PINNED and session.cwd and width >= DIRECTORY_WIDTH:
            directory = fit_path(display_path(session.cwd), width // 3)
        room: int = width - MARKS_WIDTH - date_width - 1
        if directory:
            room -= width // 3 + 2
        tag: str = self._tag(session)
        name: str = fit(session.name, room - cell_len(tag))
        text: Text = self._marks(session)
        text.append(name, self._style("dim") if session.is_empty else None)
        text.append(tag, self._style("dim"))
        text.append(" " * max(0, room - cell_len(name) - cell_len(tag)))
        if directory:
            text.append(f"  {set_cell_size(directory, width // 3)}", self._style("dim"))
        text.append(f"{date:>{date_width}} ", self._style("dim"))
        return text

    def _marks(self, session: Session) -> Text:
        """Draw the marks of a session in a column of fixed width."""
        text: Text = Text()
        opened: OpenSession | None = self.opened.get(session.id)
        working: bool = opened is not None and opened.is_working
        waiting: bool = opened is not None and opened.is_waiting
        for shown, mark, style in (
            (working, "◐", "working"),
            (waiting, "▲", "waiting"),
            (opened is not None and not working and not waiting, "●", "open"),
            (session.id in self.state.directory_pins, "◆", "pin"),
            (session.id in self.state.global_pins, "★", "pin"),
        ):
            if shown:
                text.append(mark, self._style(style))
        marks: Text = Text(" " * (MARKS_WIDTH - 1 - text.cell_len))
        return marks.append_text(text).append(" ")

    def _tag(self, session: Session) -> str:
        """Return a remark about where a session comes from."""
        if session.saved_copy:
            return "  (saved copy)"
        return "  (script)" if session.is_from_program else ""

    def _style(self, name: str) -> Style:
        """Return the color of a part of the list, without its background."""
        style: Style = self.get_component_rich_style(f"list--{name}")
        return Style(color=style.color, bold=style.bold)

    def _seek(self, start: int, step: int, default: int) -> int:
        """Return the first selectable row from a position, in a direction."""
        index: int = start
        while 0 <= index < len(self.rows):
            if not isinstance(self.rows[index], Note):
                return index
            index += step
        return default

    def _nearest(self, index: int, previous: Row | None) -> int:
        """Return the row that best replaces one that is gone, in its section if possible."""
        options: list[int] = [
            position for position, row in enumerate(self.rows) if not isinstance(row, Note)
        ]
        same: list[int] = [
            position
            for position in options
            if previous is not None and self.rows[position].key == previous.key
        ]
        return min(same or options, key=lambda position: abs(position - index), default=0)

    def _go_to(self, index: int) -> None:
        """Select a row, show it, and tell the app."""
        self.index = index
        self._reveal()
        self.refresh()
        self.post_message(self.Moved())

    def _reveal(self) -> None:
        """Scroll as little as possible to show the selected row, with its header if it is next."""
        height: int = self.scrollable_content_region.height
        if height < 1 or not self.rows:
            return
        top: int = self.index
        if top > 0 and isinstance(self.row, SessionRow) and isinstance(self.rows[top - 1], Header):
            top -= 1
        if top > 0 and isinstance(self.rows[top - 1], Note):
            top -= 1
        top = max(top, self.index - height + 1)
        self.scroll_to_region(
            Region(0, top, 1, self.index - top + 1), animate=False, force=True, immediate=True
        )

    def _fit_to_rows(self) -> None:
        """Tell the scrollbar how many rows there are."""
        self.virtual_size = Size(0, len(self.rows))
