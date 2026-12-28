"""Go to the terminal where a process runs, or open a new tab.

Only tmux and cmux are supported, and only when ccnav runs inside them.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from collections.abc import Iterator
from typing import Any

TIMEOUT: float = 3.0


def show_terminal(pid: int) -> bool:
    """Bring the terminal of a process to the front and tell whether it worked."""
    terminal: str = (_run("ps", "-o", "tty=", "-p", str(pid)) or "").strip()
    if not terminal.strip("?"):
        return False
    return _show_in_tmux(terminal) or _show_in_cmux(terminal)


def has_tabs() -> bool:
    """Tell whether ccnav runs somewhere it can open tabs."""
    return "TMUX" in os.environ or "CMUX_WORKSPACE_ID" in os.environ


def open_tab(cwd: str, arguments: list[str]) -> bool:
    """Run a program in a new tab, go to it, and tell whether it worked.

    The program goes through ``env`` so that shell aliases and functions with
    the same name do not change what runs.
    """
    config: str | None = os.environ.get("CLAUDE_CONFIG_DIR")
    settings: list[str] = [f"CLAUDE_CONFIG_DIR={config}"] if config else []
    if "TMUX" in os.environ:
        settings.append(f"PATH={os.environ.get('PATH', os.defpath)}")
        return _run("tmux", "new-window", "-c", cwd, "env", *settings, *arguments) is not None
    line: str = shlex.join(["env", *settings, *arguments])
    place: tuple[str, ...] = ("--working-directory", cwd, "--focus", "true")
    return _run("cmux", "new-surface", *place, "--command", line) is not None


def _show_in_tmux(terminal: str) -> bool:
    """Switch to the tmux pane that uses a terminal, in any session."""
    if "TMUX" not in os.environ:
        return False
    panes: str = _run("tmux", "list-panes", "-a", "-F", "#{pane_tty} #{pane_id}") or ""
    for line in panes.splitlines():
        device, _, pane = line.partition(" ")
        if device == f"/dev/{terminal}":
            return _run("tmux", "switch-client", "-t", pane) is not None
    return False


def _show_in_cmux(terminal: str) -> bool:
    """Focus the cmux panel that uses a terminal, in any window."""
    if "CMUX_WORKSPACE_ID" not in os.environ:
        return False
    try:
        tree: Any = json.loads(_run("cmux", "--json", "tree", "--all") or "")
        window, workspace, surface = next(
            place for place, device in _cmux_panels(tree) if device == terminal
        )
    except (ValueError, KeyError, TypeError, StopIteration):
        return False
    place: tuple[str, ...] = ("--workspace", workspace, "--window", window)
    return (
        _run("cmux", "focus-window", "--window", window) is not None
        and _run("cmux", "select-workspace", *place) is not None
        and _run("cmux", "focus-panel", "--panel", surface, *place) is not None
    )


def _cmux_panels(tree: Any) -> Iterator[tuple[tuple[str, str, str], str | None]]:
    """Return where each cmux panel is, with the terminal it uses."""
    for window in tree["windows"]:
        for workspace in window["workspaces"]:
            for pane in workspace["panes"]:
                for surface in pane["surfaces"]:
                    yield (window["ref"], workspace["ref"], surface["ref"]), surface.get("tty")


def _run(*command: str) -> str | None:
    """Run a command and return what it printed, or ``None`` if it failed."""
    try:
        result: subprocess.CompletedProcess[str] = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None
