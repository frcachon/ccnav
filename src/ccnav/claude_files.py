"""Read and write the files Claude Code keeps for each session.

This is the only module that knows Claude Code's on-disk format, which is
internal to Claude Code and can change in any release. Anything that cannot be
understood is skipped and left untouched.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

TAIL_BYTES: int = 65536
MAX_FOLDER_LENGTH: int = 200
MAX_TITLE_LENGTH: int = 200
MAX_PROMPT_LENGTH: int = 4000

Entry = dict[str, Any]

_SESSION_ID: re.Pattern[str] = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_ANSI: re.Pattern[str] = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)?|.)")
_CONTROL: re.Pattern[str] = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_COMMAND: re.Pattern[str] = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_NOT_A_PROMPT: re.Pattern[str] = re.compile(
    r"\s*(<(local-command-|bash-|task-notification|session-start-hook|system-reminder|tick>|goal>)"
    r"|\[Request interrupted by user)"
)


@dataclass(frozen=True)
class Session:
    """What the list needs to know about one session."""

    id: str
    folder: str
    path: Path
    cwd: str | None
    title: str | None
    prompt: str | None
    branch: str | None
    created: datetime | None
    updated: datetime
    entrypoint: str | None
    saved_copy: bool = False

    @property
    def name(self) -> str:
        """Return the text that identifies the session in the list."""
        return self.title or self.prompt or "(empty session)"

    @property
    def is_empty(self) -> bool:
        """Tell whether nothing was ever asked in the session."""
        return self.title is None and self.prompt is None

    @property
    def is_from_program(self) -> bool:
        """Tell whether a script created the session, not a person in a terminal."""
        return (self.entrypoint or "").startswith("sdk")


@dataclass(frozen=True)
class Details:
    """What the preview shows, which needs a full read of the transcript."""

    messages: int
    first_prompt: str | None
    last_prompt: str | None


@dataclass(frozen=True)
class OpenSession:
    """A session that is open in some terminal right now."""

    pid: int
    status: str | None = None

    @property
    def is_working(self) -> bool:
        """Tell whether Claude is busy with the last prompt."""
        return self.status == "busy"

    @property
    def is_waiting(self) -> bool:
        """Tell whether Claude stopped to ask something."""
        return self.status == "waiting"


SeenFiles = dict[Path, tuple[tuple[int, int], Session | None]]


def claude_dir() -> Path:
    """Return the folder where Claude Code keeps its data."""
    configured: str | None = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(configured) if configured else Path.home() / ".claude"


def projects_dir() -> Path:
    """Return the folder that holds one subfolder per project directory."""
    return claude_dir() / "projects"


def is_session_id(text: str) -> bool:
    """Tell whether the text has the shape of a session id."""
    return _SESSION_ID.fullmatch(text) is not None


def encode_path(path: str) -> str:
    """Return the project folder name Claude Code uses for a directory.

    Claude Code appends a hash to names over 200 characters. The hash is left
    out here, so use ``folder_matches`` to compare names.
    """
    encoded: str = re.sub(r"[^a-zA-Z0-9]", "-", unicodedata.normalize("NFC", path))
    return encoded[:MAX_FOLDER_LENGTH]


def folder_matches(folder: str, path: str) -> bool:
    """Tell whether a project folder belongs to a directory."""
    encoded: str = encode_path(path)
    if len(encoded) < MAX_FOLDER_LENGTH:
        return folder == encoded
    return folder == encoded or folder.startswith(f"{encoded}-")


def clean_text(text: str) -> str:
    """Remove everything that could affect the terminal, keeping line breaks."""
    printable: str = text.encode("utf-8", "replace").decode("utf-8")
    return _CONTROL.sub("", _ANSI.sub("", printable)).replace("\t", "    ").strip()


def clean_line(text: str) -> str:
    """Return the text as a single safe line."""
    return " ".join(clean_text(text).split())


def list_sessions(seen: SeenFiles | None = None) -> list[Session]:
    """Return every readable session, without repeated ids.

    ``seen`` remembers what was read, so that calling again with the same
    dictionary only reads the files that changed.
    """
    before: SeenFiles = {} if seen is None else seen
    now: SeenFiles = {}
    for path in projects_dir().glob("*/*.jsonl"):
        try:
            info: os.stat_result = path.stat()
        except OSError:
            continue
        version: tuple[int, int] = (info.st_mtime_ns, info.st_size)
        known_file: tuple[tuple[int, int], Session | None] | None = before.get(path)
        if known_file is None or known_file[0] != version:
            known_file = (version, read_session(path, path.parent.name))
        now[path] = known_file
    before.clear()
    before.update(now)
    by_id: dict[str, Session] = {}
    for _, session in now.values():
        if session is None:
            continue
        known: Session | None = by_id.get(session.id)
        if known is None or session.updated > known.updated:
            by_id[session.id] = session
    return list(by_id.values())


def read_session(path: Path, folder: str, saved_copy: bool = False) -> Session | None:
    """Read a session from the start and the end of its transcript.

    Returns ``None`` when the file is not a session or cannot be understood.
    """
    if not is_session_id(path.stem):
        return None
    try:
        with path.open("rb") as file:
            modified: float = os.fstat(file.fileno()).st_mtime
            head, prompt = _read_head(file)
            tail: list[Entry] = _read_tail(file)
    except OSError:
        return None
    if not head or head[0].get("isSidechain") is True:
        return None

    entries: list[Entry] = head + tail
    directories: list[str] = _strings(entries, "cwd")
    dates: list[datetime] = _dates(entries)
    title: str | None = _last(entries, "customTitle") or _last(entries, "aiTitle")
    branch: str | None = _last(entries, "gitBranch")
    return Session(
        id=path.stem,
        folder=folder,
        path=path,
        cwd=next(
            (item for item in directories if folder_matches(folder, item)),
            directories[0] if directories else None,
        ),
        title=(clean_line(title) or None) if title else None,
        prompt=prompt,
        branch=clean_line(branch) if branch else None,
        created=dates[0] if dates else None,
        updated=max(dates) if dates else datetime.fromtimestamp(modified, timezone.utc),
        entrypoint=next(iter(_strings(head, "entrypoint")), None),
        saved_copy=saved_copy,
    )


def read_details(path: Path) -> Details:
    """Read a whole transcript to count its messages and find its prompts."""
    prompts: list[str] = []
    replies: set[str] = set()
    try:
        with path.open("rb") as file:
            for line in file:
                if b'"user"' not in line and b'"assistant"' not in line:
                    continue
                entry: Entry | None = _parse(line)
                if entry is None:
                    continue
                prompt: str | None = _prompt(entry)
                if prompt is not None:
                    prompts.append(prompt)
                elif _is_reply(entry):
                    replies.add(str(entry["message"].get("id")))
    except OSError:
        return Details(0, None, None)
    return Details(
        messages=len(prompts) + len(replies),
        first_prompt=prompts[0] if prompts else None,
        last_prompt=prompts[-1] if prompts else None,
    )


def open_sessions() -> dict[str, OpenSession]:
    """Return the sessions open right now, by id."""
    found: dict[str, OpenSession] = {}
    for path in (claude_dir() / "sessions").glob("*.json"):
        try:
            data: Any = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        session_id: Any = data.get("sessionId")
        pid: Any = data.get("pid")
        if isinstance(session_id, str) and isinstance(pid, int) and _is_running(pid):
            status: Any = data.get("status")
            found[session_id] = OpenSession(pid, status if isinstance(status, str) else None)
    return found


def rename_session(path: Path, title: str) -> str:
    """Rename a session the way ``/rename`` does and return the final title.

    Claude Code reads ``custom-title`` in its session list and ``agent-name``
    inside the session, so both are needed.
    """
    final: str = clean_line(title)[:MAX_TITLE_LENGTH].strip()
    if not final:
        raise ValueError("The name cannot be empty")
    records: list[Entry] = [
        {"type": "custom-title", "customTitle": final, "sessionId": path.stem},
        {"type": "agent-name", "agentName": final, "sessionId": path.stem},
    ]
    lines: str = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" for record in records
    )
    with path.open("rb") as file:
        file.seek(-1, os.SEEK_END)
        separator: str = "" if file.read(1) == b"\n" else "\n"
    descriptor: int = os.open(path, os.O_WRONLY | os.O_APPEND)
    try:
        os.write(descriptor, (separator + lines).encode())
    finally:
        os.close(descriptor)
    return final


def _read_head(file: BinaryIO) -> tuple[list[Entry], str | None]:
    """Read entries up to the first prompt, leaving the file right after it.

    A session with only slash commands counts as having a prompt when Claude
    replied to them.
    """
    entries: list[Entry] = []
    command: str | None = None
    replied: bool = False
    while line := file.readline():
        entry: Entry | None = _parse(line)
        if entry is None:
            continue
        entries.append(entry)
        prompt: str | None = _prompt(entry)
        if prompt is not None and clean_line(prompt):
            return entries, clean_line(prompt)
        command = command or _command(entry)
        replied = replied or _is_reply(entry)
    return entries, command if replied else None


def _read_tail(file: BinaryIO) -> list[Entry]:
    """Read the last entries of a transcript, going back until one has a date."""
    start: int = file.tell()
    size: int = file.seek(0, os.SEEK_END)
    window: int = TAIL_BYTES
    while True:
        offset: int = max(start, size - window)
        file.seek(offset)
        if offset > start:
            file.readline()
        parsed: Iterator[Entry | None] = (_parse(line) for line in file)
        entries: list[Entry] = [entry for entry in parsed if entry is not None]
        if offset == start or _dates(entries):
            return entries
        window *= 8


def _parse(line: bytes) -> Entry | None:
    """Return a transcript line as a dictionary, or ``None`` if it is not one."""
    try:
        entry: Any = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def _strings(entries: list[Entry], key: str) -> list[str]:
    """Return the non-empty text values of a key, in order."""
    return [entry[key] for entry in entries if isinstance(entry.get(key), str) and entry[key]]


def _last(entries: list[Entry], key: str) -> str | None:
    """Return the last non-empty text value of a key."""
    values: list[str] = _strings(entries, key)
    return values[-1] if values else None


def _dates(entries: list[Entry]) -> list[datetime]:
    """Return the valid timestamps of the entries, in order."""
    dates: list[datetime] = []
    for text in _strings(entries, "timestamp"):
        try:
            date: datetime = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            continue
        dates.append(date if date.tzinfo else date.replace(tzinfo=timezone.utc))
    return dates


def _text(entry: Entry) -> str:
    """Return the text of a message, or an empty string when it has none."""
    message: Any = entry.get("message")
    content: Any = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    blocks: list[Entry] = [block for block in content if isinstance(block, dict)]
    if any(block.get("type") == "tool_result" for block in blocks):
        return ""
    return "\n".join(_strings([block for block in blocks if block.get("type") == "text"], "text"))


def _is_from_person(entry: Entry) -> bool:
    """Tell whether a user entry was not generated by Claude Code itself."""
    if entry.get("type") != "user":
        return False
    if any(entry.get(flag) is True for flag in ("isMeta", "isSidechain", "isCompactSummary")):
        return False
    origin: Any = entry.get("origin")
    kind: Any = origin.get("kind") if isinstance(origin, dict) else origin
    return kind in (None, "human")


def _prompt(entry: Entry) -> str | None:
    """Return what the person wrote in an entry, or ``None`` if it is not a prompt."""
    if not _is_from_person(entry):
        return None
    text: str = _text(entry)
    if not text.strip() or _NOT_A_PROMPT.match(text) or _COMMAND.search(text):
        return None
    return clean_text(text[:MAX_PROMPT_LENGTH])


def _command(entry: Entry) -> str | None:
    """Return the slash command an entry ran, if any."""
    if not _is_from_person(entry):
        return None
    match: re.Match[str] | None = _COMMAND.search(_text(entry))
    return clean_line(match.group(1)) or None if match else None


def _is_reply(entry: Entry) -> bool:
    """Tell whether an entry holds text written by Claude."""
    if entry.get("type") != "assistant" or entry.get("isSidechain") is True:
        return False
    return bool(_text(entry).strip())


def _is_running(pid: int) -> bool:
    """Tell whether a process of this user is alive."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
