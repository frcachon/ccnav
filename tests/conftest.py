"""Fake Claude Code data, so no test ever touches the real one."""

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from ccnav.claude_files import encode_path
from ccnav.store import Store

MakeSession = Callable[..., str]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point every folder ccnav uses to a temporary home."""
    folder: Path = (tmp_path / "home").resolve()
    (folder / ".claude" / "projects").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    return folder


@pytest.fixture
def store(home: Path) -> Store:
    """Return an empty store inside the temporary home."""
    return Store()


@pytest.fixture
def make_session(home: Path) -> MakeSession:
    """Return a function that writes a session and returns its id."""

    def make(
        directory: str = "work",
        title: str | None = None,
        prompt: str | None = "hello",
        hours: float = 1,
        entrypoint: str = "cli",
        extra: list[dict[str, Any]] | None = None,
    ) -> str:
        """Write a transcript with one question and its answer."""
        cwd: Path = home / directory
        cwd.mkdir(parents=True, exist_ok=True)
        session_id: str = str(uuid.uuid4())
        date: datetime = datetime.now(timezone.utc) - timedelta(hours=hours)
        common: dict[str, Any] = {
            "cwd": str(cwd),
            "gitBranch": "main",
            "entrypoint": entrypoint,
            "isSidechain": False,
            "timestamp": date.isoformat().replace("+00:00", "Z"),
        }
        entries: list[dict[str, Any]] = [{"type": "mode", "mode": "auto"}]
        if prompt is not None:
            entries += [
                {**common, "type": "user", "message": {"content": prompt}},
                {
                    **common,
                    "type": "assistant",
                    "message": {"id": "a1", "content": [{"type": "text", "text": "Hi"}]},
                },
            ]
        if title is not None:
            entries.append({"type": "ai-title", "aiTitle": title})
        entries += [{**common, **entry} for entry in extra or []]
        path: Path = transcript(home, directory, session_id)
        path.parent.mkdir(exist_ok=True)
        path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        return session_id

    return make


def transcript(home: Path, directory: str, session_id: str) -> Path:
    """Return where Claude Code keeps the transcript of a session."""
    folder: str = encode_path(str(home / directory))
    return home / ".claude" / "projects" / folder / f"{session_id}.jsonl"


def open_in_terminal(home: Path, session_id: str, pid: int, status: str = "idle") -> None:
    """Mark a session as open in a process."""
    folder: Path = home / ".claude" / "sessions"
    folder.mkdir(exist_ok=True)
    data: dict[str, Any] = {"pid": pid, "sessionId": session_id, "status": status}
    (folder / f"{pid}.json").write_text(json.dumps(data))
