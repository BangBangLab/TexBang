"""Offline, end-to-end tests of the browser protocol and private CLI processes."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest
from starlette.websockets import WebSocketDisconnect

from server import main as runtime
from server import revocation
from server.context import get_context

pytestmark = [
    pytest.mark.timeout(25),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX executable fixture"),
]


@pytest.fixture
def agent(monkeypatch, client, opened):
    fake = Path(__file__).resolve().parents[2] / "e2e" / "gui_harness.py"
    for name in ("CODEX", "CLAUDE", "AGY"):
        monkeypatch.setenv(f"NEXTTEX_{name}_BINARY", str(fake))
        monkeypatch.setenv(f"NEXTTEX_FAKE_{name}_AUTH", "1")
    return f"/api/projects/{opened['id']}/agent"


def configure(client, provider="codex", key="sk-only-for-testing"):
    response = client.put("/api/agent/selection", json={
        "credentialsOnly": True, "provider": provider, "authMode": "api_key", "apiKey": key,
    })
    assert response.status_code == 200, response.text


def window(client, agent, provider="codex", *, keyed=True):
    if keyed and provider != "agy":
        configure(client, provider)
    response = client.post(f"{agent}/windows", json={"provider": provider})
    assert response.status_code == 200, response.text
    win = response.json()["window"]
    assert win["surface"] == ("gui" if keyed else "terminal")
    return win["id"]


def until(socket, kind):
    events = []
    for _ in range(30):
        event = socket.receive_json()
        assert "sk-only-for-testing" not in str(event) and "private-test-id" not in str(event)
        events.append(event)
        if event["type"] == kind:
            return events
        assert event["type"] != "error", event
    pytest.fail(f"Missing {kind!r} in {events!r}")


def ready(socket):
    snapshot = socket.receive_json()
    assert snapshot["type"] == "snapshot", snapshot
    if not snapshot["ready"]:
        until(socket, "ready")
    return snapshot


def expect_closed(socket):
    # The optional model list can arrive after the ready event.
    for _ in range(3):
        event = socket.receive()
        if event["type"] == "websocket.close":
            return
        assert '"models"' in event["text"]
    pytest.fail("Agent socket remained open")


def text(events):
    return "".join(e["text"] for e in events if e["type"] == "text")


@pytest.mark.parametrize("provider", ["codex", "agy", "claude"])
def test_graphical_conversation_survives_reload_and_resets_on_request(client, agent, provider):
    wid = window(client, agent, provider)
    url = f"{agent}/gui?windowId={wid}&provider=ignored"
    with client.websocket_connect(url) as ws:
        assert ready(ws)["provider"] == provider
        ws.send_json({"type": "prompt", "text": "First paragraph", "model": "paper-large"})
        events = until(ws, "done")
        assert events[-1]["status"] == "completed"
        assert "reply 1: First paragraph" in text(events)
        if provider == "codex":
            assert "paper-large" in text(events)
            assert {"tool", "diff"} <= {e["type"] for e in events}
    with client.websocket_connect(url) as ws:
        snapshot = ready(ws)
        assert snapshot["model"] == "paper-large"
        assert "reply 1: First paragraph" in text(snapshot["events"])
        ws.send_json({"type": "prompt", "text": "Second"})
        assert "reply 2: Second" in text(until(ws, "done"))
        ws.send_json({"type": "mode", "mode": "ask"})
        ws.send_json({"type": "new"})
        until(ws, "reset")
        assert until(ws, "ready")[-1]["mode"] == "ask"
        ws.send_json({"type": "prompt", "text": "Fresh"})
        assert "reply 1: Fresh" in text(until(ws, "done"))
    with client.websocket_connect(url) as ws:
        assert "First paragraph" not in str(ready(ws))


def test_decisions_are_private_replayed_and_consumed_once(client, agent):
    wid = window(client, agent)
    other = window(client, agent)
    url = f"{agent}/gui?windowId={wid}"
    with client.websocket_connect(url) as ws:
        ready(ws)
        ws.send_json({"type": "mode", "mode": "ask"})
        ws.send_json({"type": "prompt", "text": "approval"})
        permission = until(ws, "permission")[-1]
        answer = {"type": "answer", "id": permission["id"], "value": "deny"}
    with client.websocket_connect(f"{agent}/gui?windowId={other}") as sibling:
        assert ready(sibling)["events"] == []
        sibling.send_json(answer)
        until(sibling, "error")
    with client.websocket_connect(url) as ws, client.websocket_connect(url) as viewer:
        assert permission in ready(viewer)["events"]
        assert ready(ws)["busy"]
        ws.send_json(answer)
        assert "decline" in text(until(ws, "done"))
        assert "decline" in text(until(viewer, "done"))
        viewer.send_json(answer)
        until(viewer, "error")
        ws.send_json({"type": "prompt", "text": "question"})
        question = until(ws, "question")[-1]
        ws.send_json({"type": "answer", "id": question["id"], "value": "allow",
                      "answers": {"q": "Methods"}})
        assert "Methods" in text(until(ws, "done"))
        ws.send_json({"type": "prompt", "text": "wait"})
        until(ws, "started")
        ws.send_json({"type": "prompt", "text": "overlapping"})
        until(ws, "error")
        ws.send_json({"type": "cancel"})
        assert until(ws, "done")[-1]["status"] == "interrupted"


def test_invalid_input_and_escaping_attachments_never_reach_child(client, opened, agent, tmp_path):
    state = runtime.SESSIONS[opened["id"]].project.state_dir
    uploads = state / "attachments"
    uploads.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "private.png"
    outside.write_bytes(b"Private data")
    (uploads / "outside.png").symlink_to(outside)
    wid = window(client, agent)
    with client.websocket_connect(f"{agent}/gui?windowId={wid}") as ws:
        ready(ws)
        for invalid in ("not-json", "[]", '{"method":"turn/start"}', '{"type":"prompt","text":4}'):
            ws.send_text(invalid)
            until(ws, "error")
        for path in ("../private.png", str(outside), ".nexttex/attachments/../../private.png",
                     ".nexttex/attachments/outside.png", ".nexttex/attachments/..\\private.png",
                     ".nexttex/attachments/missing.png", "main.tex"):
            ws.send_json({"type": "prompt", "text": "secret", "attachments": [path]})
            assert "Private data" not in str(until(ws, "error"))
        ws.send_json({"type": "prompt", "text": "x" * 64001})
        until(ws, "error")
        ws.send_json({"type": "prompt", "text": "Still working"})
        assert "reply 1: Still working" in text(until(ws, "done"))


def test_hosted_account_and_surface_switches_are_enforced_on_server(client, agent):
    wid = window(client, agent, keyed=False)
    uri = f"{agent}/windows/{wid}/surface"
    url = f"{agent}/gui?windowId={wid}"
    assert client.put(uri, json={"surface": "gui"}).status_code == 409
    assert client.put(uri, json={"surface": "shell"}).status_code == 400
    for invalid in (f"{agent}/gui", f"{agent}/gui?windowId=../outside", url):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(invalid):
            pytest.fail("Unregistered or ineligible socket accepted")
    configure(client)
    assert client.put(uri, json={"surface": "gui"}).json()["surface"] == "gui"
    with client.websocket_connect(url) as ws:
        ready(ws)
        assert client.put(uri, json={"surface": "terminal"}).json()["surface"] == "terminal"
        expect_closed(ws)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(url):
        pytest.fail("Stale GUI socket accepted")


def test_revoking_write_access_stops_running_gui_but_preserves_private_history(client, opened, agent):
    ctx = get_context()
    uid = ctx.auth.get_user_by_email("admin@lab.edu").id
    pid = opened["id"]
    wid = window(client, agent)
    with client.websocket_connect(f"{agent}/gui?windowId={wid}") as ws:
        ready(ws)
        ws.send_json({"type": "prompt", "text": "Recover after reauthorization"})
        until(ws, "done")
        sess = runtime.PTY_SESSIONS.get(uid, pid, wid)
        assert sess and sess.alive()
        client.portal.call(lambda: revocation.revoke_principal(
            uid, project_id=pid, downgrade_to_readonly=True,
        ))
        expect_closed(ws)
        assert not sess.alive()
        assert runtime.PTY_SESSIONS.get(uid, pid, wid) is None
        assert client.get(f"{agent}/windows").json()["windows"] == []
        # Only the revocation hook ran. The fixture retains the editor role.
        assert saved(client, agent)[0]["title"] == "Recover after reauthorization"


def test_key_rotation_retires_only_the_affected_provider(client, agent, opened):
    uid = get_context().auth.get_user_by_email("admin@lab.edu").id
    first = window(client, agent)
    second = window(client, agent, "claude")
    with (client.websocket_connect(f"{agent}/gui?windowId={first}") as codex,
          client.websocket_connect(f"{agent}/gui?windowId={second}") as claude):
        ready(codex)
        ready(claude)
        configure(client, key="new-key")
        expect_closed(codex)
        assert runtime.PTY_SESSIONS.get(uid, opened["id"], first) is None
        claude.send_json({"type": "prompt", "text": "Still connected"})
        assert "Still connected" in text(until(claude, "done"))


def test_other_members_cannot_read_or_switch_a_private_chat(client, agent, opened):
    wid = window(client, agent)
    ctx = get_context()
    uid = ctx.auth.get_user_by_email("admin@lab.edu").id
    with client.websocket_connect(f"{agent}/gui?windowId={wid}") as ws:
        ready(ws)
        ws.send_json({"type": "prompt", "text": "Private review"})
        until(ws, "done")
    key = saved(client, agent)[0]["id"]
    for role in ("editor", "viewer"):
        email = role + "@lab.edu"
        invite, _ = ctx.auth.create_invite(email, created_by=uid)
        user = ctx.auth.register_with_invite(invite, role, "MemberPass123!")
        ctx.projects.add_or_update_member(opened["id"], user_id=user.id, role=role, added_by=uid)
        assert client.post("/api/login", json={
            "email": email, "password": "MemberPass123!",
        }).status_code == 200
        response = client.put(f"{agent}/windows/{wid}/surface", json={"surface": "terminal"})
        url = f"{agent}/gui?windowId={wid}"
        expected = 403 if role == "viewer" else 404
        assert client.get(f"{agent}/history/{key}").status_code == expected
        assert client.post(f"{agent}/windows", json={
            "provider": "codex", "conversationId": key,
        }).status_code == expected
        if role == "viewer":
            assert client.get(f"{agent}/history").status_code == 403
            assert response.status_code == 403
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(url):
                pytest.fail("Read-only collaborator connected to the chat")
        else:
            assert saved(client, agent) == []
            assert response.status_code == 404
            with client.websocket_connect(url) as ws:
                assert ws.receive_json()["type"] == "error"
                expect_closed(ws)


@pytest.mark.parametrize("provider", ["codex", "agy", "claude"])
def test_controls_are_confirmed_across_browsers_and_reconnects(client, agent, provider):
    wid = window(client, agent, provider)
    url = f"{agent}/gui?windowId={wid}"

    def confirmed(socket, key, expected):
        for _ in range(5):
            event = until(socket, "models")[-1]
            if not event["switching"] and event[key] == expected:
                return event
        pytest.fail("Agent did not confirm the selection")

    with client.websocket_connect(url) as first, client.websocket_connect(url) as second:
        assert ready(first)["mode"] == "auto"
        ready(second)
        for key, value in (("mode", "ask"), ("model", "paper-large"), ("effort", "high")):
            first.send_json({"type": key, key: value})
            assert confirmed(first, key, value) == confirmed(second, key, value)
        second.send_json({"type": "prompt", "text": "check settings"})
        assert "paper-large high" in text(until(first, "done"))
        until(second, "done")
    with client.websocket_connect(url) as socket:
        state = ready(socket)
        assert state["model"] == "paper-large" and state["mode"] == "ask"
        assert state["effort"] == "high" and not state["switching"]
        socket.send_json({"type": "new"})
        until(socket, "reset")
        fresh = until(socket, "ready")[-1]
        assert (fresh["mode"], fresh["model"], fresh["effort"]) == ("ask", "paper-large", "high")
        socket.send_json({"type": "prompt", "text": "same settings"})
        assert "reply 1: same settings paper-large high" in text(until(socket, "done"))
        for key, value in (("mode", "unsafe"), ("model", "unknown"), ("effort", "unsupported")):
            socket.send_json({"type": key, key: value})
            until(socket, "error")
        socket.send_json({"type": "model", "model": "paper-small"})
        changed = confirmed(socket, "model", "paper-small")
        assert "high" not in changed["efforts"] and changed["effort"] != "high"


def test_auto_approval_needs_no_subscriber_decision_but_questions_wait(client, agent):
    wid = window(client, agent)
    with client.websocket_connect(f"{agent}/gui?windowId={wid}") as socket:
        ready(socket)
        socket.send_json({"type": "prompt", "text": "approval"})
        events = until(socket, "done")
        assert "accept" in text(events)
        assert all(event["type"] != "permission" for event in events)
        socket.send_json({"type": "prompt", "text": "question"})
        request = until(socket, "question")[-1]
        socket.send_json({"type": "mode", "mode": "ask"})
        until(socket, "error")
        socket.send_json({"type": "answer", "id": request["id"], "value": "allow",
                          "answers": {"q": "Conclusion"}})
        assert "Conclusion" in text(until(socket, "done"))


def saved(client, agent):
    response = client.get(f"{agent}/history")
    assert response.status_code == 200, response.text
    return response.json()["conversations"]


def surface(client, agent, wid, name):
    response = client.put(f"{agent}/windows/{wid}/surface", json={"surface": name})
    assert response.status_code == 200, response.text
    assert response.json()["surface"] == name


def terminal_turn(client, agent, wid, previous):
    with client.websocket_connect(f"{agent}/cli?windowId={wid}") as ws:
        output = b""
        while b"previous turns)" not in output:
            output += ws.receive_bytes()
        assert f"({previous} previous turns)".encode() in output
        ws.send_bytes(b"Terminal paragraph\r")
        while b"Received Terminal paragraph" not in output:
            output += ws.receive_bytes()


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
@pytest.mark.parametrize("gui_first", [True, False])
def test_both_views_resume_the_exact_native_conversation(client, agent, provider, gui_first):
    wid = window(client, agent, provider)
    gui = f"{agent}/gui?windowId={wid}"
    if gui_first:
        with client.websocket_connect(gui) as ws:
            ready(ws)
            ws.send_json({"type": "mode", "mode": "ask"})
            ws.send_json({"type": "prompt", "text": "GUI paragraph"})
            assert "reply 1" in text(until(ws, "done"))
    surface(client, agent, wid, "terminal")
    terminal_turn(client, agent, wid, int(gui_first))
    surface(client, agent, wid, "gui")
    with client.websocket_connect(gui) as ws:
        snapshot = ready(ws)
        assert snapshot["mode"] == ("ask" if gui_first else "auto")
        users = [e["text"] for e in snapshot["events"] if e["type"] == "user"]
        assert users == (["GUI paragraph"] if gui_first else []) + ["Terminal paragraph"]
        assert "Received Terminal paragraph" in text(snapshot["events"])
        ws.send_json({"type": "prompt", "text": "Continue"})
        assert f"reply {3 if gui_first else 2}: Continue" in text(until(ws, "done"))
    chat, = saved(client, agent)
    assert set(chat) == {"id", "provider", "title", "updated", "windowId"}
    assert chat["title"] == users[0] and chat["windowId"] == wid
    # Opening a second terminal on this thread must skip all prior GUI turns.
    surface(client, agent, wid, "terminal")
    terminal_turn(client, agent, wid, 3 if gui_first else 2)
    surface(client, agent, wid, "gui")
    with client.websocket_connect(gui) as ws:
        messages = ready(ws)["events"]
        assert [e["text"] for e in messages if e["type"] == "user"] == users + [
            "Continue", "Terminal paragraph",
        ]


def test_closing_resetting_and_retiring_processes_never_delete_history(client, agent, opened):
    wid = window(client, agent)
    with client.websocket_connect(f"{agent}/gui?windowId={wid}") as ws:
        ready(ws)
        for i in range(6):
            if i:
                ws.send_json({"type": "new"})
                until(ws, "reset")
                until(ws, "ready")
            ws.send_json({"type": "prompt", "text": f"Chapter {i}"})
            assert f"reply 1: Chapter {i}" in text(until(ws, "done"))
    history = saved(client, agent)
    assert len(history) == 6
    assert history[0]["windowId"] == wid
    assert all(item["windowId"] is None for item in history[1:])
    assert len({item["id"] for item in history}) == 6
    key = history[-1]["id"]
    request = {"provider": "codex", "conversationId": key}
    found = client.get(f"{agent}/history", params={"search": "chapter 0"}).json()
    assert found == {"conversations": [history[-1]], "more": False}
    url = f"{agent}/history/{key}"
    page = client.get(url).json()
    assert "Chapter 0" in text(page["events"]) and page["before"] == 0
    assert "Chapter 1" not in str(page)
    for bad in ("../outside", "c_" + "0" * 32, "other\\one", "..", "/tmp/a"):
        assert client.post(f"{agent}/windows", json={**request, "conversationId": bad}).status_code == 404
    assert client.get(f"{agent}/history/..%2Fprivate").status_code == 404
    assert client.post(f"{agent}/windows", json={**request, "provider": "claude"}).status_code == 404
    restored = client.post(f"{agent}/windows", json=request).json()["window"]["id"]
    assert restored != wid
    assert client.post(f"{agent}/windows", json=request).json()["window"]["id"] == restored
    assert len(client.get(f"{agent}/windows").json()["windows"]) == 2
    with client.websocket_connect(f"{agent}/gui?windowId={restored}") as ws:
        assert "Chapter 0" in text(ready(ws)["events"])
        ws.send_json({"type": "prompt", "text": "Reopened"})
        assert "reply 2: Reopened" in text(until(ws, "done"))
    assert client.delete(f"{agent}/windows/{restored}").status_code == 200
    assert len(saved(client, agent)) == 6
    assert "Reopened" in text(client.get(url).json()["events"])
    # Losing the in-memory registry models a restart or project retirement.
    client.portal.call(runtime.AGENT_WINDOWS.stop_project, opened["id"])
    assert all(item["windowId"] is None for item in saved(client, agent))
    assert client.post(f"{agent}/windows", json=request).status_code == 200
    assert "Reopened" in text(client.get(url).json()["events"])


def test_switch_requires_a_quiet_turn_and_does_not_restore_expired_decisions(client, agent):
    wid = window(client, agent)
    with client.websocket_connect(f"{agent}/gui?windowId={wid}") as ws:
        ready(ws)
        ws.send_json({"type": "mode", "mode": "ask"})
        ws.send_json({"type": "prompt", "text": "approval"})
        request = until(ws, "permission")[-1]
        response = client.put(f"{agent}/windows/{wid}/surface", json={"surface": "terminal"})
        assert response.status_code == 409
        ws.send_json({"type": "answer", "id": request["id"], "value": "deny"})
        until(ws, "done")
    chat, = saved(client, agent)
    page = client.get(f"{agent}/history/{chat['id']}").json()
    assert request["id"] not in str(page)
    assert all(e["type"] not in ("question", "permission", "answered") for e in page["events"])
