"""End-to-end tests for CLI-only harnesses: persistent config, YOLO/auto modes, and per-user isolation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

import pytest
from starlette.testclient import TestClient

from nexttex import webbuild
from nexttex.harness import config_store, terminal_pty
from server import main as server_main
from server.context import reset_context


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


def test_all_four_harnesses_launch_in_yolo_mode_and_persist_config(tmp_path: Path, monkeypatch):
    """All 4 CLI harnesses start in no-approval mode and persist user config across restarts."""
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")
    project = tmp_path / "paper"
    state = tmp_path / "state"
    auth_home = tmp_path / "user-alice"
    project.mkdir()
    state.mkdir()
    auth_home.mkdir()

    for hid, env_var in (
        ("codex", "NEXTTEX_CODEX_BINARY"),
        ("agy", "NEXTTEX_AGY_BINARY"),
        ("claude", "NEXTTEX_CLAUDE_BINARY"),
        ("dsh", "NEXTTEX_DSH_BINARY"),
    ):
        stub = _write_exec(tmp_path / f"stub-{hid}", "#!/bin/sh\necho ok\n")
        monkeypatch.setenv(env_var, str(stub))

    # 1. CodeX: --dangerously-bypass-approvals-and-sandbox + persistent config.toml (preserves user /model)
    prep_codex = terminal_pty.build_project_cli_exec(
        "codex",
        project_root=project,
        state_dir=state,
        auth_mode="api_key",
        auth_home=auth_home,
        api_key="sk-codex-1",
        base_url="https://relay.example/v1",
        model="gpt-5-codex",
    )
    try:
        assert "--dangerously-bypass-approvals-and-sandbox" in prep_codex.argv
        assert "--model" not in prep_codex.argv
        codex_dir = auth_home / ".codex-apikey"
        cfg1 = (codex_dir / "config.toml").read_text(encoding="utf-8")
        assert 'model = "gpt-5-codex"' in cfg1
        assert 'trust_level = "trusted"' in cfg1
        assert "https://relay.example/v1" in cfg1
        # Simulate user changing model & reasoning effort inside Codex CLI TUI.
        (codex_dir / "config.toml").write_text(
            cfg1.replace('model = "gpt-5-codex"', 'model = "gpt-5.4-turbo"\nmodel_reasoning_effort = "xhigh"'),
            encoding="utf-8",
        )
    finally:
        prep_codex.cleanup()

    # Next terminal restart must keep the user's in-CLI model & reasoning effort.
    prep_codex2 = terminal_pty.build_project_cli_exec(
        "codex",
        project_root=project,
        state_dir=state,
        auth_mode="api_key",
        auth_home=auth_home,
        api_key="sk-codex-1",
        base_url="https://relay.example/v1",
        model="gpt-5-codex",
    )
    try:
        cfg2 = (auth_home / ".codex-apikey" / "config.toml").read_text(encoding="utf-8")
        assert 'model = "gpt-5.4-turbo"' in cfg2
        assert 'model_reasoning_effort = "xhigh"' in cfg2
    finally:
        prep_codex2.cleanup()

    # 2. Claude Code: --dangerously-skip-permissions + skipDangerousModePermissionPrompt + persistent settings.json
    prep_claude = terminal_pty.build_project_cli_exec(
        "claude",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=auth_home,
    )
    try:
        assert "--dangerously-skip-permissions" in prep_claude.argv
        assert "--model" not in prep_claude.argv
        claude_dir = auth_home / ".claude"
        st = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
        assert st["skipDangerousModePermissionPrompt"] is True
        cjson = json.loads((claude_dir / ".claude.json").read_text(encoding="utf-8"))
        assert cjson["hasCompletedOnboarding"] is True
        assert cjson["bypassPermissionsModeAccepted"] is True
        assert cjson["projects"][str(project.resolve())]["hasTrustDialogAccepted"] is True
        # User changes model in Claude CLI.
        st["model"] = "claude-opus-5-5"
        st["language"] = "Chinese"
        (claude_dir / "settings.json").write_text(json.dumps(st), encoding="utf-8")
    finally:
        prep_claude.cleanup()

    prep_claude2 = terminal_pty.build_project_cli_exec(
        "claude",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=auth_home,
    )
    try:
        st2 = json.loads((auth_home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        assert st2["model"] == "claude-opus-5-5"
        assert st2["language"] == "Chinese"
        assert st2["skipDangerousModePermissionPrompt"] is True
    finally:
        prep_claude2.cleanup()

    # 3. Agy: --dangerously-skip-permissions + toolPermission=always-proceed + persistent settings.json
    prep_agy = terminal_pty.build_project_cli_exec(
        "agy",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=auth_home,
    )
    try:
        assert "--dangerously-skip-permissions" in prep_agy.argv
        agy_dir = auth_home / ".gemini" / "antigravity-cli"
        agy_st = json.loads((agy_dir / "settings.json").read_text(encoding="utf-8"))
        assert agy_st["toolPermission"] == "always-proceed"
        assert str(project.resolve()) in agy_st["trustedWorkspaces"]
        agy_st["model"] = "Gemini 4 Neon"
        (agy_dir / "settings.json").write_text(json.dumps(agy_st), encoding="utf-8")
    finally:
        prep_agy.cleanup()

    prep_agy2 = terminal_pty.build_project_cli_exec(
        "agy",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=auth_home,
    )
    try:
        agy_st2 = json.loads((auth_home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
        assert agy_st2["model"] == "Gemini 4 Neon"
        assert agy_st2["toolPermission"] == "always-proceed"
    finally:
        prep_agy2.cleanup()

    # 4. DSH: DSH_PERMISSION_MODE=danger-full-access + persistent cordis.patch.yml
    prep_dsh = terminal_pty.build_project_cli_exec(
        "dsh",
        project_root=project,
        state_dir=state,
        auth_mode="api_key",
        auth_home=auth_home,
        api_key="sk-dsh-1",
        base_url="https://ds.example",
        model="deepseek-v4-pro",
    )
    try:
        assert prep_dsh.env["DSH_PERMISSION_MODE"] == "danger-full-access"
        assert config_store.read_dsh_saved_model(auth_home / ".dsh") == "deepseek-v4-pro"
        # Simulate user changing model via /model inside DSH REPL.
        config_store.prepare_dsh_config(
            auth_home / ".dsh",
            base_url="https://ds.example",
            model="deepseek-reasoner",
            force_model=True,
        )
    finally:
        prep_dsh.cleanup()

    prep_dsh2 = terminal_pty.build_project_cli_exec(
        "dsh",
        project_root=project,
        state_dir=state,
        auth_mode="api_key",
        auth_home=auth_home,
        api_key="sk-dsh-1",
        base_url="https://ds.example",
        model="deepseek-v4-pro",
    )
    try:
        # Must preserve user's in-terminal model choice rather than reverting to initial AgentSheet value.
        assert config_store.read_dsh_saved_model(auth_home / ".dsh") == "deepseek-reasoner"
    finally:
        prep_dsh2.cleanup()


def test_multiuser_harness_selection_and_no_bang_harness(tmp_path: Path, monkeypatch):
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
        alice = ctx.auth.create_user("alice@lab.edu", "Alice", "AlicePass123!", role="member")
        ctx.auth.create_user("bob@lab.edu", "Bob", "BobPass123!", role="member")

        with TestClient(server_main.app) as client:
            admin_h = _login_as(client, "admin@lab.edu", "AdminPass123!")
            alice_h = _login_as(client, "alice@lab.edu", "AlicePass123!")
            bob_h = _login_as(client, "bob@lab.edu", "BobPass123!")

            # Order & naming check: ONLY the 4 CLI harnesses + none (Bang Harness removed).
            res = client.get("/api/agent/harnesses", headers=alice_h)
            assert res.status_code == 200, res.text
            body = res.json()
            ids = [h["id"] for h in body["harnesses"]]
            assert ids == ["codex", "agy", "claude", "dsh", "none"]
            names = {h["id"]: h["name"] for h in body["harnesses"]}
            assert names["codex"] == "CodeX"
            assert names["agy"] == "Agy"
            assert names["claude"] == "Claude Code"
            assert names["dsh"] == "DSH"
            assert "Bang Harness" not in res.text
            assert body["canManageAccounts"] is True

            # Selecting retired Bang Harness (`openai`) is rejected cleanly.
            r_retired = client.put(
                "/api/agent/selection",
                headers=alice_h,
                json={"provider": "openai", "apiKey": "sk-old"},
            )
            assert r_retired.status_code == 400

            # Alice picks CodeX with personal API key + Base URL + model; Bob picks DSH.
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

            # AgentSheet model edit propagated directly to Alice's persistent Codex config.
            alice_codex_cfg = (
                tmp_path / "lab-harness-api" / "harness-auth" / alice.id / ".codex-apikey" / "config.toml"
            ).read_text(encoding="utf-8")
            assert 'model = "gpt-5-codex"' in alice_codex_cfg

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
    """Each user logs in to their own isolated CLI account and runs sandboxed project CLI WS with persistent config."""
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from nexttex.project import Registry
    from server import main as server_main
    from texbang.container import reset_context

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
        "echo \"CODEX_CLI_READY key=${OPENAI_API_KEY:-none} flags=$*\"\n"
        "grep '^model =' \"$CODEX_HOME/config.toml\" 2>/dev/null || true\n"
        "read line\n"
        "if [ \"$line\" = '/model custom-v9' ]; then\n"
        "  printf 'model = \"custom-v9\"\\n' > \"$CODEX_HOME/config.toml\"\n"
        "  echo 'SAVED_MODEL_V9'\n"
        "else\n"
        "  echo \"ECHO:$line\"\n"
        "fi\n",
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

            # 4. Interactive Project CLI WebSocket: Alice runs CodeX CLI, changes model, restarts, and sees it persisted!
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

            def run_codex_ws(input_bytes: bytes) -> str:
                with client.websocket_connect(
                    f"/api/projects/{pid}/agent/cli?provider=codex&token={alice_tok}"
                ) as ws:
                    ws.send_bytes(input_bytes)
                    collected = bytearray()
                    for _ in range(30):
                        msg = ws.receive()
                        if msg.get("bytes"):
                            collected.extend(msg["bytes"])
                        elif msg.get("text") and json.loads(msg["text"]).get("type") == "exit":
                            break
                        elif msg.get("type") == "websocket.close":
                            break
                    return collected.decode("utf-8", errors="replace")

            out1 = run_codex_ws(b"/model custom-v9\n")
            assert "CODEX_CLI_READY key=sk-alice-cli-4242" in out1
            assert "--dangerously-bypass-approvals-and-sandbox" in out1
            assert "SAVED_MODEL_V9" in out1

            # Second session MUST see the persisted model from the first terminal session!
            out2 = run_codex_ws(b"hello-latex\n")
            assert 'model = "custom-v9"' in out2
            assert "ECHO:hello-latex" in out2

            for spid, sess in list(server_main.SESSIONS.items()):
                client.portal.call(server_main._close_session, spid, sess)
    finally:
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(tmp_path / "lab-iso-after")


def test_build_project_cli_exec_binds_external_attachments_into_sandbox(tmp_path, monkeypatch):
    from nexttex.harness import terminal_pty

    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setattr(terminal_pty, "harness_binary", lambda _hid: str(fake_bin))

    proj = tmp_path / "project"
    ext_state = tmp_path / "external-state"
    auth_home = tmp_path / "auth"
    proj.mkdir()
    ext_state.mkdir()
    auth_home.mkdir()

    prepared = terminal_pty.build_project_cli_exec(
        "codex",
        project_root=proj,
        state_dir=ext_state,
        auth_mode="api_key",
        auth_home=auth_home,
        api_key="sk-test",
    )
    try:
        if prepared.sandboxed:
            joined = "\n".join(prepared.argv)
            assert str((ext_state / "attachments").resolve()) in joined
            assert str(proj.resolve() / ".nexttex" / "attachments") in joined
    finally:
        prepared.cleanup()
