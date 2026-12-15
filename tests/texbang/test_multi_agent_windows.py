"""Tests for multi-window Coding Agent management, persistent 24h CLI PTYs, and multi-slot DSH isolation."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nexttex.harness.config_store import persistent_dsh_web_dir
from nexttex.harness.dsh_web import DshWebInstance, DshWebManager
from nexttex.harness.pty_manager import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    ManagedPtySession,
    PtySessionManager,
)
from nexttex.harness.sandbox_exec import PreparedHarnessExec
from server import main as server_main
from server import revocation
from server.agent_windows import AgentWindowRegistry
from server.context import reset_context


class _FakePtyWS:
    """In-memory WebSocket double for exercising `ManagedPtySession.attach_websocket`."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.received_bytes = bytearray()
        self.text_events: list[dict[str, Any]] = []
        self.accepted = False
        self.closed = False

    async def accept(self) -> None:
        self.accepted = True

    async def send_bytes(self, data: bytes) -> None:
        self.received_bytes.extend(data)

    async def send_text(self, text: str) -> None:
        try:
            self.text_events.append(json.loads(text))
        except ValueError:
            pass

    async def receive(self) -> dict[str, Any]:
        return await self.incoming.get()

    async def close(self, code: int = 1000) -> None:
        self.closed = True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY required")
def test_pty_session_manager_persists_across_disconnect_replays_scrollback_and_reaps_at_24h(
    tmp_path: Path,
) -> None:
    """PTY subprocess stays alive on WS disconnect, replays output on reconnect, and dies at 24h idle or explicit close."""
    echo_script = (
        "import sys\n"
        "print('READY_BG_AGENT', flush=True)\n"
        "for line in sys.stdin:\n"
        "    text = line.strip()\n"
        "    print('GOT:' + text, flush=True)\n"
    )
    now = [1_000.0]

    class DirectPtyManager(PtySessionManager):
        async def _spawn(self, **kwargs: Any) -> ManagedPtySession:
            from nexttex.harness._pty_core import spawn_pty

            prepared = PreparedHarnessExec(
                argv=[sys.executable, "-c", echo_script],
                cwd=tmp_path,
                env=dict(os.environ),
                sandboxed=False,
            )
            master, proc = spawn_pty(
                prepared.argv,
                cwd=prepared.cwd,
                env=prepared.env,
                cols=kwargs["cols"],
                rows=kwargs["rows"],
            )
            return ManagedPtySession(
                user_scope=kwargs["user_scope"],
                project_id=kwargs["project_id"],
                window_id=kwargs["window_id"],
                harness_id=kwargs["harness_id"],
                config_fingerprint=kwargs["fingerprint"],
                master_fd=master,
                process=proc,
                prepared=prepared,
                cols=kwargs["cols"],
                rows=kwargs["rows"],
                loop=asyncio.get_running_loop(),
                clock=self._clock,
                max_scrollback_bytes=self.max_scrollback_bytes,
            )

    async def scenario() -> None:
        mgr = DirectPtyManager(
            max_per_user=4,
            idle_timeout_seconds=DEFAULT_IDLE_TIMEOUT_SECONDS,
            max_scrollback_bytes=4096,
            clock=lambda: now[0],
        )
        try:
            sess = await mgr.ensure_running(
                "alice",
                "proj-1",
                "w_001",
                harness_id="claude",
                project_root=tmp_path,
                state_dir=tmp_path,
                auth_mode="account",
                auth_home=None,
            )
            pid = sess.process.pid
            assert sess.alive()

            # 1. Attach WS #1, send input, verify echo, then disconnect WS #1.
            ws1 = _FakePtyWS()
            t1 = asyncio.create_task(sess.attach_websocket(ws1, cols=80, rows=24))
            deadline = time.monotonic() + 5.0
            while b"READY_BG_AGENT" not in ws1.received_bytes and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert b"READY_BG_AGENT" in ws1.received_bytes

            await ws1.incoming.put({"type": "websocket.receive", "bytes": b"marker-alpha\n"})
            deadline = time.monotonic() + 5.0
            while b"GOT:marker-alpha" not in ws1.received_bytes and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert b"GOT:marker-alpha" in ws1.received_bytes

            await ws1.incoming.put({"type": "websocket.disconnect"})
            await asyncio.wait_for(t1, timeout=3.0)

            # Process MUST still be alive in the background with same PID!
            assert sess.alive()
            assert sess.process.pid == pid
            assert sess.client_count() == 0

            # 2. Advance 23h 59m: still alive and NOT reaped!
            now[0] += DEFAULT_IDLE_TIMEOUT_SECONDS - 60.0
            assert await mgr.reap_idle() == []
            assert mgr.get("alice", "proj-1", "w_001") is sess

            # 3. Attach WS #2 after disconnect: replays buffered scrollback and keeps same process.
            ws2 = _FakePtyWS()
            t2 = asyncio.create_task(sess.attach_websocket(ws2, cols=100, rows=30))
            deadline = time.monotonic() + 5.0
            while b"GOT:marker-alpha" not in ws2.received_bytes and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert b"READY_BG_AGENT" in ws2.received_bytes
            assert b"GOT:marker-alpha" in ws2.received_bytes

            # Input resets the 24h idle clock!
            await ws2.incoming.put({"type": "websocket.receive", "bytes": b"marker-beta\n"})
            deadline = time.monotonic() + 5.0
            while b"GOT:marker-beta" not in ws2.received_bytes and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            await ws2.incoming.put({"type": "websocket.disconnect"})
            await asyncio.wait_for(t2, timeout=3.0)

            # 4. Advance 23h 59m after last activity: still alive.
            now[0] += DEFAULT_IDLE_TIMEOUT_SECONDS - 60.0
            assert await mgr.reap_idle() == []
            assert sess.alive()

            # 5. Advance 2 more minutes -> exceeds 24h idle -> reaped and process tree killed!
            now[0] += 120.0
            expired = await mgr.reap_idle()
            assert expired == [("alice", "proj-1", "w_001")]
            assert not sess.alive()
            assert sess.process.poll() is not None
            assert mgr.active_count("alice") == 0
        finally:
            await mgr.shutdown()

    asyncio.run(scenario())


