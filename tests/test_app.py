"""Tests that use the interface the way a person does."""

import json
import os
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import MakeSession, open_in_terminal, transcript
from textual.pilot import Pilot
from textual.widgets import Input, OptionList, Static

from ccnav import app as app_module
from ccnav import claude_files, view
from ccnav.app import CcnavApp, Hints, Launch
from ccnav.dialogs import ConfirmDialog, HelpDialog, RenameDialog, TrashDialog
from ccnav.store import Store

StartApp = Callable[..., CcnavApp]


@pytest.fixture
def start(home: Path) -> StartApp:
    """Return a function that creates the app in a directory."""

    def create(directory: str = "here") -> CcnavApp:
        """Create the app as if it had been run in the directory."""
        (home / directory).mkdir(exist_ok=True)
        return CcnavApp(Store(), str(home / directory))

    return create


def selected(app: CcnavApp) -> str:
    """Return the name of the selected row."""
    row: view.Row | None = app.session_list.row
    if isinstance(row, view.SessionRow):
        return row.session.name
    return row.label if isinstance(row, view.Header) else ""


def names(app: CcnavApp) -> list[str]:
    """Return the names of the listed sessions."""
    return [row.session.name for row in app.session_list.rows if isinstance(row, view.SessionRow)]


def messages(app: CcnavApp) -> str:
    """Return every message shown so far."""
    return "\n".join(item.message for item in app._notifications)


def screen_text(app: CcnavApp) -> str:
    """Return what can be read on the screen."""
    strips = app.screen._compositor.render_strips()
    return "\n".join(strip.text for strip in strips)


async def press(pilot: Pilot, *keys: str) -> None:
    """Press keys one at a time, letting the interface react."""
    for key in keys:
        await pilot.press(key)
        await pilot.pause()


async def test_starts_in_the_current_directory(start: StartApp, make_session: MakeSession) -> None:
    """The first session of the current directory is selected, below the pins."""
    session_id: str = make_session("other", "pinned one")
    make_session("here", "mine", hours=5)
    Store().pin(claude_files.list_sessions()[0], "global")
    Store().pin(
        next(item for item in claude_files.list_sessions() if item.id == session_id), "global"
    )
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert selected(app) == "mine"
        assert app.session_list.row.key != view.PINNED


async def test_moving(start: StartApp, make_session: MakeSession) -> None:
    """The arrows go through sessions and titles, and stop at the ends."""
    make_session("here", "a", hours=1)
    make_session("here", "b", hours=2)
    make_session("other", "c", hours=3)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        seen: list[str] = [selected(app)]
        for _ in range(4):
            await press(pilot, "down")
            seen.append(selected(app))
        assert seen == ["a", "b", "~/other", "c", "c"]
        await press(pilot, "home")
        assert selected(app) == "~/here"
        await press(pilot, "up", "end")
        assert selected(app) == "c"
        await press(pilot, "pageup")
        assert selected(app) == "~/here"
        await press(pilot, "pagedown")
        assert selected(app) == "c"


@pytest.mark.parametrize("key", ["o", "enter"])
async def test_open(home: Path, start: StartApp, make_session: MakeSession, key: str) -> None:
    """Opening closes ccnav with the session and its directory."""
    make_session("here", "a")
    session_id: str = make_session("other", "b", hours=9)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "end", key)
    assert app.return_value == Launch(str(home / "other"), session_id)


async def test_open_twice_asks_first(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """A session open in another terminal needs a yes."""
    session_id: str = make_session("here", "a")
    open_in_terminal(home, session_id, os.getpid())
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "o")
        assert isinstance(app.screen, ConfirmDialog)
        await press(pilot, "n")
        assert app.is_running
        await press(pilot, "o", "y")
    assert app.return_value == Launch(str(home / "here"), session_id)


