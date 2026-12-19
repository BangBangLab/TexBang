"""A window, a process and a durable conversation have different lifetimes."""
from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from nexttex.harness.history import History
from nexttex.harness.native_history import NativeHistory


def test_archive_is_private_and_readable_beyond_live_replay(tmp_path, monkeypatch):
    monkeypatch.setattr("nexttex.harness.history.MAX_EVENTS", 2)
    store = History(tmp_path, "alice", "draft")
    chat = store.new("codex")
    chat.save([{"type": "user", "text": "  A\n title "}, {"type": "permission", "id": "private"}])
    for i in range(6):
        chat.save([{"type": "text", "text": str(i)}])
    assert store.list()[0]["title"] == "A title"
    for user, project in (("bob", "draft"), ("alice", "another"), ("../alice", "draft")):
        other = History(tmp_path, user, project)
        assert other.load(chat.id) is None and other.list() == []
        assert other.page(chat.id) == ([], 0)
    stored = []
    cursor = 0
    while True:
        events, cursor = store.page(chat.id, before=cursor)
        assert len(events) <= 2
        stored = events + stored
        if not cursor:
            break
    assert [item["text"] for item in stored] == ["  A\n title ", *map(str, range(6))]
    assert store.load("../../history.sqlite") is None


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_a_restart_recovers_only_public_terminal_text_once(tmp_path, provider):
    first = History(tmp_path, "alice", "p")
    chat = first.new(provider)
    chat.prepare(gui=False)
    env = {}
    bindings = chat.native.bindings(env)
    assert all(path.parent == chat.native.root for path in bindings)
    assert first.root not in bindings and tmp_path not in bindings
    native_id = str(uuid.uuid4())
    if provider == "codex":
        file = chat.native.root / f"sessions/2026/08/01/rollout-start-{native_id}.jsonl"
        records = [
            {"type": "session_meta", "payload": {"id": native_id, "instructions": "private"}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "UserMessage", "content": [{"type": "text", "text": "Hello"}],
            }}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "AgentMessage", "content": [{"type": "Text", "text": "World"}],
            }}},
            {"type": "response_item", "payload": {"type": "reasoning", "text": "private"}},
        ]
    elif provider == "claude":
        file = chat.native.root / f"projects/workspace/{native_id}.jsonl"
        records = [
            {"type": "user", "message": {"content": "Hello"}},
            {"type": "assistant", "message": {"content": [
                {"type": "thinking", "text": "private"}, {"type": "text", "text": "World"},
            ]}},
            {"type": "user", "isMeta": True, "message": {"content": "private"}},
            {"type": "assistant", "isSidechain": True, "message": {"content": "private"}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "text": "private"}]}},
        ]
    else:
        (chat.native.root / f"conversations/{native_id}.db").touch()
        file = chat.native.root / f"brain/{native_id}/.system_generated/logs/transcript.jsonl"
        records = [
            {"type": "USER_INPUT", "content": "<USER_REQUEST>\nHello\n</USER_REQUEST>\nprivate"},
            {"type": "GENERIC", "content": "private"},
            {"type": "PLANNER_RESPONSE", "content": "World", "tool_calls": ["private"]},
        ]
    file.parent.mkdir(parents=True)
    file.write_text("invalid\n" + "x" * 4_200_000 + "\n" + "".join(json.dumps(r) + "\n" for r in records))
    restarted = History(tmp_path, "alice", "p")
    restarted.recover({chat.id})
    assert restarted.list() == []
    restarted.recover(set())
    restarted.recover(set())
    restored = restarted.load(chat.id)
    assert restored.resume_id == native_id
    assert restarted.page(chat.id)[0] == [{"type": "user", "text": "Hello"}, {"type": "text", "text": "World"}]
    restored.prepare(gui=True)
    assert restored.resume_id == native_id


def test_first_terminal_turn_never_adopts_a_codex_subagent(tmp_path):
    chat = History(tmp_path, "alice", "p").new("codex")
    chat.prepare(gui=False)
    folder = chat.native.root / "sessions/2026/12/19"
    folder.mkdir(parents=True)
    delegated = folder / f"rollout-child-{uuid.uuid4()}.jsonl"
    delegated.write_text(json.dumps({
        "type": "session_meta", "payload": {"source": {"subagent": {"thread_spawn": {}}}},
    }) + "\n")
    assert chat.native.locate("") == ("", None)
    key = str(uuid.uuid4())
    primary = folder / f"rollout-main-{key}.jsonl"
    primary.write_text('{"type":"session_meta","payload":{"source":"cli"}}\n'
                       '{"type":"event_msg","payload":{"type":"user_message","message":"Draft"}}\n')
    chat.finish_terminal()
    assert chat.resume_id == key
    assert chat.title == "Draft"


def test_history_never_follows_vendor_links_or_falls_back_to_another_thread(tmp_path: Path):
    store = History(tmp_path / "archive", "alice", "p")
    chat = store.new("claude")
    chat.prepare(gui=True)
    chat.native.bindings({})
    chat.native_id = str(uuid.uuid4())
    chat.save([{"type": "user", "text": "Title"}])
    outside = tmp_path / "outside"
    outside.mkdir()
    filename = f"{chat.native_id}.jsonl"
    (outside / filename).write_text('{"type":"user","message":{"content":"private"}}\n')
    projects = chat.native.root / "projects"
    (projects / "link").symlink_to(outside, target_is_directory=True)
    good = projects / "workspace"
    good.mkdir()
    (good / filename).symlink_to(outside / filename)
    (good / f"{uuid.uuid4()}.jsonl").touch()
    assert chat.native.locate(chat.native_id) == ("", None)
    assert list(chat.native.read(good / filename, 0)) == []
    with pytest.raises(ValueError, match="Original agent session"):
        chat.prepare(gui=True)
    for wrong in (str(uuid.uuid4()), "--resume", "../outside"):
        with pytest.raises(ValueError, match="unexpected conversation"):
            chat.accept_native_id(wrong)
    assert store.load(chat.id).native_id == chat.native_id
    assert store.page(chat.id)[0][0]["text"] == "Title"
    (tmp_path / "root-link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError):
        NativeHistory(tmp_path / "root-link", "claude").bindings({})
