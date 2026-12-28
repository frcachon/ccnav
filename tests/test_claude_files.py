"""Tests for reading and writing Claude Code's files."""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import MakeSession, open_in_terminal, transcript

from ccnav import claude_files
from ccnav.claude_files import Details, OpenSession, Session


def only_session() -> Session:
    """Return the single session on disk."""
    sessions: list[Session] = claude_files.list_sessions()
    assert len(sessions) == 1
    return sessions[0]


def test_reads_the_basics(home: Path, make_session: MakeSession) -> None:
    """A normal session has everything the list needs."""
    session_id: str = make_session("work", title="Export orders", prompt="add an\nexport")
    session: Session = only_session()
    assert session.id == session_id
    assert session.name == "Export orders"
    assert session.prompt == "add an export"
    assert session.cwd == str(home / "work")
    assert session.branch == "main"
    assert not session.is_empty
    assert not session.is_from_program


def test_a_name_given_by_the_person_wins(make_session: MakeSession) -> None:
    """The last custom title beats any automatic one, whatever the order."""
    make_session(
        extra=[
            {"type": "custom-title", "customTitle": "old"},
            {"type": "custom-title", "customTitle": "mine"},
            {"type": "ai-title", "aiTitle": "automatic"},
        ]
    )
    assert only_session().name == "mine"


@pytest.mark.parametrize(
    "noise",
    [
        {"isMeta": True, "message": {"content": "generated"}},
        {"isCompactSummary": True, "message": {"content": "summary"}},
        {"origin": {"kind": "task-notification"}, "message": {"content": "done"}},
        {"message": {"content": "<local-command-stdout>ok</local-command-stdout>"}},
        {"message": {"content": "<bash-input>ls</bash-input>"}},
        {"message": {"content": "<command-name>/clear</command-name>"}},
        {"message": {"content": [{"type": "tool_result", "content": "x"}]}},
        {"message": {"content": "[Request interrupted by user]"}},
        {"message": None},
    ],
)
def test_generated_messages_are_not_prompts(make_session: MakeSession, noise: dict) -> None:
    """Only what the person typed names the session."""
    make_session(
        prompt=None,
        extra=[{"type": "user", **noise}, {"type": "user", "message": {"content": "real"}}],
    )
    session: Session = only_session()
    assert session.name == "real"
    assert claude_files.read_details(session.path) == Details(1, "real", "real")


def test_a_prompt_that_starts_with_a_tag_is_still_a_prompt(make_session: MakeSession) -> None:
    """People paste markup too."""
    make_session(prompt="<div>why is this broken?</div>")
    assert only_session().name == "<div>why is this broken?</div>"


def test_only_commands_is_empty_unless_claude_replied(make_session: MakeSession) -> None:
    """Opening Claude to run /login is not a conversation, a custom command is."""
    command: dict = {
        "type": "user",
        "message": {"content": "<command-name>/review</command-name>"},
    }
    make_session(prompt=None, extra=[command])
    assert only_session().is_empty
    reply: dict = {
        "type": "assistant",
        "message": {"id": "b", "content": [{"type": "text", "text": "Reviewing"}]},
    }
    only_session().path.unlink()
    make_session(prompt=None, extra=[command, reply])
    assert only_session().name == "/review"


def test_a_prompt_far_from_the_start_is_found(make_session: MakeSession) -> None:
    """Long automatic context before the first prompt must not make it look empty."""
    context: dict = {"type": "attachment", "content": "x" * 300_000}
    make_session(prompt=None, extra=[context, {"type": "user", "message": {"content": "late"}}])
    assert only_session().name == "late"


def test_the_date_is_the_last_message_even_behind_a_huge_entry(
    home: Path, make_session: MakeSession
) -> None:
    """The date comes from the messages, not from when the file changed."""
    session_id: str = make_session(hours=50)
    path: Path = transcript(home, "work", session_id)
    before: Session = only_session()
    with path.open("a") as file:
        file.write(json.dumps({"type": "snapshot", "content": "y" * 900_000}) + "\n")
    os.utime(path)
    assert only_session().updated == before.updated


def test_unreadable_files_are_skipped(home: Path, make_session: MakeSession) -> None:
    """Broken, foreign and subagent files do not stop the rest from loading."""
    good: str = make_session()
    folder: Path = transcript(home, "work", good).parent
    name: str = "00000000-0000-4000-8000-00000000000"
    (folder / f"{name}1.jsonl").write_bytes(b"\xff\xfenot json\n")
    (folder / f"{name}2.jsonl").write_text("")
    (folder / f"{name}3.jsonl").write_text('{"isSidechain": true, "type": "user"}\n')
    (folder / f"{name}4.jsonl").write_text("[1, 2]\n3\n")
    (folder / f"{name}5.jsonl").mkdir()
    (folder / "agent-abc.jsonl").write_text('{"type": "user"}\n')
    (folder / "memory").mkdir()
    assert only_session().id == good


def test_odd_values_do_not_break_the_reader(make_session: MakeSession) -> None:
    """Fields with unexpected types are ignored."""
    make_session(
        extra=[
            {"type": "ai-title", "aiTitle": 5, "timestamp": "yesterday", "cwd": None},
            {"type": "user", "message": {"content": [None, {"type": "text", "text": 3}]}},
        ]
    )
    assert only_session().name == "hello"


