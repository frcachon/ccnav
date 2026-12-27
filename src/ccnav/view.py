"""Decide which rows the list shows, and in which order."""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ccnav.claude_files import Session, encode_path, folder_matches
from ccnav.store import State

PINNED: str = "@pinned"


@dataclass(frozen=True)
class Header:
    """The title of a section."""

    key: str
    cwd: str | None
    label: str
    count: int
    collapsed: bool = False
    current: bool = False


@dataclass(frozen=True)
class SessionRow:
    """A session inside a section."""

    key: str
    session: Session


@dataclass(frozen=True)
class Note:
    """A line of help that cannot be selected. Empty text is a blank line."""

    key: str
    text: str = ""


Row = Header | SessionRow | Note


@dataclass(frozen=True)
class Group:
    """The sessions of one directory."""

    key: str
    cwd: str | None
    sessions: list[Session]
    current: bool


def display_path(path: str) -> str:
    """Return a path with the home folder shortened to ``~``."""
    home: str = str(Path.home())
    if path == home:
        return "~"
    return f"~{path[len(home) :]}" if path.startswith(home + os.sep) else path


def ago(date: datetime, now: datetime) -> str:
    """Return how long ago something happened, in a few characters."""
    seconds: int = int((now - date).total_seconds())
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 30 * 86400:
        return f"{seconds // 86400}d ago"
    local: datetime = date.astimezone()
    return f"{local:%b} {local.day}" if local.year == now.astimezone().year else f"{local:%b %Y}"


def is_hidden(session: Session, state: State) -> bool:
    """Tell whether a session stays out of the list by default."""
    if state.is_pinned(session.id):
        return False
    return session.is_empty or session.is_from_program


def group_sessions(sessions: list[Session], state: State, here: str) -> list[Group]:
    """Group sessions by directory: the current one first, then the most recent."""
    by_folder: dict[str, list[Session]] = {}
    for session in sessions:
        by_folder.setdefault(session.folder, []).append(session)
    groups: list[Group] = []
    for folder, members in by_folder.items():
        ordered: list[Session] = sorted(members, key=lambda item: item.updated, reverse=True)
        matching: list[str] = [
            item.cwd for item in ordered if item.cwd and folder_matches(folder, item.cwd)
        ]
        others: list[str] = [item.cwd for item in ordered if item.cwd]
        groups.append(
            Group(
                key=folder,
                cwd=next(iter(matching + others), None),
                sessions=sorted(ordered, key=lambda item: item.id not in state.directory_pins),
                current=folder_matches(folder, here),
            )
        )
    if not any(group.current for group in groups):
        groups.append(Group(encode_path(here), here, [], True))
    groups.sort(key=_latest, reverse=True)
    return sorted(groups, key=lambda group: not group.current)


def build_rows(sessions: list[Session], state: State, here: str, query: str = "") -> list[Row]:
    """Return the rows to show. A search ignores collapsed sections."""
    words: list[str] = _plain(query).split()
    groups: list[Group] = group_sessions(sessions, state, here)
    found: dict[str, list[Session]] = {
        group.key: [item for item in group.sessions if _matches(item, group, words)]
        for group in groups
    }
    pinned: list[Session] = sorted(
        (item for items in found.values() for item in items if item.id in state.global_pins),
        key=lambda item: item.updated,
        reverse=True,
    )
    rows: list[Row] = []
    if pinned:
        folded: bool = PINNED in state.collapsed and not words
        rows.append(Header(PINNED, None, "Pinned", len(pinned), folded))
        rows += [] if folded else [SessionRow(PINNED, item) for item in pinned]
    for group in groups:
        members: list[Session] = found[group.key]
        if words and not members:
            continue
        if rows:
            rows.append(Note(group.key))
        folded = group.key in state.collapsed and not words
        label: str = display_path(group.cwd) if group.cwd else group.key
        rows.append(Header(group.key, group.cwd, label, len(members), folded, group.current))
        if not members and not folded:
            rows.append(Note(group.key, "No sessions here yet. Press n to start one."))
        rows += [] if folded else [SessionRow(group.key, item) for item in members]
    if not rows:
        rows.append(Note("", "Nothing matches your search."))
    return rows


def _latest(group: Group) -> float:
    """Return the date of the most recent session of a group."""
    return max((item.updated.timestamp() for item in group.sessions), default=0.0)


def _plain(text: str) -> str:
    """Return text without accents or capitals, to compare it."""
    decomposed: str = unicodedata.normalize("NFD", text.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _matches(session: Session, group: Group, words: list[str]) -> bool:
    """Tell whether every searched word is in the title, prompt or directory."""
    if not words:
        return True
    directory: str = display_path(group.cwd) if group.cwd else group.key
    text: str = _plain(f"{session.name}\n{session.prompt or ''}\n{directory}")
    return all(word in text for word in words)
