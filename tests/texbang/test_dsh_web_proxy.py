"""Tests for sandboxed DSH WebUI config seeding, lifecycle manager, and HTTP/WS reverse proxy."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
import pytest
from starlette.testclient import TestClient

from nexttex.harness.config_store import (
    persistent_dsh_web_dir,
    prepare_dsh_web_config,
    seed_dsh_web_workspace,
)
from nexttex.harness.dsh_web import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_PER_USER,
    DshWebInstance,
    DshWebManager,
)
from nexttex.harness.registry import harness_binary
from server import main as server_main
from server.context import reset_context


def test_seed_dsh_web_workspace_and_config_preservation(tmp_path: Path) -> None:
    auth_home = tmp_path / "user-home"
    proj = tmp_path / "paper-a"
    proj.mkdir()

    dsh_dir = persistent_dsh_web_dir(auth_home=auth_home, project_id="proj_123")
    assert dsh_dir == (auth_home / ".dsh" / "projects" / "proj_123").resolve()

    prepare_dsh_web_config(dsh_dir, project_root=proj, model="deepseek-v4-pro")

    ws_file = dsh_dir / "storages" / "workspace.json"
    ws = json.loads(ws_file.read_text(encoding="utf-8"))
    assert ws["unit"] == {"name": "workspace", "version": 2}
    assert ws["global"]["initialized"] is True
    assert ws["global"]["defaultWorkspaceId"] == "texbang-project"
    assert ws["tables"]["workspaces"]["texbang-project"]["path"] == str(proj.resolve())
    assert ws["tables"]["workspaces"]["texbang-project"]["title"] == "paper-a"

    # Simulate user adding a session inside DSH WebUI; re-seeding must preserve it.
    ws["tables"]["workspaces"]["texbang-project"]["sessionIds"] = ["sess-1"]
    ws_file.write_text(json.dumps(ws), encoding="utf-8")
    seed_dsh_web_workspace(dsh_dir, proj)
    ws_after = json.loads(ws_file.read_text(encoding="utf-8"))
    assert ws_after["tables"]["workspaces"]["texbang-project"]["sessionIds"] == ["sess-1"]

    # Simulate user adding another plugin override inside DSH WebUI Settings;
    # explicit model update must preserve custom plugin settings.
    patch_file = dsh_dir / "profiles" / "web" / "cordis.patch.yml"
    assert "deepseek-v4-pro" in patch_file.read_text(encoding="utf-8")
    patch_file.write_text(
        patch_file.read_text(encoding="utf-8")
        + "\n- id: custom-ui-pref\n  config:\n    theme: dark\n",
        encoding="utf-8",
    )

    # Non-forced prepare must NOT overwrite user's existing model choice.
    prepare_dsh_web_config(dsh_dir, project_root=proj, model="deepseek-flash", force_model=False)
    text_keep = patch_file.read_text(encoding="utf-8")
    assert "deepseek-v4-pro" in text_keep
    assert "custom-ui-pref" in text_keep

    # Forced prepare updates only agent-default-model while keeping custom-ui-pref.
    prepare_dsh_web_config(dsh_dir, project_root=proj, model="deepseek-reasoner", force_model=True)
    text_updated = patch_file.read_text(encoding="utf-8")
    assert "deepseek-reasoner" in text_updated
    assert "deepseek-v4-pro" not in text_updated
    assert "custom-ui-pref" in text_updated


def test_dsh_web_manager_defaults_16_projects_and_24h_idle_and_lru_eviction(tmp_path: Path) -> None:
    assert DEFAULT_MAX_PER_USER == 16
    assert DEFAULT_IDLE_TIMEOUT_SECONDS == 24 * 60 * 60

    now = [1_000.0]
    spawned_ports = iter(range(41000, 42000))
    stopped_keys: list[tuple[str, str]] = []

    class FakeDshWebManager(DshWebManager):
        async def _spawn(self, **kwargs: Any) -> DshWebInstance:
            port = next(spawned_ports)
            return DshWebInstance(
                user_scope=kwargs["user_scope"],
                project_id=kwargs["project_id"],
                project_root=kwargs["project_root"],
                dsh_dir=tmp_path / kwargs["project_id"],
                port=port,
                cookie_header=f"dsh-auth-mock=cookie-{port}",
                config_fingerprint=kwargs["fingerprint"],
                process=None,
                prepared=None,
                created_at=self._clock(),
                last_active=self._clock(),
                sandboxed=True,
            )

    async def scenario() -> None:
        mgr = FakeDshWebManager(clock=lambda: now[0])
        assert mgr.max_per_user == 16
        assert mgr.idle_timeout_seconds == 86400.0

        # Track evictions via monkeypatch on _terminate_instance? Use local helper instead.
        import nexttex.harness.dsh_web as dsh_web_mod

        orig_term = dsh_web_mod._terminate_instance

        async def _record_term(inst: DshWebInstance) -> None:
            stopped_keys.append(inst.key)
            await orig_term(inst)

        dsh_web_mod._terminate_instance = _record_term
        try:
            # Open 16 distinct projects for user-1 -> all 16 stay alive!
            for idx in range(16):
                now[0] += 10.0
                p = tmp_path / f"p{idx}"
                p.mkdir(exist_ok=True)
                await mgr.ensure_running(
                    "user-1",
                    f"proj-{idx}",
                    project_root=p,
                    state_dir=tmp_path / f"s{idx}",
                    auth_home=tmp_path / "auth-u1",
                    api_key="sk-u1",
                )
            assert mgr.active_count("user-1") == 16
            assert stopped_keys == []

            # Touch proj-0 so proj-1 becomes the least-recently-active instance.
            now[0] += 5.0
            mgr.touch("user-1", "proj-0")

            # Opening a 17th project evicts ONLY proj-1 (LRU), keeping 16 total.
            now[0] += 5.0
            p16 = tmp_path / "p16"
            p16.mkdir()
            await mgr.ensure_running(
                "user-1",
                "proj-16",
                project_root=p16,
                state_dir=tmp_path / "s16",
                auth_home=tmp_path / "auth-u1",
                api_key="sk-u1",
            )
            assert mgr.active_count("user-1") == 16
            assert stopped_keys == [("user-1", "proj-1")]
            assert mgr.get("user-1", "proj-0") is not None
            assert mgr.get("user-1", "proj-1") is None
            assert mgr.get("user-1", "proj-16") is not None

            # Changing API key for proj-0 recycles ONLY proj-0.
            before_port = mgr.get("user-1", "proj-0").port
            inst_new = await mgr.ensure_running(
                "user-1",
                "proj-0",
                project_root=tmp_path / "p0",
                state_dir=tmp_path / "s0",
                auth_home=tmp_path / "auth-u1",
                api_key="sk-u1-rotated",
            )
            assert inst_new.port != before_port
            assert ("user-1", "proj-0") in stopped_keys

            # Advance 23h 59m -> nothing reaped yet!
            now[0] += (24 * 60 * 60) - 600
            mgr.touch("user-1", "proj-16")
            reaped_early = await mgr.reap_idle()
            assert reaped_early == 0
            assert mgr.active_count("user-1") == 16

            # Advance another 15 minutes -> older 15 instances hit >= 24h idle and are reaped,
            # while recently touched proj-16 stays alive!
            now[0] += 900
            reaped_24h = await mgr.reap_idle()
            assert reaped_24h == 15
            assert mgr.active_count("user-1") == 1
            assert mgr.get("user-1", "proj-16") is not None

            await mgr.shutdown()
            assert mgr.active_count() == 0
        finally:
            dsh_web_mod._terminate_instance = orig_term

    asyncio.run(scenario())


def _start_mock_dsh_upstream():
    """Spin up a real loopback FastAPI/uvicorn mock DSH server (HTTP + WebSocket)."""
    import socket
    import uvicorn

    seen: list[dict[str, Any]] = []
    mock_app = FastAPI()

    @mock_app.get("/")
    async def mock_index(request: Request):
        seen.append({
            "path": "/",
            "host": request.headers.get("host"),
            "cookie": request.headers.get("cookie"),
            "origin": request.headers.get("origin"),
            "sec_fetch_site": request.headers.get("sec-fetch-site"),
        })
        resp = HTMLResponse("<!doctype html><title>Mock DSH Web</title><div id='root'>ok</div>")
        resp.headers["set-cookie"] = "dsh-auth-leak=should-not-reach-browser; Path=/"
        resp.headers["x-frame-options"] = "DENY"
        return resp

    @mock_app.post("/api/echo")
    async def mock_echo(request: Request):
        payload = await request.json()
        return JSONResponse({
            "echo": payload,
            "cookie": request.headers.get("cookie"),
            "host": request.headers.get("host"),
            "origin": request.headers.get("origin"),
        })

    @mock_app.get("/redirect-me")
    async def mock_redirect():
        return RedirectResponse("/after-redirect", status_code=302)

    @mock_app.websocket("/api/ws")
    async def mock_ws(ws: WebSocket):
        seen.append({
            "path": "/api/ws",
            "cookie": ws.headers.get("cookie"),
            "host": ws.headers.get("host"),
        })
        await ws.accept()
        msg = await ws.receive_text()
        await ws.send_text(f"pong:{msg}")
        await ws.close()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(mock_app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "Mock DSH upstream failed to start"
    return port, seen, server, thread


def test_dsh_web_http_and_ws_proxy_enforces_acl_and_isolates_cookies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, seen, mock_server, thread = _start_mock_dsh_upstream()
    ctx = reset_context(tmp_path / "dsh-proxy-state")

    async def fake_spawn(self, **kwargs: Any) -> DshWebInstance:
        return DshWebInstance(
            user_scope=kwargs["user_scope"],
            project_id=kwargs["project_id"],
            project_root=kwargs["project_root"],
            dsh_dir=tmp_path / "fake-dsh-dir",
            port=port,
            cookie_header="dsh-auth-server=secret-upstream-cookie",
            config_fingerprint=kwargs["fingerprint"],
            process=None,
            prepared=None,
            created_at=time.monotonic(),
            last_active=time.monotonic(),
            sandboxed=True,
        )

    monkeypatch.setattr(DshWebManager, "_spawn", fake_spawn)

    try:
        admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        raw_token, _invite = ctx.auth.create_invite("viewer@lab.edu", created_by=admin.id)
        viewer = ctx.auth.register_with_invite(raw_token, "Viewer", "ViewerPass123!")

        proj_dir = tmp_path / "proj-latex"
        proj_dir.mkdir()
        (proj_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
        registered = server_main.REGISTRY.add(proj_dir)
        pid = registered.id
        ctx.projects.register_project(pid, "proj-latex", proj_dir, owner_id=admin.id)
        ctx.projects.add_or_update_member(pid, user_id=viewer.id, role="viewer", added_by=admin.id)

        with TestClient(server_main.app) as client:
            # 1. Unauthenticated access rejected with 401.
            assert client.get(f"/api/projects/{pid}/agent/dsh-web-status").status_code == 401
            assert client.get(f"/api/projects/{pid}/agent/dsh-web/").status_code == 401

            # 2. Viewer is blocked (requires PROJECT_WRITE).
            assert client.post(
                "/api/login", json={"email": "viewer@lab.edu", "password": "ViewerPass123!"}
            ).status_code == 200
            assert client.get(f"/api/projects/{pid}/agent/dsh-web-status").status_code == 403
            assert client.get(f"/api/projects/{pid}/agent/dsh-web/").status_code == 403
            with pytest.raises(Exception):
                with client.websocket_connect(f"/api/projects/{pid}/agent/dsh-web/api/ws"):
                    pass

            # 3. Admin (project owner) logs in and saves DSH API key.
            assert client.post(
                "/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"}
            ).status_code == 200
            assert client.put(
                "/api/auth/llm",
                json={"provider": "dsh", "authMode": "api_key", "apiKey": "sk-admin-dsh"},
            ).status_code == 200

            # Status endpoint boots & reports ready.
            st = client.get(f"/api/projects/{pid}/agent/dsh-web-status")
            assert st.status_code == 200
            assert st.json() == {
                "ready": True,
                "url": f"/api/projects/{pid}/agent/dsh-web/",
                "sandboxed": True,
            }

            # Missing trailing slash redirects cleanly to `/dsh-web/`.
            redir = client.get(f"/api/projects/{pid}/agent/dsh-web", follow_redirects=False)
            assert redir.status_code == 307
            assert redir.headers["location"] == f"/api/projects/{pid}/agent/dsh-web/"

            # Root HTML proxy: server-side cookie injected, TexBang cookie stripped,
            # upstream Set-Cookie stripped, SAMEORIGIN & frame-ancestors 'self' applied.
            html_res = client.get(
                f"/api/projects/{pid}/agent/dsh-web/",
                headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            )
            assert html_res.status_code == 200, html_res.text
            assert "Mock DSH Web" in html_res.text
            assert html_res.headers.get("x-frame-options") == "SAMEORIGIN"
            assert "frame-ancestors 'self'" in html_res.headers.get("content-security-policy", "")
            assert "set-cookie" not in {k.lower() for k in html_res.headers.keys()}

            first_hit = seen[0]
            assert first_hit["cookie"] == "dsh-auth-server=secret-upstream-cookie"
            assert first_hit["host"] == f"127.0.0.1:{port}"
            assert first_hit["origin"] is None
            assert first_hit["sec_fetch_site"] is None

            # POST JSON proxy works and preserves server-side cookie.
            echo_res = client.post(
                f"/api/projects/{pid}/agent/dsh-web/api/echo",
                json={"hello": "latex"},
            )
            assert echo_res.status_code == 200
            body = echo_res.json()
            assert body["echo"] == {"hello": "latex"}
            assert body["cookie"] == "dsh-auth-server=secret-upstream-cookie"

            # Upstream relative Location redirect is rewritten under the project proxy prefix.
            loc_res = client.get(
                f"/api/projects/{pid}/agent/dsh-web/redirect-me",
                follow_redirects=False,
            )
            assert loc_res.status_code == 302
            assert loc_res.headers["location"] == f"/api/projects/{pid}/agent/dsh-web/after-redirect"

            # Bidirectional WebSocket relay with server-side cookie injection.
            with client.websocket_connect(f"/api/projects/{pid}/agent/dsh-web/api/ws") as ws:
                ws.send_text("hello-dsh")
                assert ws.receive_text() == "pong:hello-dsh"
            ws_hit = [item for item in seen if item["path"] == "/api/ws"][0]
            assert ws_hit["cookie"] == "dsh-auth-server=secret-upstream-cookie"

            # Restart tears down the active instance cleanly.
            rst = client.post(f"/api/projects/{pid}/agent/dsh-web-restart")
            assert rst.status_code == 200
            assert server_main.DSH_WEB.get(admin.id, pid) is None
    finally:
        asyncio.run(server_main.DSH_WEB.shutdown())
        mock_server.should_exit = True
        thread.join(timeout=5)
        reset_context(None)


@pytest.mark.skipif(not harness_binary("dsh"), reason="dsh binary not installed")
def test_real_sandboxed_dsh_web_boots_and_serves_html(tmp_path: Path) -> None:
    """Live smoke test: spawn real `dsh --profile web` inside bwrap and verify cookie + workspace."""
    import httpx

    proj = tmp_path / "live-latex-proj"
    state = tmp_path / "state"
    auth_home = tmp_path / "auth-home"
    proj.mkdir()
    state.mkdir()
    auth_home.mkdir()
    (proj / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")

    async def run_live() -> None:
        mgr = DshWebManager()
        try:
            inst = await mgr.ensure_running(
                "live-user",
                "live-proj",
                project_root=proj,
                state_dir=state,
                auth_home=auth_home,
                api_key="sk-live-smoke-test",
                model="deepseek-flash",
            )
            assert inst.port > 0
            assert inst.cookie_header.startswith("dsh-auth-")
            ws_json = json.loads(
                (inst.dsh_dir / "storages" / "workspace.json").read_text(encoding="utf-8")
            )
            assert ws_json["tables"]["workspaces"]["texbang-project"]["path"] == str(proj.resolve())

            # This loopback probe uses the same proxy isolation as the server.
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                r = await client.get(inst.base_url + "/", headers={"Cookie": inst.cookie_header})
                assert r.status_code == 200
                assert "DeepSeek Harness" in r.text
        finally:
            await mgr.shutdown()
        assert inst.process is not None and inst.process.stdout is not None
        assert inst.process.stdout.at_eof()

    asyncio.run(run_live())