def test_multi_slot_dsh_and_combined_per_user_cap(tmp_path: Path) -> None:
    """Multiple DSH slots in one project use isolated directories and respect combined 16-process cap."""
    auth_home = tmp_path / "user-home"
    d0 = persistent_dsh_web_dir(auth_home=auth_home, project_id="p1")
    d1 = persistent_dsh_web_dir(auth_home=auth_home, project_id="p1", slot_id="w_slot2")
    assert d0 != d1
    assert d0.name == "p1"
    assert d1.name == "p1--w_slot2"

    now = [2_000.0]
    ports = iter(range(45000, 46000))

    class FakeDshMgr(DshWebManager):
        async def _spawn(self, **kwargs: Any) -> DshWebInstance:
            port = next(ports)
            slot_id = kwargs.get("slot_id", "")
            return DshWebInstance(
                user_scope=kwargs["user_scope"],
                project_id=kwargs["project_id"],
                project_root=kwargs["project_root"],
                dsh_dir=tmp_path / f"{kwargs['project_id']}-{slot_id or 'primary'}",
                port=port,
                cookie_header=f"dsh-auth-mock={port}",
                config_fingerprint=kwargs["fingerprint"],
                process=None,
                prepared=None,
                created_at=self._clock(),
                last_active=self._clock(),
                slot_id=slot_id,
            )

    async def scenario() -> None:
        dsh_mgr = FakeDshMgr(max_per_user=16, clock=lambda: now[0])
        pty_mgr = PtySessionManager(max_per_user=16, clock=lambda: now[0])
        reg = AgentWindowRegistry(
            pty_sessions=pty_mgr,
            dsh_web=dsh_mgr,
            max_windows_per_project=4,
            max_processes_per_user=3,
            clock=lambda: now[0],
        )
        try:
            # Create 2 DSH windows in the same project -> primary slot "" and isolated slot w.id.
            w1, _ = await reg.create_window("u1", "p1", provider="dsh")
            w2, _ = await reg.create_window("u1", "p1", provider="dsh")
            assert w1["dshSlot"] == ""
            assert w2["dshSlot"] == w2["id"]

            p1_root = tmp_path / "p1"
            p1_root.mkdir()
            i1 = await dsh_mgr.ensure_running(
                "u1", "p1", project_root=p1_root, state_dir=p1_root, auth_home=auth_home, api_key="k", slot_id=""
            )
            now[0] += 10
            i2 = await dsh_mgr.ensure_running(
                "u1", "p1", project_root=p1_root, state_dir=p1_root, auth_home=auth_home, api_key="k", slot_id=w2["id"]
            )
            assert i1.port != i2.port
            assert dsh_mgr.active_count("u1") == 2

            # Closing w1 stops only primary slot ""; w2 stays alive!
            rem = await reg.close_window("u1", "p1", w1["id"])
            assert len(rem) == 1 and rem[0]["id"] == w2["id"]
            assert dsh_mgr.get("u1", "p1", slot_id="") is None
            assert dsh_mgr.get("u1", "p1", slot_id=w2["id"]) is i2

            # Spawn 2 more slots in p2 to reach combined cap=3, then enforce cap for p3 -> evicts oldest!
            p2_root = tmp_path / "p2"
            p2_root.mkdir()
            now[0] += 10
            await dsh_mgr.ensure_running(
                "u1", "p2", project_root=p2_root, state_dir=p2_root, auth_home=auth_home, api_key="k", slot_id=""
            )
            now[0] += 10
            await dsh_mgr.ensure_running(
                "u1", "p2", project_root=p2_root, state_dir=p2_root, auth_home=auth_home, api_key="k", slot_id="s2"
            )
            assert dsh_mgr.active_count("u1") == 3
            await reg.enforce_user_process_cap("u1", incoming_project_id="p3", incoming_dsh_slot="")
            assert dsh_mgr.active_count("u1") == 2
            assert dsh_mgr.get("u1", "p1", slot_id=w2["id"]) is None

            # 24h reap prunes expired windows and kills processes.
            now[0] += DEFAULT_IDLE_TIMEOUT_SECONDS + 10
            reaped = await reg.reap_idle()
            assert reaped == 2
            assert dsh_mgr.active_count("u1") == 0
        finally:
            await reg.shutdown()

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY required")
def test_multi_agent_windows_api_cap_reorder_close_isolation_and_revocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end API & WS test: 4-window cap, duplicate harnesses, reorder, close kills PID, multi-user isolation, revocation."""
    fake_cli = tmp_path / "fake-agent.py"
    fake_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "print(f'AGENT_BOOT pid={os.getpid()}', flush=True)\n"
        "for line in sys.stdin:\n"
        "    print('ECHO:' + line.strip(), flush=True)\n",
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)
    monkeypatch.setenv("NEXTTEX_CLAUDE_BINARY", str(fake_cli))
    monkeypatch.setenv("NEXTTEX_CODEX_BINARY", str(fake_cli))
    monkeypatch.setenv("NEXTTEX_FAKE_CLAUDE_AUTH", "1")
    monkeypatch.setenv("NEXTTEX_FAKE_CODEX_AUTH", "1")
    monkeypatch.setattr(server_main.SETTINGS, "provider", "claude")

    ctx = reset_context(tmp_path / "multi-win-state")
    try:
        alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
        inv_bob, _ = ctx.auth.create_invite("bob@lab.edu", created_by=alice.id)
        bob = ctx.auth.register_with_invite(inv_bob, "Bob", "BobPass123!")
        inv_carol, _ = ctx.auth.create_invite("carol@lab.edu", created_by=alice.id)
        carol = ctx.auth.register_with_invite(inv_carol, "Carol", "CarolPass123!")

        proj_dir = tmp_path / "paper-multi"
        proj_dir.mkdir()
        (proj_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
        reg_proj = server_main.REGISTRY.add(proj_dir)
        pid = reg_proj.id
        ctx.projects.register_project(pid, "paper-multi", proj_dir, owner_id=alice.id)
        ctx.projects.add_or_update_member(pid, user_id=bob.id, role="editor", added_by=alice.id)
        ctx.projects.add_or_update_member(pid, user_id=carol.id, role="viewer", added_by=alice.id)

        with TestClient(server_main.app) as client:
            # 1. Anonymous rejected.
            assert client.get(f"/api/projects/{pid}/agent/windows").status_code == 401

            # 2. Viewer (Carol) cannot list or create agent windows (requires PROJECT_WRITE).
            assert client.post(
                "/api/login", json={"email": "carol@lab.edu", "password": "CarolPass123!"}
            ).status_code == 200
            assert client.get(f"/api/projects/{pid}/agent/windows?ensure=1").status_code == 403
            assert client.post(
                f"/api/projects/{pid}/agent/windows", json={"provider": "claude"}
            ).status_code == 403

            # 3. Alice logs in, seeds initial window, and adds up to 4 (including duplicate claude).
            assert client.post(
                "/api/login", json={"email": "alice@lab.edu", "password": "AlicePass123!"}
            ).status_code == 200
            r0 = client.get(f"/api/projects/{pid}/agent/windows?ensure=1")
            assert r0.status_code == 200
            wins = r0.json()["windows"]
            assert len(wins) == 1
            w1 = wins[0]["id"]

            # Cannot close the sole remaining window.
            assert client.delete(f"/api/projects/{pid}/agent/windows/{w1}").status_code == 400

            r2 = client.post(f"/api/projects/{pid}/agent/windows", json={"provider": "codex"})
            assert r2.status_code == 200
            w2 = r2.json()["window"]["id"]

            r3 = client.post(f"/api/projects/{pid}/agent/windows", json={"provider": "claude"})
            assert r3.status_code == 200
            w3 = r3.json()["window"]["id"]
            assert r3.json()["window"]["seq"] == 2

            r4 = client.post(f"/api/projects/{pid}/agent/windows", json={"provider": "dsh"})
            assert r4.status_code == 200
            w4 = r4.json()["window"]["id"]

            # 5th window blocked with 409 Conflict!
            r5 = client.post(f"/api/projects/{pid}/agent/windows", json={"provider": "claude"})
            assert r5.status_code == 409

            # 4. Reorder persists permutation and rejects mismatched lists.
            bad_ord = client.put(
                f"/api/projects/{pid}/agent/windows/order", json={"order": [w1, w2]}
            )
            assert bad_ord.status_code == 400
            good_ord = client.put(
                f"/api/projects/{pid}/agent/windows/order", json={"order": [w4, w2, w3, w1]}
            )
            assert good_ord.status_code == 200
            assert [w["id"] for w in good_ord.json()["windows"]] == [w4, w2, w3, w1]

            # 5. Connect WS to w1 and w2: processes start and survive disconnect!
            def connect_and_echo(wid: str, provider: str, token: str) -> str:
                with client.websocket_connect(
                    f"/api/projects/{pid}/agent/cli?provider={provider}&windowId={wid}"
                ) as ws:
                    ws.send_bytes((token + "\n").encode("utf-8"))
                    buf = bytearray()
                    for _ in range(30):
                        msg = ws.receive()
                        if msg.get("bytes"):
                            buf.extend(msg["bytes"])
                            if f"ECHO:{token}".encode() in buf:
                                break
                    return buf.decode("utf-8", errors="replace")

            out_w1 = connect_and_echo(w1, "claude", "HELLO_W1")
            out_w2 = connect_and_echo(w2, "codex", "HELLO_W2")
            assert "ECHO:HELLO_W1" in out_w1
            assert "ECHO:HELLO_W2" in out_w2

            sess_w1 = server_main.PTY_SESSIONS.get(alice.id, pid, w1)
            sess_w2 = server_main.PTY_SESSIONS.get(alice.id, pid, w2)
            assert sess_w1 is not None and sess_w1.alive()
            assert sess_w2 is not None and sess_w2.alive()
            pid_w2 = sess_w2.process.pid

            # 6. Closing w2 terminates w2's process tree immediately while w1 stays alive!
            del_res = client.delete(f"/api/projects/{pid}/agent/windows/{w2}")
            assert del_res.status_code == 200
            assert [w["id"] for w in del_res.json()["windows"]] == [w4, w3, w1]
            assert server_main.PTY_SESSIONS.get(alice.id, pid, w2) is None
            assert sess_w2.process.poll() is not None
            assert pid_w2 > 0
            assert server_main.PTY_SESSIONS.get(alice.id, pid, w1) is sess_w1
            assert sess_w1.alive()

            # 7. credentialsOnly selection edit keeps w1 alive!
            sel_res = client.put(
                "/api/agent/selection",
                json={"provider": "codex", "authMode": "api_key", "apiKey": "sk-test-keep", "credentialsOnly": True},
            )
            assert sel_res.status_code == 200
            assert server_main.PTY_SESSIONS.get(alice.id, pid, w1) is sess_w1
            assert sess_w1.alive()

            # 8. Multi-user isolation: Bob (also editor!) sees ONLY his own windows and cannot touch Alice's.
            assert client.post(
                "/api/login", json={"email": "bob@lab.edu", "password": "BobPass123!"}
            ).status_code == 200
            bob_list = client.get(f"/api/projects/{pid}/agent/windows")
            assert bob_list.status_code == 200
            assert bob_list.json()["windows"] == []
            assert client.delete(f"/api/projects/{pid}/agent/windows/{w1}").status_code == 404
            assert client.patch(
                f"/api/projects/{pid}/agent/windows/{w1}", json={"provider": "codex"}
            ).status_code == 404
            with client.websocket_connect(
                f"/api/projects/{pid}/agent/cli?provider=claude&windowId={w1}"
            ) as ws:
                first = ws.receive()
                assert first.get("text") and "Agent window not found" in first["text"]
                closed = ws.receive()
                assert closed.get("type") == "websocket.close"
                assert closed.get("code") == 1008
            # Alice's process is untouched by Bob's attempts.
            assert server_main.PTY_SESSIONS.get(alice.id, pid, w1) is sess_w1
            assert sess_w1.alive()

            # 9. Revoking Alice on this project kills her background CLI PTY immediately!
            client.portal.call(
                lambda: revocation.revoke_principal(alice.id, project_id=pid, downgrade_to_readonly=True)
            )
            assert server_main.PTY_SESSIONS.get(alice.id, pid, w1) is None
            assert sess_w1.process.poll() is not None
    finally:
        asyncio.run(server_main.AGENT_WINDOWS.shutdown())
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(None)
