"""Tests for pins, protected copies and the trash."""

import os
import shutil
from pathlib import Path

import pytest
from conftest import MakeSession, transcript

from ccnav import claude_files
from ccnav import store as store_module
from ccnav.claude_files import Session
from ccnav.store import Store, TrashItem


def load(session_id: str) -> Session:
    """Return a session from disk."""
    return next(item for item in claude_files.list_sessions() if item.id == session_id)


def add_extras(home: Path, session_id: str) -> Path:
    """Give a session a file made by a subagent."""
    extra: Path = transcript(home, "work", session_id).with_suffix("") / "subagents" / "a.jsonl"
    extra.parent.mkdir(parents=True)
    extra.write_text("subagent")
    return extra


def test_choices_survive_a_restart(store: Store, make_session: MakeSession) -> None:
    """Everything is remembered, and other running copies are not overwritten."""
    session: Session = load(make_session())
    other: Store = Store()
    store.pin(session, "directory")
    other.pin(session, "global")
    store.set_collapsed(["a", "b"], True)
    store.set_collapsed(["a"], False)
    store.set_command("cc")
    state = Store().state
    assert (state.directory_pins, state.global_pins) == ({session.id}, {session.id})
    assert (state.collapsed, state.command) == ({"b"}, "cc")


def test_a_broken_state_file_is_set_aside(store: Store) -> None:
    """ccnav still opens, and the old file is kept."""
    store.state_file.write_text("{oops")
    assert Store().state.command == "claude"
    assert (store.root / "state.broken.json").read_text() == "{oops"


def test_odd_state_values_are_ignored(store: Store) -> None:
    """A state edited by hand does not break anything."""
    store.state_file.write_text('{"command": 3, "global_pins": "x", "collapsed": [1, "ok"]}')
    state = Store().state
    assert (state.command, state.global_pins, state.collapsed) == ("claude", set(), {"ok"})


def test_the_data_folder_is_private(store: Store) -> None:
    """Conversations are nobody else's business."""
    assert store.root.stat().st_mode & 0o077 == 0


def test_a_pinned_session_survives_the_cleanup(
    home: Path, store: Store, make_session: MakeSession
) -> None:
    """After Claude Code removes it, it is listed and can be put back whole."""
    session: Session = load(make_session(title="keep me", hours=900))
    extra: Path = add_extras(home, session.id)
    store.pin(session, "global")
    with session.path.open("a") as file:
        file.write('{"type":"ai-title","aiTitle":"written later"}\n')
    content: str = session.path.read_text()
    session.path.unlink()
    shutil.rmtree(session.path.with_suffix(""))

    copies: list[Session] = store.saved_copies([])
    assert [(item.id, item.name, item.saved_copy) for item in copies] == [
        (session.id, "written later", True)
    ]
    assert copies[0].updated == session.updated
    assert store.saved_copies([session.id]) == []

    path: Path = store.restore_copy(copies[0])
    assert path == session.path
    assert path.read_text() == content
    assert extra.read_text() == "subagent"
    assert path.stat().st_mtime > session.updated.timestamp() + 3600
    with pytest.raises(FileExistsError):
        store.restore_copy(copies[0])


