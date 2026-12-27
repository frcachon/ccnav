"""Keep what belongs to ccnav: pins, protected copies and the trash."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from ccnav.claude_files import Session, is_session_id, projects_dir, read_session

Scope = Literal["directory", "global"]

DEFAULT_COMMAND: str = "claude"


@dataclass
class State:
    """The choices ccnav remembers between runs."""

    command: str = DEFAULT_COMMAND
    directory_pins: set[str] = field(default_factory=set)
    global_pins: set[str] = field(default_factory=set)
    collapsed: set[str] = field(default_factory=set)

    def pins(self, scope: Scope) -> set[str]:
        """Return the pinned session ids of a scope."""
        return self.global_pins if scope == "global" else self.directory_pins

    def is_pinned(self, session_id: str) -> bool:
        """Tell whether a session has any pin."""
        return session_id in self.directory_pins or session_id in self.global_pins


@dataclass(frozen=True)
class TrashItem:
    """A deleted session that can still be restored."""

    place: Path
    session_id: str
    folder: str
    name: str
    cwd: str | None
    deleted: datetime


def data_dir() -> Path:
    """Return the folder where ccnav keeps its own data."""
    configured: str | None = os.environ.get("XDG_DATA_HOME")
    base: Path = Path(configured) if configured else Path.home() / ".local" / "share"
    return base / "ccnav"


class Store:
    """Everything ccnav writes outside Claude Code's folder."""

    def __init__(self, root: Path | None = None) -> None:
        """Open the store, creating its private folder if needed."""
        self.root: Path = root or data_dir()
        self.copies: Path = self.root / "pinned"
        self.trash: Path = self.root / "trash"
        self.state_file: Path = self.root / "state.json"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state: State = self._load()

    def set_command(self, command: str) -> None:
        """Remember the command that opens Claude Code."""
        self._change(lambda state: setattr(state, "command", command))

    def set_collapsed(self, keys: Iterable[str], collapsed: bool) -> None:
        """Remember which sections are collapsed."""
        targets: set[str] = set(keys)

        def change(state: State) -> None:
            """Add or remove the sections."""
            state.collapsed = state.collapsed | targets if collapsed else state.collapsed - targets

        self._change(change)

    def pin(self, session: Session, scope: Scope) -> None:
        """Pin a session and keep a copy that outlives Claude Code's cleanup."""
        self._change(lambda state: state.pins(scope).add(session.id))
        self.protect(session)

    def unpin(self, session: Session, scope: Scope) -> None:
        """Remove a pin, and the protected copy when it was the last one.

        A copy that is all that remains of the session goes to the trash.
        """
        self._change(lambda state: state.pins(scope).discard(session.id))
        if self.state.is_pinned(session.id):
            return
        if session.saved_copy:
            self.delete(session)
            return
        self._drop_copy(session.id)

    def protect(self, session: Session) -> None:
        """Bring the protected copy of a session up to date."""
        if session.saved_copy:
            return
        place: Path = self.copies / session.id
        place.mkdir(parents=True, exist_ok=True, mode=0o700)
        _write_json(place / "info.json", {"folder": session.folder})
        for source, relative in _session_files(session.path):
            _mirror(source, place / relative)

    def protect_pinned(self, sessions: Iterable[Session]) -> int:
        """Bring every protected copy up to date and return how many failed."""
        failed: int = 0
        for session in sessions:
            if not self.state.is_pinned(session.id):
                continue
            try:
                self.protect(session)
            except OSError:
                failed += 1
        return failed

    def saved_copies(self, existing: Iterable[str]) -> list[Session]:
        """Return the pinned sessions that only exist as a protected copy."""
        present: set[str] = set(existing)
        found: list[Session] = []
        for place in _folders(self.copies):
            session_id: str = place.name
            if session_id in present or not self.state.is_pinned(session_id):
                continue
            folder: Any = _read_json(place / "info.json").get("folder")
            if not _is_folder_name(folder):
                continue
            session: Session | None = read_session(
                place / f"{session_id}.jsonl", folder, saved_copy=True
            )
            if session is not None:
                found.append(session)
        return found

    def restore_copy(self, session: Session) -> Path:
        """Put a protected copy back where Claude Code looks for it."""
        return _put_back(self.copies / session.id, session.id, session.folder)

    def delete(self, session: Session) -> TrashItem:
        """Move a session to the trash and remove its pins."""
        now: datetime = datetime.now(timezone.utc)
        self.trash.mkdir(parents=True, exist_ok=True, mode=0o700)
        place: Path = Path(tempfile.mkdtemp(prefix=f"{session.id}.", dir=self.trash))
        _write_json(
            place / "info.json",
            {
                "id": session.id,
                "folder": session.folder,
                "name": session.name,
                "cwd": session.cwd,
                "deleted": now.isoformat(),
            },
        )
        moved: list[tuple[Path, Path]] = []
        try:
            for source in (session.path, session.path.with_suffix("")):
                if not source.exists():
                    continue
                shutil.move(source, place / source.name)
                moved.append((source, place / source.name))
        except OSError:
            for source, target in reversed(moved):
                shutil.move(target, source)
            with contextlib.suppress(OSError):
                (place / "info.json").unlink()
                place.rmdir()
            raise

        def change(state: State) -> None:
            """Forget both pins."""
            state.directory_pins.discard(session.id)
            state.global_pins.discard(session.id)

        self._change(change)
        self._drop_copy(session.id)
        return TrashItem(place, session.id, session.folder, session.name, session.cwd, now)

    def trash_items(self) -> list[TrashItem]:
        """Return the deleted sessions, the most recent first."""
        items: list[TrashItem] = []
        for place in _folders(self.trash):
            info: dict[str, Any] = _read_json(place / "info.json")
            session_id: str = str(info.get("id"))
            folder: Any = info.get("folder")
            if not is_session_id(session_id) or not _is_folder_name(folder):
                continue
            if not (place / f"{session_id}.jsonl").is_file():
                continue
            try:
                deleted: datetime = datetime.fromisoformat(str(info.get("deleted")))
            except ValueError:
                continue
            cwd: Any = info.get("cwd")
            items.append(
                TrashItem(
                    place=place,
                    session_id=session_id,
                    folder=folder,
                    name=str(info.get("name")),
                    cwd=cwd if isinstance(cwd, str) else None,
                    deleted=deleted,
                )
            )
        return sorted(items, key=lambda item: item.deleted, reverse=True)

    def restore(self, item: TrashItem) -> Path:
        """Put a deleted session back in its project."""
        path: Path = _put_back(item.place, item.session_id, item.folder)
        shutil.rmtree(item.place)
        return path

    def purge(self, item: TrashItem) -> None:
        """Delete a session for good."""
        shutil.rmtree(item.place)

    def _drop_copy(self, session_id: str) -> None:
        """Remove the protected copy of a session, if there is one."""
        place: Path = self.copies / session_id
        if is_session_id(session_id) and place.is_dir():
            shutil.rmtree(place)

    def _load(self) -> State:
        """Read the saved state, setting aside a file that cannot be read."""
        if not self.state_file.exists():
            return State()
        data: dict[str, Any] = _read_json(self.state_file)
        if not data:
            os.replace(self.state_file, self.state_file.with_suffix(".broken.json"))
            return State()
        command: Any = data.get("command")
        return State(
            command=command if isinstance(command, str) and command else DEFAULT_COMMAND,
            directory_pins=_string_set(data.get("directory_pins")),
            global_pins=_string_set(data.get("global_pins")),
            collapsed=_string_set(data.get("collapsed")),
        )

    def _change(self, change: Callable[[State], object]) -> None:
        """Apply a change on top of the latest saved state and save it."""
        state: State = self._load()
        change(state)
        _write_json(
            self.state_file,
            {
                "command": state.command,
                "directory_pins": sorted(state.directory_pins),
                "global_pins": sorted(state.global_pins),
                "collapsed": sorted(state.collapsed),
            },
        )
        self.state = state


