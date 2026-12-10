"""End-to-end tests for CodeX/Agy/DSH harness adapters, multi-user selection API, ACL, and slash commands."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import sys

import pytest
from starlette.testclient import TestClient

from nexttex import sandbox, webbuild
from nexttex.harness.agy_adapter import AgyHarnessAgent
from nexttex.harness.codex_adapter import CodexHarnessAgent
from nexttex.harness.dsh_adapter import DshHarnessAgent
from server import main as server_main
from server.context import get_context, reset_context


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _login_as(client: TestClient, email: str, password: str) -> dict[str, str]:
    client.cookies.clear()
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    cookie = res.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return {"Cookie": f"{server_main.COOKIE}={cookie}"}


async def _collect_turn(agent) -> list[dict]:
    events: list[dict] = []
    async for ev in agent.events():
        events.append(ev)
        if ev.get("type") == "done":
            return events
    return events


def test_codex_adapter_streaming_tools_plan_edit_and_api_key_mode(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")
    project = tmp_path / "proj"
    state = tmp_path / "state"
    project.mkdir()
    state.mkdir()
    (project / "main.tex").write_text("Hello world\n", encoding="utf-8")

    stub = _write_exec(
        tmp_path / "stub_codex.py",
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "prompt = sys.stdin.read()\n"
        "codex_home = pathlib.Path(os.environ['CODEX_HOME'])\n"
        "cfg = (codex_home / 'config.toml').read_text() if (codex_home / 'config.toml').is_file() else ''\n"
        "is_resume = len(args) >= 2 and args[1] == 'resume'\n"
        "if not is_resume:\n"
        "    print(json.dumps({'type': 'thread.started', 'thread_id': 'th_123'}), flush=True)\n"
        "    print(json.dumps({'type': 'item.started', 'item': {'id': 'r1', 'type': 'reasoning'}}), flush=True)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'id': 'r1', 'type': 'reasoning'}}), flush=True)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'id': 'p1', 'type': 'todo_list', 'items': [{'text': 'Edit main.tex', 'completed': True}]}}), flush=True)\n"
        "    print(json.dumps({'type': 'item.started', 'item': {'id': 'c1', 'type': 'command_execution', 'command': 'latexmk main.tex'}}), flush=True)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'id': 'c1', 'type': 'command_execution', 'command': 'latexmk main.tex', 'exit_code': 0, 'duration_ms': 42}}), flush=True)\n"
        "    pathlib.Path('main.tex').write_text('Hello Codex\\n', encoding='utf-8')\n"
        "    msg = f'Done with key={os.environ.get(\"OPENAI_API_KEY\", \"\")} base={\"custom.example\" in cfg}'\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'id': 'm1', 'type': 'agent_message', 'text': msg}}), flush=True)\n"
        "    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 20}}), flush=True)\n"
        "else:\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'id': 'm2', 'type': 'agent_message', 'text': f'Resumed {args[2]}'}}), flush=True)\n"
        "    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 5, 'output_tokens': 5}}), flush=True)\n",
    )
    monkeypatch.setenv("NEXTTEX_CODEX_BINARY", str(stub))

    applied: list[tuple[Path, str]] = []
    agent = CodexHarnessAgent(
        project,
        state,
        api_key="sk-codex-test",
        base_url="https://custom.example/v1",
        model="gpt-5-codex",
        auth_mode="api_key",
        apply_edit=lambda p, txt, **_kw: applied.append((p, txt)),
    )

    async def run():
        await agent.ask("Fix intro")
        ev1 = await _collect_turn(agent)
        await agent.ask("Follow up")
        ev2 = await _collect_turn(agent)
        await agent.disconnect()
        return ev1, ev2

    ev1, ev2 = asyncio.run(run())
    assert any(e.get("type") == "thinking" for e in ev1)
    assert any(e.get("type") == "thinking_end" for e in ev1)
    todo_ev = next(e for e in ev1 if e.get("type") == "tool_use" and e.get("name") == "TodoWrite")
    assert todo_ev["input"]["todos"][0]["status"] == "completed"
    bash_ev = next(e for e in ev1 if e.get("type") == "tool_use" and e.get("name") == "Bash")
    assert bash_ev["input"]["command"] == "latexmk main.tex"
    done_bash = next(e for e in ev1 if e.get("type") == "tool_done" and e.get("name") == "Bash")
    assert done_bash["ms"] == 42 and done_bash["ok"] is True
    edit_ev = next(e for e in ev1 if e.get("type") == "edit")
    assert edit_ev["path"] == "main.tex" and edit_ev["after"] == "Hello Codex\n"
    assert applied and applied[0][1] == "Hello Codex\n"
    text1 = "".join(e.get("text", "") for e in ev1 if e.get("type") == "text")
    assert "key=sk-codex-test" in text1 and "base=True" in text1

    text2 = "".join(e.get("text", "") for e in ev2 if e.get("type") == "text")
    assert "Resumed th_123" in text2
    assert agent.usage["inputTokens"] == 15


def test_agy_and_dsh_acp_adapters_render_events_and_respect_proxy(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")
    monkeypatch.setenv("TEXBANG_HARNESS_PROXY", "http://127.0.0.1:17891")

    project = tmp_path / "proj"
    state = tmp_path / "state"
    project.mkdir()
    state.mkdir()

    acp_stub = _write_exec(
        tmp_path / "stub_acp.py",
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "def send(obj): print(json.dumps(obj), flush=True)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    mid = msg.get('id')\n"
        "    method = msg.get('method')\n"
        "    if method == 'initialize':\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': 1, 'agentCapabilities': {}}})\n"
        "    elif method == 'session/new':\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {'sessionId': 'sess_acp_1', 'models': {'availableModels': [{'modelId': 'm-fast', 'name': 'Fast Model'}]}}})\n"
        "        send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'sess_acp_1', 'update': {'sessionUpdate': 'available_commands_update', 'availableCommands': [{'name': 'grill-me', 'description': 'Align plan'}]}}})\n"
        "    elif method == 'session/prompt':\n"
        "        send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'sess_acp_1', 'update': {'sessionUpdate': 'agent_thought_chunk', 'content': {'type': 'text', 'text': 'thinking'}}}})\n"
        "        send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'sess_acp_1', 'update': {'sessionUpdate': 'plan', 'entries': [{'content': 'Update tex', 'status': 'in_progress'}]}}})\n"
        "        send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'sess_acp_1', 'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'tc1', 'title': 'Read main.tex', 'kind': 'read', 'locations': [{'path': 'main.tex'}]}}})\n"
        "        send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'sess_acp_1', 'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'tc1', 'status': 'completed'}}})\n"
        "        dsh_home = os.environ.get('DSH_HOME', '')\n"
        "        patch = pathlib.Path(dsh_home, 'cordis.patch.yml').read_text() if dsh_home and pathlib.Path(dsh_home, 'cordis.patch.yml').is_file() else ''\n"
        "        info = f\"proxy={os.environ.get('http_proxy', '')} key={os.environ.get('DEEPSEEK_API_KEY', '')} has_patch={'llm-deepseek' in patch}\"\n"
        "        send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'sess_acp_1', 'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': info}}}})\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {'stopReason': 'end_turn'}})\n",
    )
    monkeypatch.setenv("NEXTTEX_AGY_BINARY", str(acp_stub))
    monkeypatch.setenv("NEXTTEX_DSH_BINARY", str(acp_stub))

    agy = AgyHarnessAgent(project, state)
    dsh = DshHarnessAgent(project, state, api_key="sk-ds-test", base_url="https://ds.example", model="deepseek-v4-pro")

    async def run():
        await agy.ask("Check intro")
        ev_agy = await _collect_turn(agy)
        models_agy = agy.available_models()
        cmds_agy = agy.slash_commands()
        await agy.disconnect()

        await dsh.ask("Check intro")
        ev_dsh = await _collect_turn(dsh)
        await dsh.disconnect()
        return ev_agy, models_agy, cmds_agy, ev_dsh

    ev_agy, models_agy, cmds_agy, ev_dsh = asyncio.run(run())

    agy_text = "".join(e.get("text", "") for e in ev_agy if e.get("type") == "text")
    assert "proxy=http://127.0.0.1:17891" in agy_text
    assert any(m["id"] == "m-fast" for m in models_agy)
    assert any(c["said"] == "grill-me" for c in cmds_agy)
    read_ev = next(e for e in ev_agy if e.get("type") == "tool_use" and e.get("name") == "Read")
    assert read_ev["input"]["file_path"] == "main.tex"
    assert any(e.get("type") == "tool_use" and e.get("name") == "TodoWrite" for e in ev_agy)

    dsh_text = "".join(e.get("text", "") for e in ev_dsh if e.get("type") == "text")
    assert "proxy= " in dsh_text  # DSH bypasses Mihomo proxy by default
    assert "key=sk-ds-test" in dsh_text
    assert "has_patch=True" in dsh_text


def test_multiuser_harness_selection_acl_and_prompts_api(tmp_path: Path, monkeypatch):
    ctx = reset_context(tmp_path / "lab-harness-api")
    managed_root = tmp_path / "managed"
    managed_root.mkdir()
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed_root)
    monkeypatch.setenv("NEXTTEX_FAKE_CODEX_AUTH", "1")
    monkeypatch.setenv("NEXTTEX_FAKE_AGY_AUTH", "1")
    monkeypatch.setenv("NEXTTEX_FAKE_CLAUDE_AUTH", "1")
    monkeypatch.setenv("NEXTTEX_FAKE_DSH_AUTH", "1")

    try:
        ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        ctx.auth.create_user("alice@lab.edu", "Alice", "AlicePass123!", role="member")
        ctx.auth.create_user("bob@lab.edu", "Bob", "BobPass123!", role="member")

        with TestClient(server_main.app) as client:
            admin_h = _login_as(client, "admin@lab.edu", "AdminPass123!")
            alice_h = _login_as(client, "alice@lab.edu", "AlicePass123!")
            bob_h = _login_as(client, "bob@lab.edu", "BobPass123!")

            # Order & naming check.
            res = client.get("/api/agent/harnesses", headers=alice_h)
            assert res.status_code == 200, res.text
            body = res.json()
            ids = [h["id"] for h in body["harnesses"]]
            assert ids == ["codex", "agy", "claude", "dsh", "openai", "none"]
            names = {h["id"]: h["name"] for h in body["harnesses"]}
            assert names["codex"] == "CodeX"
            assert names["agy"] == "Agy"
            assert names["claude"] == "Claude Code"
            assert names["dsh"] == "DSH"
            assert names["openai"] == "Bang Harness"
            # Every signed-in user manages their own completely isolated accounts.
            assert body["canManageAccounts"] is True

            # Alice picks CodeX with personal API key + Base URL; Bob picks DSH with personal key.
            r_alice = client.put(
                "/api/agent/selection",
                headers=alice_h,
                json={
                    "provider": "codex",
                    "authMode": "api_key",
                    "apiKey": "sk-alice-codex-9999",
                    "baseUrl": "https://alice.example/v1",
                    "model": "gpt-5-codex",
                },
            )
            assert r_alice.status_code == 200, r_alice.text
            assert r_alice.json()["activeProvider"] == "codex"
            assert r_alice.json()["activeAuthMode"] == "api_key"
            assert "sk-alice-codex-9999" not in r_alice.text

            r_bob = client.put(
                "/api/agent/selection",
                headers=bob_h,
                json={
                    "provider": "dsh",
                    "apiKey": "sk-bob-dsh-7777",
                    "baseUrl": "https://api.deepseek.com",
                    "model": "deepseek-v4-pro",
                },
            )
            assert r_bob.status_code == 200, r_bob.text
            assert r_bob.json()["activeProvider"] == "dsh"
            assert "sk-bob-dsh-7777" not in r_bob.text

            # Verify zero cross-user bleed.
            alice_st = client.get("/api/agent/status", headers=alice_h).json()
            bob_st = client.get("/api/agent/status", headers=bob_h).json()
            admin_st = client.get("/api/agent/status", headers=admin_h).json()
            assert alice_st["provider"] == "codex" and alice_st["keyTail"] == "9999"
            assert bob_st["provider"] == "dsh" and bob_st["keyTail"] == "7777"
            assert admin_st["provider"] != "dsh"

            # Agy rejects API key.
            r_agy_bad = client.put(
                "/api/agent/selection",
                headers=alice_h,
                json={"provider": "agy", "apiKey": "sk-not-allowed"},
            )
            assert r_agy_bad.status_code == 400

            # Member cannot apply global default, but CAN manage their own isolated accounts.
            assert client.put(
                "/api/agent/selection",
                headers=alice_h,
                json={"provider": "codex", "applyGlobal": True},
            ).status_code == 403
            assert client.post(
                "/api/agent/harnesses/codex/logout",
                headers=alice_h,
            ).status_code == 200

            # Admin CAN invoke logout (fake auth) & global selection.
            assert client.post("/api/agent/harnesses/codex/logout", headers=admin_h).status_code == 200
            admin_harnesses = client.get("/api/agent/harnesses", headers=admin_h).json()
            assert admin_harnesses["canManageAccounts"] is True

            # Prompts route returns both built-in prompts AND active harness slash commands.
            created = client.post(
                "/api/projects/create",
                headers=alice_h,
                json={"name": "HarnessPaper", "template": "blank"},
            )
            assert created.status_code == 200, created.text
            pid = created.json()["id"]
            prompts_res = client.get(f"/api/projects/{pid}/prompts", headers=alice_h)
            assert prompts_res.status_code == 200
            pbody = prompts_res.json()
            assert len(pbody["prompts"]) >= 4
            assert any(c["said"] == "plan" and c["source"] == "harness" for c in pbody["commands"])

            for spid, sess in list(server_main.SESSIONS.items()):
                client.portal.call(server_main._close_session, spid, sess)
    finally:
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(tmp_path / "lab-harness-api-after")


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY WebSocket test")
def test_per_user_account_isolation_and_cli_websockets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each user logs in to their own isolated CLI account and runs sandboxed project CLI WS."""
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from nexttex.project import Registry
    from server import main as server_main
    from texbang.container import reset_context

    # Stub Agy CLI: `acp --login` writes a token inside $HOME/.gemini/antigravity-cli/
    # so we prove Alice and Bob get completely isolated credential directories.
    fake_agy = _write_exec(
        tmp_path / "fake-agy",
        "#!/bin/sh\n"
        "if [ \"$1\" = '--version' ]; then echo '1.5.27'; exit 0; fi\n"
        "if [ \"$1\" = 'acp' ] && [ \"$2\" = '--login' ]; then\n"
        "  \"$BROWSER\" 'https://accounts.google.com/o/oauth2/auth?client_id=iso' || true\n"
        "  printf 'Paste code: '\n"
        "  read code\n"
        "  mkdir -p \"$HOME/.gemini/antigravity-cli\"\n"
        "  printf 'oauth-token-%s\\n' \"$code\" > \"$HOME/.gemini/antigravity-cli/antigravity-oauth-token\"\n"
        "  echo 'SIGNED_IN_OK'\n"
        "  exit 0\n"
        "fi\n"
        "echo 'AGY_TUI_READY'\n",
    )
    fake_codex = _write_exec(
        tmp_path / "fake-codex",
        "#!/bin/sh\n"
        "if [ \"$1\" = '--version' ]; then echo 'codex-cli 0.175.0'; exit 0; fi\n"
        "echo \"CODEX_CLI_READY key=${OPENAI_API_KEY:-none} home=$HOME\"\n"
        "read line\n"
        "echo \"ECHO:$line\"\n",
    )

    state_dir = tmp_path / "lab-iso-state"
    projects_dir = tmp_path / "lab-iso-projects"
    projects_dir.mkdir()
    monkeypatch.setenv("TEXBANG_STATE_DIR", str(state_dir))
    monkeypatch.setenv("NEXTTEX_PROJECTS", str(projects_dir))
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")
    monkeypatch.setenv("NEXTTEX_AGY_BINARY", str(fake_agy))
    monkeypatch.setenv("NEXTTEX_CODEX_BINARY", str(fake_codex))
    for fake_var in (
        "NEXTTEX_FAKE_CODEX_AUTH",
        "NEXTTEX_FAKE_AGY_AUTH",
        "NEXTTEX_FAKE_CLAUDE_AUTH",
        "NEXTTEX_FAKE_DSH_AUTH",
    ):
        monkeypatch.delenv(fake_var, raising=False)

    ctx = reset_context(state_dir)
    monkeypatch.setattr(server_main, "REGISTRY", Registry(state_dir / "projects.json"))

    def _login_cookie(client: TestClient, email: str, password: str) -> str:
        res = client.post("/api/login", json={"email": email, "password": password})
        assert res.status_code == 200, res.text
        return res.cookies[server_main.COOKIE]

    try:
        ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        alice = ctx.auth.create_user("alice@lab.edu", "Alice", "AlicePass123!", role="member")
        bob = ctx.auth.create_user("bob@lab.edu", "Bob", "BobPass123!", role="member")

        with TestClient(server_main.app) as client:
            alice_tok = _login_cookie(client, "alice@lab.edu", "AlicePass123!")
            client.cookies.clear()
            bob_tok = _login_cookie(client, "bob@lab.edu", "BobPass123!")
            client.cookies.clear()
            alice_h = {"Cookie": f"{server_main.COOKIE}={alice_tok}"}
            bob_h = {"Cookie": f"{server_main.COOKIE}={bob_tok}"}

            # Both users start completely signed out on Agy.
            def agy_state(headers: dict[str, str]) -> dict:
                items = client.get("/api/agent/harnesses", headers=headers).json()["harnesses"]
                return next(h for h in items if h["id"] == "agy")

            assert agy_state(alice_h)["accountLoggedIn"] is False
            assert agy_state(bob_h)["accountLoggedIn"] is False

            # 1. Alice signs in via real interactive CLI WebSocket.
            with client.websocket_connect(
                f"/api/agent/harnesses/agy/login/ws?token={alice_tok}"
            ) as ws:
                ws.send_text(json.dumps({"type": "resize", "cols": 90, "rows": 24}))
                ws.send_bytes(b"alice-secret-code\n")
                seen_url = ""
                exit_msg: dict = {}
                for _ in range(40):
                    msg = ws.receive()
                    if msg.get("text"):
                        data = json.loads(msg["text"])
                        if data.get("type") == "url":
                            seen_url = data["url"]
                        elif data.get("type") == "exit":
                            exit_msg = data
                            break
                    elif msg.get("type") == "websocket.close":
                        break
                assert "accounts.google.com/o/oauth2/auth" in seen_url
                assert exit_msg.get("status", {}).get("loggedIn") is True

            # Alice is signed in; Bob is STILL completely signed out!
            assert agy_state(alice_h)["accountLoggedIn"] is True
            assert agy_state(bob_h)["accountLoggedIn"] is False

            # 2. Bob signs in independently to HIS OWN Agy account.
            with client.websocket_connect(
                f"/api/agent/harnesses/agy/login/ws?token={bob_tok}"
            ) as ws:
                ws.send_bytes(b"bob-separate-code\n")
                for _ in range(40):
                    msg = ws.receive()
                    if msg.get("text") and json.loads(msg["text"]).get("type") == "exit":
                        break
                    if msg.get("type") == "websocket.close":
                        break

            assert agy_state(alice_h)["accountLoggedIn"] is True
            assert agy_state(bob_h)["accountLoggedIn"] is True
            alice_tok_file = state_dir / "harness-auth" / alice.id / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            bob_tok_file = state_dir / "harness-auth" / bob.id / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            assert "alice-secret-code" in alice_tok_file.read_text(encoding="utf-8")
            assert "bob-separate-code" in bob_tok_file.read_text(encoding="utf-8")

            # 3. Alice signs out -> ONLY Alice is cleared; Bob stays signed in.
            assert client.post("/api/agent/harnesses/agy/logout", headers=alice_h).status_code == 200
            assert agy_state(alice_h)["accountLoggedIn"] is False
            assert agy_state(bob_h)["accountLoggedIn"] is True

            # 4. Interactive Project CLI WebSocket: Alice runs CodeX CLI with her own API key; Bob (non-member) is rejected.
            client.put(
                "/api/agent/selection",
                headers=alice_h,
                json={"provider": "codex", "authMode": "api_key", "apiKey": "sk-alice-cli-4242"},
            )
            created = client.post(
                "/api/projects/create",
                headers=alice_h,
                json={"name": "CliPaper", "template": "blank"},
            )
            pid = created.json()["id"]

            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(
                    f"/api/projects/{pid}/agent/cli?provider=codex&token={bob_tok}"
                ) as ws:
                    ws.receive()

            with client.websocket_connect(
                f"/api/projects/{pid}/agent/cli?provider=codex&token={alice_tok}"
            ) as ws:
                ws.send_bytes(b"hello-latex\n")
                collected = bytearray()
                for _ in range(30):
                    msg = ws.receive()
                    if msg.get("bytes"):
                        collected.extend(msg["bytes"])
                    elif msg.get("text") and json.loads(msg["text"]).get("type") == "exit":
                        break
                    elif msg.get("type") == "websocket.close":
                        break
                decoded = collected.decode("utf-8", errors="replace")
                assert "CODEX_CLI_READY key=sk-alice-cli-4242" in decoded
                assert "ECHO:hello-latex" in decoded

            for spid, sess in list(server_main.SESSIONS.items()):
                client.portal.call(server_main._close_session, spid, sess)
    finally:
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(tmp_path / "lab-iso-after")
