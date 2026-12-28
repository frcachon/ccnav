"""The ccnav screen: a list of sessions, a preview and the actions on them."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from rich.cells import cell_len
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.widget import Widget
from textual.widgets import Input, Static
from textual.worker import Worker, get_current_worker

from ccnav import claude_files, view
from ccnav.claude_files import Details, OpenSession, SeenFiles, Session
from ccnav.dialogs import ConfirmDialog, HelpDialog, RenameDialog, TrashDialog
from ccnav.session_list import SessionList, fit
from ccnav.store import Scope, Store
from ccnav.terminals import has_tabs, open_tab, show_terminal

SESSION_HINTS: list[tuple[str, str]] = [
    ("o", "open"),
    ("p", "pin"),
    ("g", "global pin"),
    ("r", "rename"),
    ("d", "delete"),
    ("O", "new tab"),
    ("n", "new"),
    ("c", "copy"),
    ("space", "collapse"),
    ("z", "all"),
    ("/", "search"),
    ("a", "hidden"),
    ("t", "trash"),
]
HEADER_HINTS: list[tuple[str, str]] = [
    ("space", "collapse"),
    ("z", "all"),
    ("n", "new"),
    ("/", "search"),
    ("a", "hidden"),
    ("t", "trash"),
]
LAST_HINTS: list[tuple[str, str]] = [("?", "help"), ("q", "quit")]
PREVIEW_DELAY: float = 0.12
REFRESH_SECONDS: float = 2.0


@dataclass(frozen=True)
class Launch:
    """What to run after ccnav closes: a session to resume, or a new one."""

    cwd: str
    session_id: str | None = None

    def arguments(self, command: str) -> list[str]:
        """Return the program to run and its options, given the saved command."""
        program, *options = shlex.split(command)
        resume: list[str] = ["--resume", self.session_id] if self.session_id else []
        return [os.path.expanduser(program), *options, *resume]


class TopBar(Widget):
    """The first line: what is being shown."""

    DEFAULT_CSS = "TopBar { height: 1; color: $text-muted; }"

    text: str = ""

    def render(self) -> Text:
        """Draw the name and the counts that fit."""
        line: Text = Text(" ccnav", "bold", no_wrap=True)
        line.append(fit(f"  {self.text}", self.size.width - 7), "not bold")
        return line


class Hints(Widget):
    """The last line: as many keys as fit, always ending in help and quit."""

    DEFAULT_CSS = "Hints { height: 1; color: $text-muted; }"

    hints: list[tuple[str, str]] = SESSION_HINTS

    def render(self) -> Text:
        """Draw the keys that fit in the current width."""
        room: int = self.size.width - 1
        last: int = sum(cell_len(f"{key} {label}  ") for key, label in LAST_HINTS)
        shown: list[tuple[str, str]] = []
        for key, label in self.hints:
            size: int = cell_len(f"{key} {label}  ")
            if size > room - last:
                break
            shown.append((key, label))
            room -= size
        line: Text = Text(" ", no_wrap=True, overflow="crop")
        for key, label in shown + LAST_HINTS:
            line.append(key, "bold")
            line.append(f" {label}  ")
        return line


class SearchInput(Input):
    """The search box. The arrows keep moving the list."""

    BINDINGS = [
        Binding("escape", "app.clear_search", show=False),
        Binding("up", "app.move(-1)", show=False),
        Binding("down", "app.move(1)", show=False),
    ]


class CcnavApp(App[Launch]):
    """Browse, pin and resume Claude Code sessions."""

    TITLE = "ccnav"
    ENABLE_COMMAND_PALETTE = False
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (100, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]

    CSS = """
    #search, #search:focus { height: 1; border: none; padding: 0 1; }
    #search { display: none; }
    #search.-visible { display: block; }
    #body { height: 1fr; layout: horizontal; }
    #preview {
        display: none;
        padding: 0 2;
        scrollbar-size-vertical: 1;
        border-left: solid $panel-lighten-1;
    }
    .-wide #preview { display: block; width: 38%; max-width: 70; }
    .-narrow.-tall #body { layout: vertical; }
    .-narrow.-tall #preview {
        display: block;
        height: 35%;
        border-left: none;
        border-top: solid $panel-lighten-1;
    }
    """

    BINDINGS = [
        Binding("enter", "choose", show=False),
        Binding("o", "open", show=False),
        Binding("O", "open(True)", show=False),
        Binding("p", "pin('directory')", show=False),
        Binding("g", "pin('global')", show=False),
        Binding("r", "rename", show=False),
        Binding("d", "delete", show=False),
        Binding("n", "new", show=False),
        Binding("c", "copy", show=False),
        Binding("space", "toggle_section", show=False),
        Binding("z", "toggle_all", show=False),
        Binding("left", "fold(True)", show=False),
        Binding("right", "fold(False)", show=False),
        Binding("slash", "search", show=False),
        Binding("escape", "clear_search", show=False),
        Binding("a", "toggle_hidden", show=False),
        Binding("t", "trash", show=False),
        Binding("question_mark", "help", show=False),
        Binding("q,ctrl+c", "quit", show=False, priority=False),
    ]

    def __init__(self, store: Store, here: str | None = None) -> None:
        """Read the sessions. ``here`` is the directory to show first."""
        super().__init__()
        self.store: Store = store
        self.here: str = here or os.getcwd()
        self.show_hidden: bool = False
        self.query_text: str = ""
        self.sessions: list[Session] = []
        self.opened: dict[str, OpenSession] = {}
        self.seen: SeenFiles = {}
        self.details: dict[str, tuple[Session, Details]] = {}
        self.reading: str | None = None
        self.previewed: str | None = None
        self._read_sessions()
        self.unprotected: int = self.store.protect_pinned(self.sessions)

    @property
    def session_list(self) -> SessionList:
        """Return the list of sessions."""
        return self.screen_stack[0].query_one(SessionList)

    def compose(self) -> ComposeResult:
        """Lay out the screen."""
        yield TopBar()
        yield SearchInput(placeholder="Search title, first prompt or directory", id="search")
        with Container(id="body"):
            yield SessionList(self.store.state)
            with VerticalScroll(id="preview", can_focus=False):
                yield Static(id="preview-text")
        yield Hints()

    def on_mount(self) -> None:
        """Start on the first session of the current directory, always expanded."""
        current: str = next(group.key for group in self._groups() if group.current)
        if current in self.store.state.collapsed:
            self._remember_fold([current], False)
        self._show_rows()
        self.session_list.select_first(current)
        self.session_list.focus()
        self.set_interval(REFRESH_SECONDS, self._look_again)
        if self.unprotected:
            self.notify(
                f"Could not update the protected copy of {self.unprotected} pinned sessions",
                severity="warning",
                markup=False,
            )

    def action_move(self, step: int) -> None:
        """Move the selection from the search box."""
        self.session_list.action_move(step)

    def action_choose(self) -> None:
        """Open the selected session, or fold the selected directory."""
        if isinstance(self.session_list.row, view.Header):
            self.action_toggle_section()
            return
        self.action_open()

    def action_open(self, in_tab: bool = False) -> None:
        """Resume the selected session here or in a new tab, or go to it if it is already open."""
        session: Session | None = self._usable_session()
        if session is None:
            return
        opened: OpenSession | None = self.opened.get(session.id)
        if opened is not None and show_terminal(opened.pid):
            self.notify("It was already open, so ccnav took you there", markup=False)
            return
        if not self._directory_exists(session.cwd):
            return
        if in_tab and not has_tabs():
            text = "New tabs only work inside tmux and cmux. Press o to open it here."
            self.notify(text, severity="warning", markup=False)
            return
        if opened is None:
            self._resume(session, in_tab)
            return

        def resume(accepted: object) -> None:
            """Open it once confirmed."""
            if accepted is True:
                self._resume(session, in_tab)

        text = f"{session.name}\n\nAnother terminal has it open (process {opened.pid})."
        title: str = "Open it in a new tab too?" if in_tab else "Open it here too?"
        self.push_screen(ConfirmDialog(title, text), resume)

    def action_new(self) -> None:
        """Close ccnav and start a session in the selected directory."""
        row: view.Row | None = self.session_list.row
        if row is None:
            return
        cwd: str | None = row.session.cwd if isinstance(row, view.SessionRow) else None
        for group in self._groups():
            if group.key == row.key:
                cwd = group.cwd
        if cwd is None:
            self.notify("Select a directory first", severity="warning", markup=False)
            return
        if self._directory_exists(cwd):
            self.exit(Launch(cwd))

    def action_pin(self, scope: Scope) -> None:
        """Pin or unpin the selected session."""
        session: Session | None = self._usable_session()
        if session is None:
            return
        pinned: bool = session.id in self.store.state.pins(scope)
        others: set[str] = self.store.state.pins("global" if scope == "directory" else "directory")
        if pinned and session.saved_copy and session.id not in others:
            self._confirm_last_unpin(session, scope)
            return
        try:
            if pinned:
                self.store.unpin(session, scope)
            else:
                self.store.pin(session, scope)
        except OSError as error:
            self._report("Could not update the protected copy", error)
        self._show_rows()

    def action_rename(self) -> None:
        """Rename the selected session."""
        session: Session | None = self._usable_session()
        if session is None or self._is_busy(session, "Use /rename there instead."):
            return

        def rename(name: object) -> None:
            """Save the new name."""
            if not isinstance(name, str) or name == session.title:
                return
            if self._is_busy(session, "Use /rename there instead."):
                return
            try:
                title: str = claude_files.rename_session(session.path, name)
                renamed: Session = replace(session, title=title)
                if self.store.state.is_pinned(session.id):
                    self.store.protect(renamed)
            except OSError as error:
                self._report("Could not rename it", error)
                return
            self.sessions = [renamed if item.id == session.id else item for item in self.sessions]
            self._show_rows()

        self.push_screen(RenameDialog(session.title or ""), rename)

    def action_delete(self) -> None:
        """Move the selected session to the trash, after asking."""
        session: Session | None = self._usable_session()
        if session is None or self._is_busy(session, "Close it before deleting it."):
            return

        def delete(accepted: object) -> None:
            """Delete it once confirmed."""
            if accepted is True and not self._is_busy(session, "Close it before deleting it."):
                self._delete(session)

        directory: str = view.display_path(session.cwd) if session.cwd else session.folder
        text: str = f"{session.name}\n{directory}\n\nYou can restore it from the trash (t)."
        self.push_screen(ConfirmDialog("Move to the trash?", text), delete)

    def action_copy(self) -> None:
        """Copy the command that resumes the selected session."""
        session: Session | None = self.session_list.session
        if session is None:
            return
        command: str = f"{self.store.state.command} --resume {session.id}"
        if not _copy_with_system_tool(command):
            self.copy_to_clipboard(command)
        self.notify(f"Copied: {command}", markup=False)

    def action_toggle_section(self) -> None:
        """Collapse or expand the section of the selected row."""
        row: view.Row | None = self.session_list.row
        if row is not None:
            self._fold([row.key], row.key not in self.store.state.collapsed)

    def action_toggle_all(self) -> None:
        """Collapse every directory, or expand them if none is expanded."""
        keys: set[str] = {group.key for group in self._groups()}
        self._fold(keys, not keys <= self.store.state.collapsed)

    def action_fold(self, collapsed: bool) -> None:
        """Collapse or expand the section of the selected row."""
        row: view.Row | None = self.session_list.row
        if row is not None and (row.key in self.store.state.collapsed) != collapsed:
            self._fold([row.key], collapsed)

    def action_search(self) -> None:
        """Show the search box."""
        search: SearchInput = self.query_one(SearchInput)
        search.add_class("-visible")
        search.focus()

    def action_clear_search(self) -> None:
        """Hide the search box and show everything again."""
        search: SearchInput = self.query_one(SearchInput)
        search.value = ""
        search.remove_class("-visible")
        self.session_list.focus()

    def action_toggle_hidden(self) -> None:
        """Show or hide empty sessions and the ones made by scripts."""
        self.show_hidden = not self.show_hidden
        self._show_rows()

    def action_trash(self) -> None:
        """Show the trash."""

        def reload(restored: object) -> None:
            """Read the sessions again if one came back."""
            if restored is True:
                self._read_sessions()
                self._show_rows()

        self.push_screen(TrashDialog(self.store), reload)

    def action_help(self) -> None:
        """Show every key."""
        self.push_screen(HelpDialog())

    @on(Input.Changed, "#search")
    def search_changed(self, event: Input.Changed) -> None:
        """Filter the list while typing."""
        if event.value == self.query_text:
            return
        self.query_text = event.value
        self._show_rows()
        if self.query_text.strip():
            self.session_list.select_first()

    @on(Input.Submitted, "#search")
    def search_submitted(self) -> None:
        """Go to the results, keeping the search."""
        if not self.query_text.strip():
            self.action_clear_search()
        self.session_list.focus()

    @on(SessionList.Moved)
    def selection_moved(self) -> None:
        """Update the preview and the keys."""
        hints: Hints = self.query_one(Hints)
        hints.hints = HEADER_HINTS if self.session_list.session is None else SESSION_HINTS
        hints.refresh()
        self._show_preview()

    @on(SessionList.Chosen)
    def selection_chosen(self) -> None:
        """Open what was double clicked."""
        self.action_choose()

    def _read_sessions(self) -> None:
        """Read the sessions that changed and which ones are open."""
        self.sessions = claude_files.list_sessions(self.seen)
        self.sessions += self.store.saved_copies(session.id for session in self.sessions)
        self.opened = claude_files.open_sessions()

    def _look_again(self) -> None:
        """Show what changed on disk. Nothing moves while a dialog is open."""
        if len(self.screen_stack) > 1:
            return
        sessions: list[Session] = self.sessions
        opened: dict[str, OpenSession] = self.opened
        self._read_sessions()
        closed: set[str] = opened.keys() - self.opened.keys()
        self.store.protect_pinned(item for item in self.sessions if item.id in closed)
        if self.sessions == sessions and self.opened == opened:
            self.session_list.refresh()
            self._show_preview()
            return
        self._show_rows(keep_view=True)

    def _visible(self) -> list[Session]:
        """Return the sessions to show, before searching."""
        if self.show_hidden:
            return self.sessions
        return [item for item in self.sessions if not view.is_hidden(item, self.store.state)]

    def _groups(self) -> list[view.Group]:
        """Return the directories to show, before searching."""
        return view.group_sessions(self._visible(), self.store.state, self.here)

    def _show_rows(self, keep_view: bool = False) -> None:
        """Rebuild the list, and scroll to the selection unless told to keep the view."""
        visible: list[Session] = self._visible()
        rows: list[view.Row] = view.build_rows(
            visible, self.store.state, self.here, self.query_text
        )
        if keep_view:
            self.session_list.update_rows(rows, self.store.state, self.opened)
        else:
            self.session_list.set_rows(rows, self.store.state, self.opened)
        folders: int = len({session.folder for session in visible})
        parts: list[str] = [_count(len(visible), "session"), _count(folders, "directory")]
        if hidden := len(self.sessions) - len(visible):
            parts.append(f"{hidden} hidden")
        bar: TopBar = self.query_one(TopBar)
        bar.text = " · ".join(parts)
        bar.refresh()

    def _show_preview(self) -> None:
        """Show what is known about the selected row, and read the rest."""
        session: Session | None = self.session_list.session
        text: Static = self.query_one("#preview-text", Static)
        shown: str | None = session.id if session else None
        if shown != self.previewed:
            self.previewed = shown
            self.query_one("#preview").scroll_home(animate=False)
        if session is None:
            text.update(self._describe_section())
            return
        known: tuple[Session, Details] | None = self.details.get(session.id)
        text.update(_describe(session, known[1] if known else None, self.opened.get(session.id)))
        if known is None or known[0] != session:
            self.set_timer(PREVIEW_DELAY, lambda: self._read_details_of(session))

    def _describe_section(self) -> Text:
        """Describe the selected section."""
        row: view.Row | None = self.session_list.row
        if not isinstance(row, view.Header):
            return Text()
        text: Text = Text().append(f"{row.label}\n", "bold")
        text.append(_count(row.count, "session"), "dim")
        return text

    def _read_details_of(self, session: Session) -> None:
        """Read a transcript if its session is still selected and nobody is reading it."""
        if not self.is_running or self.session_list.session != session:
            return
        if self.reading != session.id:
            self.reading = session.id
            self._read_details(session)

    @work(thread=True, exclusive=True, group="details")
    def _read_details(self, session: Session) -> None:
        """Read a whole transcript without stopping the interface."""
        worker: Worker[object] = get_current_worker()
        details: Details = claude_files.read_details(session.path)
        if not worker.is_cancelled:
            self.call_from_thread(self._details_ready, session, details)

    def _details_ready(self, session: Session, details: Details) -> None:
        """Remember the details and show them if they are still relevant."""
        self.reading = None
        self.details[session.id] = (session, details)
        if self.session_list.session is not None and self.session_list.session.id == session.id:
            self._show_preview()

    def _fold(self, keys: set[str] | list[str], collapsed: bool) -> None:
        """Collapse or expand sections, leaving the selection somewhere visible."""
        if self.query_text.strip():
            self.notify("Clear the search to collapse directories", markup=False)
            return
        row: view.Row | None = self.session_list.row
        self._remember_fold(keys, collapsed)
        self._show_rows()
        if row is not None and collapsed and row.key in keys:
            self.session_list.select(row.key)

    def _remember_fold(self, keys: set[str] | list[str], collapsed: bool) -> None:
        """Save which sections are collapsed."""
        try:
            self.store.set_collapsed(keys, collapsed)
        except OSError as error:
            self._report("Could not save that", error)

    def _usable_session(self) -> Session | None:
        """Return the selected session after checking it is still there."""
        session: Session | None = self.session_list.session
        if session is None:
            return None
        self.opened = claude_files.open_sessions()
        if session.path.is_file():
            return session
        self.notify("That session is no longer there", severity="warning", markup=False)
        self._read_sessions()
        self._show_rows()
        return None

    def _is_busy(self, session: Session, advice: str) -> bool:
        """Tell whether a session is open elsewhere, and say so."""
        self.opened = claude_files.open_sessions()
        opened: OpenSession | None = self.opened.get(session.id)
        if opened is None:
            return False
        self.notify(
            f"It is open in another terminal (process {opened.pid}). {advice}",
            severity="warning",
            markup=False,
        )
        return True

    def _directory_exists(self, cwd: str | None) -> bool:
        """Tell whether a directory can be entered, and say so if not."""
        if cwd is not None and Path(cwd).is_dir():
            return True
        place: str = view.display_path(cwd) if cwd else "Its directory"
        self.notify(f"{place} no longer exists", severity="error", markup=False)
        return False

    def _resume(self, session: Session, in_tab: bool) -> None:
        """Resume a session, restoring it first if needed."""
        if session.saved_copy:
            try:
                self.store.restore_copy(session)
            except OSError as error:
                self._report("Could not restore the saved copy", error)
                return
        request: Launch = Launch(session.cwd or self.here, session.id)
        if in_tab:
            self._launch_in_tab(request)
            return
        self.exit(request)

    def _launch_in_tab(self, request: Launch) -> None:
        """Run Claude Code in a new tab, leaving ccnav open."""
        command: str = self.store.state.command
        try:
            arguments: list[str] = request.arguments(command)
        except ValueError:
            arguments = []
        if not arguments or shutil.which(arguments[0]) is None:
            self.notify(f"Could not run '{command}'", severity="error", markup=False)
        elif open_tab(request.cwd, arguments):
            self.notify("Opened in a new tab", markup=False)
        else:
            self.notify("Could not open a new tab", severity="error", markup=False)

    def _delete(self, session: Session) -> None:
        """Move a session to the trash."""
        try:
            self.store.delete(session)
        except OSError as error:
            self._report("Could not delete it", error)
            return
        self.sessions = [item for item in self.sessions if item.id != session.id]
        self._show_rows()
        self.notify("Moved to the trash. Press t to see it.", markup=False)

    def _confirm_last_unpin(self, session: Session, scope: Scope) -> None:
        """Ask before unpinning a session that only exists as a protected copy."""

        def unpin(accepted: object) -> None:
            """Move the copy to the trash once confirmed."""
            if accepted is not True:
                return
            try:
                self.store.unpin(session, scope)
            except OSError as error:
                self._report("Could not unpin it", error)
                return
            self.sessions = [item for item in self.sessions if item.id != session.id]
            self._show_rows()

        text: str = (
            f"{session.name}\n\nClaude Code already removed the original, so the protected copy "
            "is the only one left. It will go to the trash."
        )
        self.push_screen(ConfirmDialog("Unpin the last copy?", text), unpin)

    def _report(self, problem: str, error: OSError) -> None:
        """Show an error without closing ccnav."""
        self.notify(f"{problem}: {error}", severity="error", markup=False)


def _count(number: int, noun: str) -> str:
    """Return a number with its noun in singular or plural."""
    if number == 1:
        return f"1 {noun}"
    return f"{number} {noun[:-1]}ies" if noun.endswith("y") else f"{number} {noun}s"


def _describe(session: Session, details: Details | None, opened: OpenSession | None) -> Text:
    """Describe a session for the preview."""
    now: datetime = datetime.now(timezone.utc)
    text: Text = Text().append(f"{session.name}\n", "bold")
    if session.cwd:
        text.append(f"{view.display_path(session.cwd)}\n", "dim")
    text.append("\n")
    facts: list[tuple[str, str | None]] = [
        ("branch", session.branch),
        ("messages", str(details.messages) if details else "…"),
        ("created", f"{session.created.astimezone():%b %d %Y, %H:%M}" if session.created else None),
        ("last", view.ago(session.updated, now)),
        ("open", _describe_open(opened) if opened else None),
        ("copy", "only the protected copy is left" if session.saved_copy else None),
    ]
    for label, value in facts:
        if value:
            text.append(f"{label:<10}", "dim")
            text.append(f"{value}\n")
    first: str | None = details.first_prompt if details else session.prompt
    last: str | None = details.last_prompt if details else None
    for label, prompt in (("First prompt", first), ("Last prompt", last)):
        if prompt and not (label == "Last prompt" and prompt == first):
            text.append(f"\n{label}\n", "bold")
            text.append(f"{prompt}\n")
    return text


def _describe_open(opened: OpenSession) -> str:
    """Describe what an open session is doing."""
    doing: str = "quiet"
    if opened.is_working:
        doing = "working"
    elif opened.is_waiting:
        doing = "waiting for you"
    return f"{doing}, in process {opened.pid}"


def _copy_with_system_tool(text: str) -> bool:
    """Copy a text with the system's clipboard tool, if there is one that works."""
    for command in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(command[0]) is None:
            continue
        try:
            subprocess.run(
                command,
                input=text.encode(),
                check=True,
                timeout=2,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        return True
    return False