async def test_open_goes_to_the_terminal_that_has_it(
    home: Path, start: StartApp, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ccnav stays open, and it works even if the directory is gone."""
    shown: list[int] = []
    monkeypatch.setattr(app_module, "show_terminal", lambda pid: shown.append(pid) or True)
    session_id: str = make_session("here", "a")
    open_in_terminal(home, session_id, os.getpid())
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "o")
        (home / "here").rmdir()
        await press(pilot, "enter")
        assert shown == [os.getpid()] * 2
        assert "took you there" in messages(app)
        assert app.is_running
        assert len(app.screen_stack) == 1


async def test_a_closed_session_is_not_looked_for(
    home: Path, start: StartApp, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It checks right then, so a session that was just closed is resumed."""
    monkeypatch.setattr(app_module, "show_terminal", lambda pid: pytest.fail("looked for it"))
    session_id: str = make_session("here", "a")
    open_in_terminal(home, session_id, os.getpid())
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        (home / ".claude" / "sessions" / f"{os.getpid()}.json").unlink()
        await press(pilot, "o")
    assert app.return_value == Launch(str(home / "here"), session_id)


@pytest.fixture
def tabs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    """Pretend to be somewhere with tabs, and return the ones that were opened."""
    opened: list[tuple[str, list[str]]] = []

    def open_tab(cwd: str, arguments: list[str]) -> bool:
        """Take note of the tab."""
        opened.append((cwd, arguments))
        return True

    monkeypatch.setattr(app_module, "has_tabs", lambda: True)
    monkeypatch.setattr(app_module, "open_tab", open_tab)
    return opened


async def test_open_in_a_new_tab(
    home: Path,
    start: StartApp,
    make_session: MakeSession,
    tabs: list[tuple[str, list[str]]],
) -> None:
    """It uses the saved command and ccnav stays open."""
    make_session("here", "a")
    session_id: str = make_session("other", "b", hours=9)
    Store().set_command(f"{sys.executable} --mode auto")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "home", "O")
        assert tabs == []
        await press(pilot, "end", "O")
        command: list[str] = [sys.executable, "--mode", "auto", "--resume", session_id]
        assert tabs == [(str(home / "other"), command)]
        assert "Opened in a new tab" in messages(app)
        assert app.is_running
        assert selected(app) == "b"


