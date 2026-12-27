"""Tests for what the list shows and in which order."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import MakeSession

from ccnav import claude_files, view
from ccnav.session_list import fit, fit_path
from ccnav.store import State


def outline(rows: list[view.Row]) -> list[str]:
    """Describe rows in a compact way."""
    lines: list[str] = []
    for row in rows:
        if isinstance(row, view.Header):
            lines.append(f"{'>' if row.collapsed else '#'} {row.label} {row.count}")
        elif isinstance(row, view.SessionRow):
            lines.append(row.session.name)
        elif row.text:
            lines.append(f"({row.text})")
    return lines


def rows_of(home: Path, state: State, query: str = "", here: str = "here") -> list[str]:
    """Build and describe the rows for the sessions on disk."""
    return outline(view.build_rows(claude_files.list_sessions(), state, str(home / here), query))


def test_order(home: Path, make_session: MakeSession) -> None:
    """Pins, then the current directory, then the rest by most recent session."""
    make_session("old", "o1", hours=30)
    make_session("new", "n1", hours=1)
    make_session("here", "h-recent", hours=40)
    pinned: str = make_session("here", "h-old", hours=90)
    both: str = make_session("old", "o2", hours=60)
    state: State = State(directory_pins={pinned}, global_pins={both, pinned})
    assert rows_of(home, state) == [
        "# Pinned 2",
        "o2",
        "h-old",
        "# ~/here 2",
        "h-old",
        "h-recent",
        "# ~/new 1",
        "n1",
        "# ~/old 2",
        "o1",
        "o2",
    ]


def test_an_empty_directory_is_shown_first(home: Path, make_session: MakeSession) -> None:
    """The current directory is always there, ready to start a session."""
    make_session("other", "x")
    assert rows_of(home, State()) == [
        "# ~/here 0",
        "(No sessions here yet. Press n to start one.)",
        "# ~/other 1",
        "x",
    ]


def test_search(home: Path, make_session: MakeSession) -> None:
    """Search looks at title, first prompt and directory, without accents or order."""
    make_session("shop", "Migración de órdenes", prompt="arreglar la base")
    make_session("shop", "Other")
    make_session("here", "Unrelated")
    state: State = State(
        collapsed={claude_files.encode_path(str(home / "shop")), view.PINNED},
    )
    assert rows_of(home, state, "ORDENES migracion") == ["# ~/shop 1", "Migración de órdenes"]
    assert rows_of(home, state, "base") == ["# ~/shop 1", "Migración de órdenes"]
    assert rows_of(home, state, "shop other") == ["# ~/shop 1", "Other"]
    assert rows_of(home, state, "zzz") == ["(Nothing matches your search.)"]


def test_collapsed_sections(home: Path, make_session: MakeSession) -> None:
    """A collapsed section keeps its title and its count."""
    session_id: str = make_session("here", "a")
    key: str = claude_files.encode_path(str(home / "here"))
    state: State = State(global_pins={session_id}, collapsed={key, view.PINNED})
    assert rows_of(home, state) == ["> Pinned 1", "> ~/here 1"]


def test_hidden_sessions(make_session: MakeSession) -> None:
    """Empty and scripted sessions are hidden unless pinned."""
    make_session("a", "normal")
    scripted: str = make_session("a", "scripted", entrypoint="sdk-py")
    empty: str = make_session("a", prompt=None)
    hidden: set[str] = {
        item.id for item in claude_files.list_sessions() if view.is_hidden(item, State())
    }
    assert hidden == {scripted, empty}
    pinned: State = State(directory_pins={scripted})
    assert {item.id for item in claude_files.list_sessions() if view.is_hidden(item, pinned)} == {
        empty
    }


@pytest.mark.parametrize(
    ("elapsed", "text"),
    [
        (timedelta(seconds=-5), "now"),
        (timedelta(seconds=59), "now"),
        (timedelta(minutes=5), "5m ago"),
        (timedelta(hours=23, minutes=59), "23h ago"),
        (timedelta(days=29), "29d ago"),
    ],
)
def test_ago(elapsed: timedelta, text: str) -> None:
    """Recent dates are relative."""
    now: datetime = datetime.now(timezone.utc)
    assert view.ago(now - elapsed, now) == text


def test_ago_for_old_dates() -> None:
    """Old dates show the day, or the year when it is another one."""
    now: datetime = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    assert view.ago(datetime(2026, 3, 5, 12, tzinfo=timezone.utc), now) == "Mar 5"
    assert view.ago(datetime(2025, 3, 5, 12, tzinfo=timezone.utc), now) == "Mar 2025"


def test_cutting_text() -> None:
    """Cuts respect the width of wide characters."""
    assert fit("hello", 5) == "hello"
    assert fit("hello there", 6) == "hello…"
    assert fit("日本語", 4) == "日…"
    assert fit("hello", 0) == ""
    assert fit_path("~/code/ccnav", 7) == "…/ccnav"
    assert fit_path("~/a", 9) == "~/a"
    assert fit_path("~/a/b", 0) == ""


def test_display_path(home: Path) -> None:
    """Only the real home folder is shortened."""
    assert view.display_path(str(home)) == "~"
    assert view.display_path(f"{home}/x") == "~/x"
    assert view.display_path(f"{home}-2/x") == f"{home}-2/x"
