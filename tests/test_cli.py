"""Tests for the command."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ccnav import __version__, cli
from ccnav.app import CcnavApp, Launch
from ccnav.store import Store


def run(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> None:
    """Run the command with some arguments."""
    monkeypatch.setattr(sys, "argv", ["ccnav", *arguments])
    cli.main()


def test_version(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """It prints the installed version."""
    with pytest.raises(SystemExit) as exit_info:
        run(monkeypatch, "--version")
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"ccnav {__version__}\n"


def test_set_command(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The command is remembered with its options, unless it cannot run."""
    command: str = f"{sys.executable} --permission-mode auto"
    run(monkeypatch, "--set-command", f" {command} ")
    for bad, reason in (
        (" ", "cannot be empty"),
        ("claude 'x", "not valid"),
        ("no-such-program", "If it is an alias"),
    ):
        with pytest.raises(SystemExit, match=reason):
            run(monkeypatch, "--set-command", bad)
    assert Store().state.command == command


def test_needs_a_terminal(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It explains itself when its output goes somewhere else."""
    with pytest.raises(SystemExit, match="interactive terminal"):
        run(monkeypatch)


def test_runs_what_was_chosen(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The choice is launched with the saved command, and quitting launches nothing."""
    launched: list[tuple[Launch, str]] = []
    choices: list[Launch | None] = [Launch("/x", "id"), None]
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(CcnavApp, "run", lambda self: choices.pop(0))
    monkeypatch.setattr(cli, "launch", lambda request, command: launched.append((request, command)))
    Store().set_command("cc")
    run(monkeypatch)
    run(monkeypatch)
    assert launched == [(Launch("/x", "id"), "cc")]


@pytest.mark.parametrize(
    ("session", "expected"),
    [("'abc'", "[--mode][auto][--resume][abc]"), ("None", "[--mode][auto]")],
)
def test_launch(home: Path, session: str, expected: str) -> None:
    """The first program found in the PATH runs in the directory of the session."""
    folder: Path = home / "it's a project"
    folder.mkdir()
    program: Path = home / "bin" / "claude"
    program.parent.mkdir()
    program.write_text("""#!/bin/sh\nprintf '[%s]' "$@"\nprintf ' %s %s' "$PWD" "$(pwd -P)"\n""")
    program.chmod(0o755)
    code: str = (
        "from ccnav.cli import launch; from ccnav.app import Launch; "
        f"launch(Launch({str(folder)!r}, {session}), 'claude --mode auto')"
    )
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PATH": f"{program.parent}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.stdout == f"{expected} {folder} {folder}"


@pytest.mark.parametrize(
    ("directory", "command"), [("gone", "claude"), (".", "no-such-program"), (".", "claude 'x")]
)
def test_launch_explains_what_failed(
    home: Path, monkeypatch: pytest.MonkeyPatch, directory: str, command: str
) -> None:
    """A missing directory, a missing program or a bad command give a clear message."""
    monkeypatch.chdir(home)
    monkeypatch.setenv("PWD", str(home))
    with pytest.raises(SystemExit, match="could not run"):
        cli.launch(Launch(str(home / directory), "id"), command)