async def test_new_tab_for_a_session_that_is_open(
    home: Path,
    start: StartApp,
    make_session: MakeSession,
    tabs: list[tuple[str, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It goes to it. If it cannot, it asks before opening it twice."""
    session_id: str = make_session("here", "a")
    Store().set_command(sys.executable)
    open_in_terminal(home, session_id, os.getpid())
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        monkeypatch.setattr(app_module, "show_terminal", lambda pid: True)
        await press(pilot, "O")
        assert "took you there" in messages(app)
        monkeypatch.setattr(app_module, "show_terminal", lambda pid: False)
        await press(pilot, "O")
        assert isinstance(app.screen, ConfirmDialog)
        await press(pilot, "n")
        assert tabs == []
        await press(pilot, "O", "y")
        assert tabs == [(str(home / "here"), [sys.executable, "--resume", session_id])]
        assert app.is_running


async def test_new_tab_restores_a_saved_copy(
    home: Path,
    start: StartApp,
    make_session: MakeSession,
    tabs: list[tuple[str, list[str]]],
) -> None:
    """Claude Code needs the original back, and the list notices it."""
    session_id: str = make_session("here", "a")
    Store().set_command(sys.executable)
    Store().pin(claude_files.list_sessions()[0], "directory")
    path: Path = transcript(home, "here", session_id)
    path.unlink()
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        assert app.session_list.session.saved_copy
        await press(pilot, "O")
        assert path.is_file()
        assert len(tabs) == 1
        app._look_again()
        await pilot.pause()
        assert not app.session_list.session.saved_copy


@pytest.mark.parametrize("command", ["no-such-program", "claude 'x"])
async def test_new_tab_problems(
    home: Path,
    start: StartApp,
    make_session: MakeSession,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """Every reason not to open it is explained, and nothing closes."""
    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "O")
        assert "only work inside tmux and cmux" in messages(app)
        monkeypatch.setattr(app_module, "has_tabs", lambda: True)
        app.store.set_command(command)
        await press(pilot, "O")
        assert f"Could not run '{command}'" in messages(app)
        app.store.set_command(sys.executable)
        monkeypatch.setattr(app_module, "open_tab", lambda cwd, arguments: False)
        await press(pilot, "O")
        assert "Could not open a new tab" in messages(app)
        (home / "here").rmdir()
        await press(pilot, "O")
        assert "no longer exists" in messages(app)
        assert app.is_running


async def test_open_without_its_directory(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """A session whose directory is gone stays closed, with an explanation."""
    make_session("gone", "a")
    (home / "gone").rmdir()
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "end", "o")
        assert "~/gone no longer exists" in messages(app)
        await press(pilot, "n")
        assert app.is_running


async def test_new_session(home: Path, start: StartApp, make_session: MakeSession) -> None:
    """A new session starts in the directory of the selected row."""
    make_session("other", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        assert selected(app) == "~/here"
        await press(pilot, "end", "n")
    assert app.return_value == Launch(str(home / "other"))
    app = start()
    async with app.run_test() as pilot:
        await press(pilot, "n")
    assert app.return_value == Launch(str(home / "here"))


async def test_pins(start: StartApp, make_session: MakeSession) -> None:
    """The same key pins and unpins, from either section."""
    make_session("here", "a", hours=1)
    make_session("here", "b", hours=2)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "down", "p")
        assert names(app) == ["b", "a"]
        assert selected(app) == "b"
        await press(pilot, "p")
        assert names(app) == ["a", "b"]
        await press(pilot, "g")
        assert names(app) == ["b", "a", "b"]
        await press(pilot, "home", "down")
        assert (selected(app), app.session_list.row.key) == ("b", view.PINNED)
        await press(pilot, "p")
        assert names(app) == ["b", "b", "a"]
        await press(pilot, "g")
        assert names(app) == ["b", "a"]
        assert app.session_list.row is not None


async def test_rename(home: Path, start: StartApp, make_session: MakeSession) -> None:
    """The new name is saved and shown everywhere, even with keys that are actions."""
    session_id: str = make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "g", "r")
        assert isinstance(app.screen, RenameDialog)
        assert app.screen.query_one(Input).value == "a"
        await press(pilot, "backspace", "enter")
        assert isinstance(app.screen, RenameDialog)
        await press(pilot, *"qdp", "space", *"[x]", "enter")
        assert names(app) == ["qdp [x]", "qdp [x]"]
        await press(pilot, "r", "z", "escape")
        assert names(app) == ["qdp [x]", "qdp [x]"]
    path: Path = transcript(home, "here", session_id)
    assert claude_files.read_session(path, path.parent.name).name == "qdp [x]"


async def test_what_is_typed_can_be_seen(start: StartApp, make_session: MakeSession) -> None:
    """The text boxes show their text on screen."""
    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test(size=(60, 14)) as pilot:
        for opening in ("r", "slash"):
            await press(pilot, opening, *"visible")
            assert "visible" in screen_text(app)
            await press(pilot, "escape")
            assert "visible" not in screen_text(app)


async def test_open_sessions_cannot_be_renamed_or_deleted(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """It checks right then, not when ccnav started."""
    session_id: str = make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        open_in_terminal(home, session_id, os.getpid())
        await press(pilot, "r")
        assert "Use /rename there" in messages(app)
        await press(pilot, "d")
        assert "Close it before deleting" in messages(app)
        assert len(app.screen_stack) == 1
    assert transcript(home, "here", session_id).is_file()


async def test_a_session_opened_while_asking_is_not_deleted(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """The check is repeated after the confirmation."""
    session_id: str = make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "d")
        open_in_terminal(home, session_id, os.getpid())
        await press(pilot, "y")
        assert names(app) == ["a"]
    assert transcript(home, "here", session_id).is_file()


async def test_delete_restore_and_purge(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """The trash gives sessions back, and only empties what it is told to."""
    first: str = make_session("here", "a", hours=1)
    second: str = make_session("here", "b", hours=2)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "d", "n")
        assert names(app) == ["a", "b"]
        await press(pilot, "d", "y")
        assert (names(app), selected(app)) == (["b"], "b")
        await press(pilot, "d", "y")
        assert (names(app), selected(app)) == ([], "~/here")

        await press(pilot, "t")
        assert isinstance(app.screen, TrashDialog)
        assert app.screen.query_one(OptionList).option_count == 2
        await press(pilot, "d", "n")
        assert app.screen.query_one(OptionList).option_count == 2
        await press(pilot, "d", "y")
        assert app.screen.query_one(OptionList).option_count == 1
        await press(pilot, "enter")
        assert app.screen.query_one("#empty").display
        await press(pilot, "d", "escape")
        assert names(app) == ["a"]
    assert transcript(home, "here", first).is_file()
    assert not transcript(home, "here", second).exists()
    assert Store().trash_items() == []


async def test_search(start: StartApp, make_session: MakeSession) -> None:
    """Letters go to the box, arrows to the list, and Esc shows everything again."""
    make_session("here", "pagos", hours=1)
    make_session("other", "deploy", hours=2)
    make_session("other", "deps", hours=3)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "slash", *"dep")
        assert names(app) == ["deploy", "deps"]
        await press(pilot, "down")
        assert selected(app) == "deps"
        await press(pilot, "enter", "space")
        assert "Clear the search" in messages(app)
        await press(pilot, "p")
        assert names(app) == ["deps", "deploy"]
        await press(pilot, "escape")
        assert names(app) == ["pagos", "deps", "deploy"]
        assert selected(app) == "deps"
        await press(pilot, "slash", *"zzz", "enter", "o", "p", "r", "d", "n", "c")
        assert app.is_running
        await press(pilot, "escape", "slash", "enter")
        assert not app.query_one("#search").has_class("-visible")


async def test_collapse(start: StartApp, make_session: MakeSession) -> None:
    """Space folds one directory and z all of them, from a session or a title."""
    make_session("here", "a", hours=1)
    make_session("other", "b", hours=2)
    make_session("third", "c", hours=3)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "space")
        assert (names(app), selected(app)) == (["b", "c"], "~/here")
        await press(pilot, "space")
        assert (names(app), selected(app)) == (["a", "b", "c"], "~/here")
        await press(pilot, "enter")
        assert names(app) == ["b", "c"]
        await press(pilot, "right", "right")
        assert names(app) == ["a", "b", "c"]
        await press(pilot, "end", "left", "left")
        assert (names(app), selected(app)) == (["a", "b"], "~/third")
        await press(pilot, "z")
        assert (names(app), selected(app)) == ([], "~/third")
        await press(pilot, "z")
        assert (names(app), selected(app)) == (["a", "b", "c"], "~/third")
        await press(pilot, "z")
    app = start()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert (names(app), selected(app)) == (["a"], "a")


async def test_collapse_the_pinned_section(start: StartApp, make_session: MakeSession) -> None:
    """The pins can be folded, and z leaves them alone."""
    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "g", "z")
        assert names(app) == ["a"]
        await press(pilot, "z", "home", "space")
        assert (names(app), selected(app)) == (["a"], "Pinned")


async def test_hidden_sessions(start: StartApp, make_session: MakeSession) -> None:
    """The same key shows and hides them."""
    make_session("here", "a")
    make_session("here", "script", entrypoint="sdk-cli", hours=2)
    make_session("other", prompt=None, hours=3)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        assert names(app) == ["a"]
        await press(pilot, "a")
        assert names(app) == ["a", "script", "(empty session)"]
        await press(pilot, "end", "a")
        assert names(app) == ["a"]
        assert app.session_list.row is not None


async def test_copy(
    start: StartApp, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It copies the same command that opening runs."""
    copied: list[str] = []
    monkeypatch.setattr(app_module, "_copy_with_system_tool", lambda text: copied.append(text))
    session_id: str = make_session("here", "a")
    Store().set_command("cc")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "c")
        assert copied == [f"cc --resume {session_id}"]
        assert app.clipboard == copied[0]


async def test_preview(start: StartApp, make_session: MakeSession) -> None:
    """It shows the prompts and the number of messages of the selected session."""
    make_session(
        "here", "a", prompt="first", extra=[{"type": "user", "message": {"content": "last\none"}}]
    )
    app: CcnavApp = start()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        await app.workers.wait_for_complete()
        await pilot.pause()
        text: str = str(app.query_one("#preview-text", Static).render())
        assert "messages  3" in text
        assert "First prompt\nfirst\n\nLast prompt\nlast\none" in text
        await press(pilot, "up")
        assert "1 session" in str(app.query_one("#preview-text", Static).render())


async def test_a_saved_copy_is_restored_when_opened(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """Claude Code finds it where it used to be."""
    session_id: str = make_session("here", "a")
    Store().pin(claude_files.list_sessions()[0], "directory")
    path: Path = transcript(home, "here", session_id)
    path.unlink()
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        assert names(app) == ["a"]
        await press(pilot, "o")
    assert app.return_value == Launch(str(home / "here"), session_id)
    assert path.is_file()


async def test_unpinning_the_last_copy_asks_first(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """The only copy left goes to the trash, never away."""
    session_id: str = make_session("here", "a")
    Store().pin(claude_files.list_sessions()[0], "directory")
    transcript(home, "here", session_id).unlink()
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "g", "g")
        assert names(app) == ["a"]
        await press(pilot, "p", "n")
        assert names(app) == ["a"]
        await press(pilot, "p", "y")
        assert names(app) == []
    assert [item.name for item in Store().trash_items()] == ["a"]


async def test_a_session_that_disappeared(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """Acting on it explains what happened and updates the list."""
    session_id: str = make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        transcript(home, "here", session_id).unlink()
        await press(pilot, "o")
        assert "no longer there" in messages(app)
        assert names(app) == []


async def test_the_list_updates_itself(
    home: Path, start: StartApp, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without pressing anything: new, renamed, opened, closed and deleted sessions."""
    monkeypatch.setattr(app_module, "REFRESH_SECONDS", 0.05)
    first: str = make_session("here", "a", hours=5)
    app: CcnavApp = start()

    async def until(text: str, shown: bool = True) -> None:
        """Wait for a text to appear on the screen, or to go away."""
        for _ in range(60):
            if (text in screen_text(app)) is shown:
                return
            await pilot.pause(0.05)
        raise AssertionError(f"{text!r} did not change:\n{screen_text(app)}")

    async with app.run_test(size=(80, 20)) as pilot:
        await until("a ")
        second: str = make_session("here", "just created", hours=0)
        await until("just created")
        assert names(app) == ["just created", "a"]
        assert selected(app) == "a"
        claude_files.rename_session(transcript(home, "here", first), "other name")
        await until("other name")
        for status, mark in (("busy", "◐"), ("waiting", "▲"), ("idle", "●")):
            open_in_terminal(home, second, os.getpid(), status)
            await until(f"{mark} just created")
        (home / ".claude" / "sessions" / f"{os.getpid()}.json").unlink()
        await until("●", shown=False)
        transcript(home, "here", second).unlink()
        await until("just created", shown=False)
        make_session("brand/new", "elsewhere")
        await until("~/brand/new")
        assert selected(app) == "other name"


async def test_updating_keeps_what_the_person_was_doing(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """The search, the folds, the pins and the selection stay."""
    make_session("here", "deploy a", hours=1)
    make_session("other", "deploy b", hours=2)
    make_session("third", "c", hours=3)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "end", "space", "home", "down", "g")
        make_session("third", "c2", hours=0)
        make_session("here", "deploy c", hours=0)
        app._look_again()
        await pilot.pause()
        assert names(app) == ["deploy a", "deploy c", "deploy a", "deploy b"]
        assert selected(app) == "deploy a"
        assert app.session_list.row.key != view.PINNED
        await press(pilot, "slash", *"dep", "end")
        make_session("other", "deploy d", hours=0)
        make_session("other", "nothing", hours=0)
        app._look_again()
        await pilot.pause()
        assert "deploy d" in names(app)
        assert "nothing" not in names(app)
        assert app.query_one("#search", Input).value == "dep"


async def test_updating_waits_for_dialogs(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """Nothing changes behind a question, and what was typed is not lost."""
    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "r", *"bc")
        make_session("here", "new one", hours=0)
        app._look_again()
        await pilot.pause()
        assert names(app) == ["a"]
        assert app.screen.query_one(Input).value == "abc"
        await press(pilot, "enter")
        app._look_again()
        await pilot.pause()
        assert names(app) == ["new one", "abc"]
        assert selected(app) == "abc"


async def test_updating_does_not_scroll_back(start: StartApp, make_session: MakeSession) -> None:
    """Someone reading another part of the list with the mouse is left there."""
    for number in range(60):
        make_session("here", f"session {number}", hours=1 + number)
    app: CcnavApp = start()
    async with app.run_test(size=(60, 12)) as pilot:
        await pilot.pause()
        app.session_list.scroll_to(y=30, animate=False, immediate=True)
        await pilot.pause()
        make_session("here", "new one", hours=0)
        app._look_again()
        await pilot.pause()
        assert app.session_list.scroll_offset.y == 30
        assert selected(app) == "session 0"
        await press(pilot, "down")
        assert selected(app) == "session 1"
        make_session("here", "newer", hours=0)
        app._look_again()
        await pilot.pause()
        check_lines(app)


async def test_the_preview_updates(home: Path, start: StartApp, make_session: MakeSession) -> None:
    """New messages are counted without losing the place in the text."""
    session_id: str = make_session("here", "a", prompt="line\n" * 200)
    app: CcnavApp = start()

    async def count(messages: int) -> None:
        """Wait for the preview to show a number of messages."""
        for _ in range(60):
            if f"messages  {messages}" in str(app.query_one("#preview-text", Static).render()):
                return
            await pilot.pause(0.05)
        raise AssertionError(f"never showed {messages} messages")

    async with app.run_test(size=(120, 20)) as pilot:
        await count(2)
        app.query_one("#preview").scroll_to(y=9, animate=False, immediate=True)
        await pilot.pause()
        entry: dict[str, object] = {
            "type": "user",
            "message": {"content": "one more"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        with transcript(home, "here", session_id).open("a") as file:
            file.write(json.dumps(entry) + "\n")
        app._look_again()
        await count(3)
        assert "one more" in str(app.query_one("#preview-text", Static).render())
        assert app.query_one("#preview").scroll_offset.y == 9


async def test_a_pinned_session_is_protected_when_it_closes(
    home: Path, start: StartApp, make_session: MakeSession
) -> None:
    """ccnav can stay open for days, so the copy cannot wait for the next start."""
    session_id: str = make_session("here", "a")
    Store().pin(claude_files.list_sessions()[0], "directory")
    open_in_terminal(home, session_id, os.getpid())
    app: CcnavApp = start()
    async with app.run_test():
        extra: Path = transcript(home, "here", session_id).with_suffix("") / "new.txt"
        extra.parent.mkdir()
        extra.write_text("made while it was open")
        (home / ".claude" / "sessions" / f"{os.getpid()}.json").unlink()
        app._look_again()
    copy: Path = app.store.copies / session_id / session_id / "new.txt"
    assert copy.read_text() == "made while it was open"


async def test_errors_are_shown(
    start: StartApp, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk problem shows a message and changes nothing on screen."""

    def fail(*_: object) -> None:
        """Fail like a full disk."""
        raise OSError("disk full [/]")

    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        monkeypatch.setattr(app.store, "delete", fail)
        monkeypatch.setattr(claude_files, "rename_session", fail)
        monkeypatch.setattr(app.store, "protect", fail)
        monkeypatch.setattr(app.store, "set_collapsed", fail)
        await press(pilot, "d", "y", "r", "x", "enter", "p", "space")
        for problem in ("delete it", "rename it", "update", "save that"):
            assert f"Could not {problem}" in messages(app)
        assert names(app) == ["a"]


async def test_help_and_quit(start: StartApp, make_session: MakeSession) -> None:
    """Help opens and closes, and q leaves without opening anything."""
    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await press(pilot, "question_mark")
        assert isinstance(app.screen, HelpDialog)
        await press(pilot, "escape", "q")
    assert app.return_value is None


async def test_mouse(home: Path, start: StartApp, make_session: MakeSession) -> None:
    """A click selects and a double click opens."""
    make_session("here", "a", hours=1)
    session_id: str = make_session("here", "b", hours=2)
    app: CcnavApp = start()
    async with app.run_test() as pilot:
        await pilot.click("#sessions", offset=(6, 2))
        assert selected(app) == "b"
        await pilot.click("#sessions", offset=(6, 2), times=2)
    assert app.return_value == Launch(str(home / "here"), session_id)


@pytest.mark.parametrize("width", [1, 4, 9, 20, 39, 40, 56, 80, 99, 100, 101, 240])
async def test_any_size(start: StartApp, make_session: MakeSession, width: int) -> None:
    """At every size the lines fit exactly and the selected row stays visible."""
    make_session("here", "[bold]markup[/] [/oops]", hours=1)
    make_session("here", "日本語のとても長いタイトル 🚚 " * 6, hours=2)
    make_session("a/very/long/path/that/does/not/fit/anywhere/at/all", "x" * 300, hours=3)
    for number in range(30):
        make_session("many", f"session {number}", hours=4 + number)
    for session in claude_files.list_sessions()[:3]:
        Store().pin(session, "global")
    app: CcnavApp = start()
    async with app.run_test(size=(120, 40)) as pilot:
        for height in (1, 2, 3, 6, 12, 29, 30, 70):
            await pilot.resize_terminal(width, height)
            await pilot.pause()
            check_lines(app)
            await pilot.press("pagedown")
            await pilot.pause()
            check_lines(app)
        assert app.query_one("#preview").display


def check_lines(app: CcnavApp) -> None:
    """Check the visible part of the list."""
    sessions = app.session_list
    region = sessions.scrollable_content_region
    if region.height < 1 or region.width < 1:
        return
    for y in range(region.height):
        assert sessions.render_line(y).cell_length == region.width
    assert 0 <= sessions.index - sessions.scroll_offset.y < region.height


@pytest.mark.parametrize("size", [(3, 2), (12, 5), (30, 8), (60, 12), (200, 60)])
async def test_dialogs_at_any_size(
    start: StartApp, make_session: MakeSession, size: tuple[int, int]
) -> None:
    """Every dialog opens, survives a resize and closes."""
    make_session("here", "a " * 60)
    make_session("here", "b", hours=2)
    Store().delete(next(item for item in claude_files.list_sessions() if item.name == "b"))
    app: CcnavApp = start()
    async with app.run_test(size=size) as pilot:
        for key in ("question_mark", "d", "r", "t"):
            await press(pilot, key)
            assert len(app.screen_stack) == 2
            await pilot.resize_terminal(size[1] + 5, size[0] + 5)
            await pilot.pause()
            box = app.screen.query_one(".box")
            assert app.screen.region.contains_region(box.region)
            await pilot.resize_terminal(*size)
            await press(pilot, "escape")
            assert len(app.screen_stack) == 1


@pytest.mark.parametrize("width", [16, 40, 80, 200])
async def test_hints_always_end_in_help(
    start: StartApp, make_session: MakeSession, width: int
) -> None:
    """The way to see every key is never cut."""
    make_session("here", "a")
    app: CcnavApp = start()
    async with app.run_test(size=(width, 20)) as pilot:
        await pilot.pause()
        text: str = app.query_one(Hints).render().plain
        assert text.rstrip().endswith("? help  q quit")
        assert len(text.rstrip()) <= width
