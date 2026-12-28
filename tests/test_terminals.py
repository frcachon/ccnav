"""Tests for finding a terminal, with fake programs in the PATH."""

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from ccnav import terminals

FakeProgram = Callable[[str, str], None]

TREE: str = json.dumps(
    {
        "windows": [
            {
                "ref": "window:1",
                "workspaces": [
                    {
                        "ref": "workspace:2",
                        "panes": [
                            {"surfaces": [{"ref": "surface:2"}, {"ref": "surface:3", "tty": ""}]},
                            {"surfaces": [{"ref": "surface:4", "tty": "ttys004"}]},
                        ],
                    }
                ],
            }
        ]
    }
)
TMUX_PANES: str = "/dev/ttys001 %1\n/dev/ttys004 %7"
CMUX_FOCUS: list[str] = [
    "cmux focus-window --window window:1",
    "cmux select-workspace --workspace workspace:2 --window window:1",
    "cmux focus-panel --panel surface:4 --workspace workspace:2 --window window:1",
]


@pytest.fixture
def calls(tmp_path: Path) -> Path:
    """Return the file where the fake programs write how they were called."""
    return tmp_path / "calls"


@pytest.fixture
def fake(home: Path, calls: Path, monkeypatch: pytest.MonkeyPatch) -> FakeProgram:
    """Return a function that creates a program with a fixed answer."""
    folder: Path = home / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")

    def create(name: str, answer: str) -> None:
        """Write the program."""
        (folder / f"{name}.txt").write_text(answer)
        program: Path = folder / name
        program.write_text(f'#!/bin/sh\necho "{name} $*" >> {calls}\ncat {folder / name}.txt\n')
        program.chmod(0o755)

    create("ps", "ttys004  \n")
    return create


def focused(calls: Path) -> list[str]:
    """Return the calls that change what is on screen."""
    lines: list[str] = calls.read_text().splitlines() if calls.exists() else []
    return [line for line in lines if "switch" in line or "focus" in line or "select" in line]


def test_cmux(fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It focuses the panel, wherever it is."""
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    fake("cmux", TREE)
    assert terminals.show_terminal(12)
    assert "ps -o tty= -p 12" in calls.read_text()
    assert focused(calls) == CMUX_FOCUS


def test_tmux(fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It switches to the pane, and does not bother cmux."""
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    fake("tmux", TMUX_PANES)
    fake("cmux", TREE)
    assert terminals.show_terminal(12)
    assert focused(calls) == ["tmux switch-client -t %7"]


def test_cmux_from_inside_tmux(
    fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session that is not in tmux is looked for in cmux."""
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    fake("tmux", "/dev/ttys001 %1")
    fake("cmux", TREE)
    assert terminals.show_terminal(12)
    assert focused(calls) == CMUX_FOCUS


def test_only_from_inside(fake: FakeProgram, calls: Path) -> None:
    """Outside tmux and cmux nothing is touched."""
    fake("tmux", TMUX_PANES)
    fake("cmux", TREE)
    assert not terminals.show_terminal(12)
    assert focused(calls) == []


def test_new_tab_in_cmux(
    home: Path, fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It opens next to ccnav, and the line is safe to type in a shell."""
    assert not terminals.has_tabs()
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    assert terminals.has_tabs()
    fake("cmux", "OK")
    assert terminals.open_tab("/it's here", ["claude", "--mode", "a b", "--resume", "id"])
    place: str = "cmux new-surface --working-directory /it's here --focus true --command"
    assert calls.read_text() == f"{place} env claude --mode 'a b' --resume id\n"
    calls.unlink()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/my config")
    assert terminals.open_tab("/x", ["claude"])
    assert calls.read_text().endswith(" env 'CLAUDE_CONFIG_DIR=/my config' claude\n")


def test_new_tab_in_tmux(fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Inside tmux it is a tmux window, which finds the same programs as ccnav."""
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/config")
    fake("tmux", "")
    fake("cmux", "OK")
    assert terminals.has_tabs()
    assert terminals.open_tab("/x", ["claude", "--resume", "id"])
    settings: str = f"CLAUDE_CONFIG_DIR=/config PATH={os.environ['PATH']}"
    assert calls.read_text() == f"tmux new-window -c /x env {settings} claude --resume id\n"


@pytest.mark.parametrize("place", ["TMUX", "CMUX_WORKSPACE_ID"])
def test_a_tab_that_cannot_be_opened(
    home: Path, fake: FakeProgram, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """A failure is reported instead of ignored."""
    monkeypatch.setenv(place, "x")
    monkeypatch.setenv("PATH", str(home / "bin"))
    assert not terminals.open_tab("/x", ["claude"])


@pytest.mark.parametrize("terminal", ["", "??\n", "?\n", "ttys009\n"])
def test_unknown_terminal(
    fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    """A process without a terminal, or in another program, is not found."""
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    fake("ps", terminal)
    fake("tmux", TMUX_PANES)
    fake("cmux", TREE)
    assert not terminals.show_terminal(12)
    assert focused(calls) == []


@pytest.mark.parametrize("answer", ["", "{", "[]", "{}", '{"windows": [{}]}', '{"windows": 1}'])
def test_strange_answers(
    fake: FakeProgram, calls: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """Another version of cmux can answer anything without breaking ccnav."""
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    fake("cmux", answer)
    assert not terminals.show_terminal(12)
    assert focused(calls) == []


def test_missing_or_failing_programs(
    home: Path, fake: FakeProgram, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program that is missing, fails or hangs counts as not found."""
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "x")
    monkeypatch.setenv("PATH", str(home / "bin"))
    assert not terminals.show_terminal(12)
    monkeypatch.setenv("PATH", f"{home / 'bin'}:/usr/bin:/bin")
    fake("tmux", TMUX_PANES)
    (home / "bin" / "tmux").write_text("#!/bin/sh\nexit 1\n")
    (home / "bin" / "cmux").write_text("#!/bin/sh\nexec sleep 5\n")
    (home / "bin" / "cmux").chmod(0o755)
    monkeypatch.setattr(terminals, "TIMEOUT", 0.3)
    assert not terminals.show_terminal(12)