def _session_files(transcript: Path) -> list[tuple[Path, Path]]:
    """Return a session's files with their paths relative to the project folder."""
    files: list[Path] = [transcript]
    extras: Path = transcript.with_suffix("")
    if extras.is_dir():
        files += [path for path in extras.rglob("*") if path.is_file() and not path.is_symlink()]
    return [(path, path.relative_to(transcript.parent)) for path in files]


def _mirror(source: Path, target: Path) -> None:
    """Make the target the same file as the source.

    A source that got shorter is not trusted, so the existing copy is kept.
    """
    if target.exists():
        original: os.stat_result = source.stat()
        copy: os.stat_result = target.stat()
        if os.path.samestat(original, copy) or original.st_size < copy.st_size:
            return
        if original.st_size == copy.st_size and original.st_mtime == copy.st_mtime:
            return
    _place(source, target)


def _place(source: Path, target: Path) -> None:
    """Hard link a file, or copy it where links are not possible.

    The target appears complete or not at all.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path = target.with_name(f".{target.name}.new")
    temporary.unlink(missing_ok=True)
    try:
        try:
            os.link(source, temporary)
        except OSError:
            shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _put_back(place: Path, session_id: str, folder: str) -> Path:
    """Place a kept session in its project without replacing any file.

    The transcript gets today's date so Claude Code does not clean it up again.
    """
    project: Path = projects_dir() / folder
    transcript: Path = project / f"{session_id}.jsonl"
    if transcript.exists():
        raise FileExistsError("A session with the same id is already there")
    project.mkdir(parents=True, exist_ok=True)
    files: list[tuple[Path, Path]] = _session_files(place / transcript.name)
    for source, relative in reversed(files):
        target: Path = project / relative
        if not target.exists():
            _place(source, target)
    os.utime(transcript)
    return transcript


def _folders(parent: Path) -> list[Path]:
    """Return the subfolders of a folder that may not exist."""
    if not parent.is_dir():
        return []
    return [path for path in parent.iterdir() if path.is_dir()]


def _is_folder_name(value: Any) -> bool:
    """Tell whether a value names a single folder, with no path tricks."""
    return isinstance(value, str) and value not in ("", ".", "..") and Path(value).name == value


def _string_set(value: Any) -> set[str]:
    """Return the text items of a list, ignoring anything else."""
    return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()


def _read_json(path: Path) -> dict[str, Any]:
    """Return a JSON object, or an empty one when it cannot be read."""
    try:
        data: Any = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Write a JSON file in one step, so a crash never leaves half a file."""
    temporary: Path = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)