def test_works_without_hard_links(
    store: Store, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where links are not possible, copies are refreshed on the next start."""

    def refuse(*_: object) -> None:
        """Fail like a different disk does."""
        raise OSError("cross-device link")

    monkeypatch.setattr(store_module.os, "link", refuse)
    session: Session = load(make_session())
    store.pin(session, "directory")
    copy: Path = store.copies / session.id / session.path.name
    assert not os.path.samefile(copy, session.path)
    with session.path.open("a") as file:
        file.write('{"type":"mode"}\n')
    assert store.protect_pinned([session]) == 0
    assert copy.read_bytes() == session.path.read_bytes()


def test_a_shorter_original_does_not_replace_the_copy(
    store: Store, make_session: MakeSession
) -> None:
    """A transcript that lost content is not trusted."""
    session: Session = load(make_session())
    store.pin(session, "directory")
    content: bytes = session.path.read_bytes()
    session.path.unlink()
    session.path.write_bytes(content[:20])
    store.protect_pinned([session])
    assert (store.copies / session.id / session.path.name).read_bytes() == content


def test_a_failed_copy_does_not_stop_the_others(
    store: Store, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The number of failures is reported."""
    sessions: list[Session] = [load(make_session()), load(make_session())]
    for session in sessions:
        store.pin(session, "directory")
    sessions[0].path.unlink()
    assert store.protect_pinned(sessions) == 1


def test_the_copy_goes_with_the_last_pin(store: Store, make_session: MakeSession) -> None:
    """The original is never touched by unpinning."""
    session: Session = load(make_session())
    store.pin(session, "directory")
    store.pin(session, "global")
    store.unpin(session, "directory")
    assert (store.copies / session.id).is_dir()
    store.unpin(session, "global")
    assert not (store.copies / session.id).exists()
    assert session.path.is_file()
    assert store.trash_items() == []


def test_unpinning_the_only_copy_sends_it_to_the_trash(
    store: Store, make_session: MakeSession
) -> None:
    """Nothing is lost when Claude Code already removed the original."""
    session: Session = load(make_session(title="last copy"))
    store.pin(session, "global")
    session.path.unlink()
    store.unpin(store.saved_copies([])[0], "global")
    items: list[TrashItem] = store.trash_items()
    assert [item.name for item in items] == ["last copy"]
    assert store.restore(items[0]).read_text()


def test_delete_and_restore(home: Path, store: Store, make_session: MakeSession) -> None:
    """A deleted session loses its pins and comes back with all its files."""
    session: Session = load(make_session(title="oops"))
    extra: Path = add_extras(home, session.id)
    memory: Path = session.path.parent / "memory" / "notes.md"
    memory.parent.mkdir()
    memory.write_text("keep")
    content: bytes = session.path.read_bytes()
    store.pin(session, "global")
    store.delete(session)
    assert claude_files.list_sessions() == []
    assert not extra.exists()
    assert memory.read_text() == "keep"
    assert not store.state.is_pinned(session.id)
    assert not (store.copies / session.id).exists()

    items: list[TrashItem] = store.trash_items()
    assert [(item.name, item.cwd) for item in items] == [("oops", session.cwd)]
    store.restore(items[0])
    assert session.path.read_bytes() == content
    assert extra.read_text() == "subagent"
    assert store.trash_items() == []


def test_restore_never_replaces_a_session(store: Store, make_session: MakeSession) -> None:
    """The one in the trash stays there."""
    session: Session = load(make_session())
    item: TrashItem = store.delete(session)
    session.path.write_text("newer")
    with pytest.raises(FileExistsError):
        store.restore(item)
    assert session.path.read_text() == "newer"
    assert len(store.trash_items()) == 1


def test_a_failed_delete_leaves_everything_in_place(
    home: Path, store: Store, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the second move fails, the first one is undone."""
    session: Session = load(make_session())
    extra: Path = add_extras(home, session.id)
    store.pin(session, "global")
    move = shutil.move

    def fail_on_folder(source: Path, target: Path) -> object:
        """Refuse to move the folder with the associated files."""
        if source == session.path.with_suffix(""):
            raise OSError("disk full")
        return move(source, target)

    monkeypatch.setattr(store_module.shutil, "move", fail_on_folder)
    with pytest.raises(OSError, match="disk full"):
        store.delete(session)
    assert session.path.is_file()
    assert extra.is_file()
    assert store.state.is_pinned(session.id)
    assert list(store.trash.iterdir()) == []


def test_a_failed_delete_never_discards_what_it_moved(
    home: Path, store: Store, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between disks, a move can fail after copying. That copy is kept."""
    session: Session = load(make_session())
    add_extras(home, session.id)
    move = shutil.move

    def fail_after_copying(source: Path, target: Path) -> object:
        """Copy the folder, then fail to remove the original."""
        if source == session.path.with_suffix(""):
            shutil.copytree(source, target)
            raise OSError("not permitted")
        return move(source, target)

    monkeypatch.setattr(store_module.shutil, "move", fail_after_copying)
    with pytest.raises(OSError, match="not permitted"):
        store.delete(session)
    assert session.path.is_file()
    assert [path.read_text() for path in store.trash.rglob("a.jsonl")] == ["subagent"]


def test_a_failed_restore_leaves_no_half_file(
    store: Store, make_session: MakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a full disk, the session stays in the trash and can be tried again."""

    def fill_the_disk(_: Path, target: Path) -> None:
        """Write a part and fail."""
        target.write_text("half")
        raise OSError("disk full")

    session: Session = load(make_session())
    item: TrashItem = store.delete(session)
    with monkeypatch.context() as patch:
        patch.setattr(store_module.os, "link", fill_the_disk)
        patch.setattr(store_module.shutil, "copy2", fill_the_disk)
        with pytest.raises(OSError, match="disk full"):
            store.restore(item)
    assert list(session.path.parent.iterdir()) == []
    assert store.restore(item) == session.path


def test_purge_is_final(store: Store, make_session: MakeSession) -> None:
    """Only the chosen session disappears."""
    first: TrashItem = store.delete(load(make_session(title="one")))
    store.delete(load(make_session(title="two")))
    store.purge(first)
    assert [item.name for item in store.trash_items()] == ["two"]


def test_tampered_folders_cannot_escape(store: Store, make_session: MakeSession) -> None:
    """A folder name with path tricks is ignored."""
    item: TrashItem = store.delete(load(make_session()))
    info: Path = item.place / "info.json"
    info.write_text(info.read_text().replace(item.folder, "../../elsewhere"))
    assert store.trash_items() == []