def test_text_cannot_control_the_terminal(make_session: MakeSession) -> None:
    """Colors, terminal codes and broken characters are removed."""
    make_session(title="\x1b[31mred\x1b[0m \x1b]0;title\x07and\x9b2J \ud83d done\u202e")
    assert only_session().name == "red and2J ? done"


def test_details_count_prompts_and_replies(make_session: MakeSession) -> None:
    """A reply split in several entries counts once."""
    reply: dict = {
        "type": "assistant",
        "message": {"id": "a2", "content": [{"type": "text", "text": "part"}]},
    }
    make_session(
        prompt="first",
        extra=[{"type": "user", "message": {"content": "second"}}, reply, reply],
    )
    details: Details = claude_files.read_details(only_session().path)
    assert details == Details(4, "first", "second")
    assert claude_files.read_details(Path("/nowhere")) == Details(0, None, None)


def test_rename_writes_what_claude_writes(home: Path, make_session: MakeSession) -> None:
    """Both records are appended and nothing else changes."""
    path: Path = transcript(home, "work", make_session(title="before"))
    before: str = path.read_text()
    assert claude_files.rename_session(path, "  Órdenes\n nuevas ") == "Órdenes nuevas"
    assert path.read_text().startswith(before)
    added: list[dict] = [json.loads(line) for line in path.read_text()[len(before) :].splitlines()]
    assert added == [
        {"type": "custom-title", "customTitle": "Órdenes nuevas", "sessionId": path.stem},
        {"type": "agent-name", "agentName": "Órdenes nuevas", "sessionId": path.stem},
    ]
    assert only_session().name == "Órdenes nuevas"


def test_rename_does_not_break_an_unfinished_line(home: Path, make_session: MakeSession) -> None:
    """A transcript without a final line break stays valid."""
    path: Path = transcript(home, "work", make_session())
    path.write_text(path.read_text().rstrip("\n"))
    claude_files.rename_session(path, "new")
    assert all(json.loads(line) for line in path.read_text().splitlines())


def test_rename_rejects_an_empty_name(home: Path, make_session: MakeSession) -> None:
    """Nothing is written for a blank name."""
    path: Path = transcript(home, "work", make_session())
    before: str = path.read_text()
    with pytest.raises(ValueError, match="empty"):
        claude_files.rename_session(path, " \n\x1b[0m")
    assert path.read_text() == before


def test_open_sessions_need_a_live_process(home: Path) -> None:
    """Leftover files from finished processes do not count."""
    open_in_terminal(home, "alive", os.getpid())
    finished: subprocess.Popen = subprocess.Popen([sys.executable, "-c", ""])
    finished.wait()
    open_in_terminal(home, "gone", finished.pid)
    open_in_terminal(home, "odd", 0)
    folder: Path = home / ".claude" / "sessions"
    (folder / "broken.json").write_text("{")
    (folder / "list.json").write_text("[]")
    assert claude_files.open_sessions() == {"alive": OpenSession(os.getpid(), "idle")}


@pytest.mark.parametrize(
    ("status", "working", "waiting"),
    [("busy", True, False), ("waiting", False, True), ("idle", False, False), (3, False, False)],
)
def test_what_an_open_session_is_doing(
    home: Path, status: Any, working: bool, waiting: bool
) -> None:
    """An unknown status is just an open session."""
    open_in_terminal(home, "a", os.getpid(), status)
    opened: OpenSession = claude_files.open_sessions()["a"]
    assert (opened.is_working, opened.is_waiting) == (working, waiting)


def test_only_changed_files_are_read_again(
    home: Path, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New, changed and deleted files are noticed, and the rest are not opened."""
    first: str = make_session("work", "a")
    second: str = make_session("work", "b")
    read: list[str] = []
    real: Callable[..., Session | None] = claude_files.read_session

    def spy(path: Path, folder: str) -> Session | None:
        """Take note of what is read."""
        read.append(path.stem)
        return real(path, folder)

    monkeypatch.setattr(claude_files, "read_session", spy)
    seen: claude_files.SeenFiles = {}
    before: list[Session] = claude_files.list_sessions(seen)
    assert sorted(read) == sorted([first, second])
    read.clear()
    assert claude_files.list_sessions(seen) == before
    assert read == []
    claude_files.rename_session(transcript(home, "work", first), "new name")
    third: str = make_session("work", "c")
    transcript(home, "work", second).unlink()
    names: set[str] = {item.name for item in claude_files.list_sessions(seen)}
    assert names == {"new name", "c"}
    assert sorted(read) == sorted([first, third])


def test_folder_names(home: Path) -> None:
    """Folder names follow Claude Code's rules, including very long paths."""
    assert claude_files.encode_path("/a/my_app.v2") == "-a-my-app-v2"
    assert claude_files.folder_matches("-a-b", "/a/b")
    assert not claude_files.folder_matches("-a-b-c", "/a/b")
    long: str = "/" + "x" * 250
    assert claude_files.folder_matches(claude_files.encode_path(long) + "-k3f9", long)


def test_config_dir_can_be_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code's own variable is respected."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "other"))
    assert claude_files.projects_dir() == tmp_path / "other" / "projects"
    assert claude_files.list_sessions() == []
