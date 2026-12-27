"""The ``ccnav`` command."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import sys
from typing import NoReturn

from ccnav import __version__
from ccnav.app import CcnavApp, Launch
from ccnav.store import DEFAULT_COMMAND, Store


def main() -> None:
    """Show the sessions and run the one that was chosen."""
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="ccnav", description="Browse, pin and resume your Claude Code sessions."
    )
    parser.add_argument("--version", action="version", version=f"ccnav {__version__}")
    parser.add_argument(
        "--set-command",
        metavar="COMMAND",
        help="remember the command that opens Claude Code, with any options you always use "
        f"(default: {DEFAULT_COMMAND})",
    )
    options: argparse.Namespace = parser.parse_args()
    try:
        store: Store = Store()
        if options.set_command is not None:
            _set_command(store, options.set_command)
            return
        if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
            sys.exit("ccnav: it needs an interactive terminal")
        app: CcnavApp = CcnavApp(store)
    except OSError as error:
        sys.exit(f"ccnav: {error}")
    request: Launch | None = app.run()
    if request is not None:
        launch(request, store.state.command)


def launch(request: Launch, command: str) -> NoReturn:
    """Replace ccnav with Claude Code, in the directory of the session."""
    try:
        arguments: list[str] = shlex.split(command)
        if request.session_id:
            arguments += ["--resume", request.session_id]
        os.chdir(request.cwd)
        os.environ["PWD"] = request.cwd
        os.execvp(os.path.expanduser(arguments[0]), arguments)
    except (OSError, ValueError) as error:
        sys.exit(f"ccnav: could not run '{command}' in {request.cwd}: {error}")


def _set_command(store: Store, command: str) -> None:
    """Save the command that opens Claude Code, if it can be run."""
    try:
        arguments: list[str] = shlex.split(command)
    except ValueError as error:
        sys.exit(f"ccnav: that command is not valid: {error}")
    if not arguments:
        sys.exit("ccnav: the command cannot be empty")
    if shutil.which(os.path.expanduser(arguments[0])) is None:
        sys.exit(
            f"ccnav: there is no program called '{arguments[0]}'. "
            "If it is an alias, write what it stands for."
        )
    store.set_command(command.strip())
    print(f"Saved. Sessions will open with: {command.strip()}")
