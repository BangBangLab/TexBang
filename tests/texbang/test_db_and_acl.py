"""Unit tests for TexBang SQLite storage engine, models and route ACL coverage."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from server.acl import (
    AccessLevel,
    collect_api_routes,
    evaluate_access,
    match_http_rule,
    match_ws_rule,
    phantom_rules,
    uncovered_routes,
)
from server.context import reset_context
from texbang.db import Database
from texbang.models import Principal, role_allows


def test_database_migrations_and_foreign_keys(tmp_path: Path) -> None:
    db_file = tmp_path / "state" / "texbang.db"
    db = Database(db_file)
    try:
        assert db.schema_version() == 4
        # Re-opening is idempotent.
        db2 = Database(db_file)
        assert db2.schema_version() == 4
        db2.close()

        # Verify all expected core tables exist.
        tables = {
            row["name"]
            for row in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
        }
        expected = {
            "schema_migrations",
            "users",
            "invites",
            "sessions",
            "projects",
            "project_members",
            "ssh_keys",
            "ssh_hosts",
            "ssh_project_bindings",
            "user_ssh_public_keys",
            "agent_tokens",
            "highlights",
            "annotations",
            "annotation_imports",
            "agent_conversations",
            "user_preferences",
            "lab_settings",
            "audit_logs",
        }
        assert expected.issubset(tables)

        # Foreign keys must be enforced.
        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO sessions (id, token_hash, user_id, created_at, last_seen_at, expires_at) "
                    "VALUES ('s1', 'h1', 'missing-user', 1, 1, 10)"
                )

        # Online backup produces a readable copy with matching rows.
        now = time.time()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO users (id, email, display_name, password_hash, password_salt, role, created_at) "
                "VALUES ('u1', 'alice@lab.edu', 'Alice', 'hash', 'salt', 'admin', ?)",
                (now,),
            )
        backup = db.backup_to(tmp_path / "backups" / "snap.db")
        assert backup.is_file()
        restored = Database(backup)
        try:
            row = restored.query_one("SELECT email, role FROM users WHERE id = 'u1'")
            assert row is not None
            assert row["email"] == "alice@lab.edu"
            assert row["role"] == "admin"
        finally:
            restored.close()
    finally:
        db.close()


def test_acl_matrix_enforcement() -> None:
    admin = Principal(kind="user", id="u-admin", email="a@lab.edu", display_name="Admin", role="admin")
    member = Principal(kind="user", id="u-mem", email="m@lab.edu", display_name="Member", role="member")
    agent = Principal(
        kind="agent",
        id="agt-1",
        email="",
        display_name="Claude SSH",
        role="member",
        scopes=frozenset({"read", "write"}),
        scoped_project_id="proj-1",
        agent_token_id="tok-1",
    )

    # Role ranking.
    assert role_allows("owner", "editor")
    assert role_allows("editor", "viewer")
    assert not role_allows("viewer", "editor")
    assert not role_allows(None, "viewer")

    # Public route allows unauthenticated callers.
    login_rule, _ = match_http_rule("POST", "/api/login")
    assert login_rule is not None
    assert evaluate_access(None, login_rule)[0] is True

    # Admin route blocks normal member and agent.
    browse_rule, _ = match_http_rule("GET", "/api/browse")
    assert browse_rule is not None and browse_rule.level == AccessLevel.ADMIN
    assert evaluate_access(admin, browse_rule)[0] is True
    assert evaluate_access(member, browse_rule)[:2] == (False, 403)
    assert evaluate_access(agent, browse_rule)[:2] == (False, 403)

    # Project write allows editor/owner and write-scoped agent on same project, blocks viewer & wrong project.
    put_rule, params = match_http_rule("PUT", "/api/projects/proj-1/file")
    assert put_rule is not None and params["project_id"] == "proj-1"
    assert evaluate_access(member, put_rule, project_id="proj-1", project_role="editor")[0] is True
    assert evaluate_access(member, put_rule, project_id="proj-1", project_role="viewer")[:2] == (False, 403)
    assert evaluate_access(member, put_rule, project_id="proj-1", project_role=None)[:2] == (False, 404)
    assert evaluate_access(agent, put_rule, project_id="proj-1")[0] is True
    assert evaluate_access(agent, put_rule, project_id="proj-other")[:2] == (False, 403)

    # Lab admins do not receive implicit access to projects they do not belong to.
    open_rule, _ = match_http_rule("POST", "/api/projects/proj-1/open")
    assert open_rule is not None
    assert evaluate_access(admin, open_rule, project_id="proj-1", project_role=None)[:2] == (False, 404)
    assert evaluate_access(admin, open_rule, project_id="proj-1", project_role="viewer")[0] is True
    assert evaluate_access(admin, put_rule, project_id="proj-1", project_role=None)[:2] == (False, 404)
    assert evaluate_access(admin, put_rule, project_id="proj-1", project_role="viewer")[:2] == (False, 403)
    assert evaluate_access(admin, put_rule, project_id="proj-1", project_role="editor")[0] is True

    # Project-scoped ADMIN routes require both lab admin and explicit project membership.
    relocate_rule, _ = match_http_rule("POST", "/api/projects/proj-1/relocate")
    assert relocate_rule is not None and relocate_rule.level == AccessLevel.ADMIN
    assert evaluate_access(member, relocate_rule, project_id="proj-1", project_role="owner")[:2] == (False, 403)
    assert evaluate_access(admin, relocate_rule, project_id="proj-1", project_role=None)[:2] == (False, 404)
    assert evaluate_access(admin, relocate_rule, project_id="proj-1", project_role="editor")[:2] == (False, 403)
    assert evaluate_access(admin, relocate_rule, project_id="proj-1", project_role="owner")[0] is True

    tex_install_rule, _ = match_http_rule("POST", "/api/projects/proj-1/tex/install")
    assert tex_install_rule is not None and tex_install_rule.level == AccessLevel.ADMIN
    assert evaluate_access(admin, tex_install_rule, project_id="proj-1", project_role=None)[:2] == (False, 404)
    assert evaluate_access(admin, tex_install_rule, project_id="proj-1", project_role="viewer")[:2] == (False, 403)
    assert evaluate_access(admin, tex_install_rule, project_id="proj-1", project_role="editor")[0] is True

    mcp_rule, _ = match_http_rule("POST", "/api/mcp/proj-1")
    assert mcp_rule is not None and mcp_rule.level == AccessLevel.AGENT_PROTOCOL
    assert evaluate_access(admin, mcp_rule, project_id="proj-1", project_role=None)[:2] == (False, 403)
    assert evaluate_access(admin, mcp_rule, project_id="proj-1", project_role="editor")[0] is True

    # Agent cannot compile without compile scope, nor perform project admin.
    compile_rule, _ = match_http_rule("POST", "/api/projects/proj-1/compile")
    assert evaluate_access(agent, compile_rule, project_id="proj-1")[:2] == (False, 403)
    del_rule, _ = match_http_rule("DELETE", "/api/projects/proj-1")
    assert evaluate_access(agent, del_rule, project_id="proj-1")[:2] == (False, 403)
    assert evaluate_access(member, del_rule, project_id="proj-1", project_role="editor")[:2] == (False, 403)
    assert evaluate_access(member, del_rule, project_id="proj-1", project_role="owner")[0] is True
    assert evaluate_access(admin, del_rule, project_id="proj-1", project_role=None)[:2] == (False, 404)
    assert evaluate_access(admin, del_rule, project_id="proj-1", project_role="editor")[:2] == (False, 403)
    assert evaluate_access(admin, del_rule, project_id="proj-1", project_role="owner")[0] is True

    # WebSocket rule matches sync route.
    ws_rule, ws_params = match_ws_rule("/api/projects/p42/sync/chapters/intro.tex")
    assert ws_rule is not None
    assert ws_params["project_id"] == "p42"
    assert ws_params["doc_id"] == "chapters/intro.tex"

    # Unmatched route defaults to deny.
    unknown_rule, _ = match_http_rule("GET", "/api/does-not-exist")
    assert unknown_rule is None
    assert evaluate_access(admin, unknown_rule)[:2] == (False, 403)


def test_every_existing_app_route_has_explicit_acl(tmp_path: Path) -> None:
    """Fail immediately if any `/api/*` route (including included routers) lacks an ACL rule or is phantom."""
    from fastapi import APIRouter, FastAPI
    from server import main as server_main

    all_api = collect_api_routes(server_main.app)
    assert any(path == "/api/admin/invites" for _, path in all_api), (
        "collect_api_routes must unfold FastAPI _IncludedRouter wrappers"
    )
    missing = uncovered_routes(server_main.app)
    assert missing == [], f"Uncovered API routes without ACL rules: {missing}"
    stale = phantom_rules(server_main.app)
    assert stale == [], f"Phantom ACL rules matching no route: {stale}"

    # Verify uncovered_routes catches an unguarded route inside an included APIRouter.
    probe = FastAPI()
    sub = APIRouter(prefix="/api/probe")

    @sub.get("/unguarded")
    async def _unguarded():
        return {"ok": True}

    probe.include_router(sub)
    assert uncovered_routes(probe) == [("GET", "/api/probe/unguarded")]


def test_included_router_method_mismatch_returns_405_and_trusted_base_url(tmp_path: Path) -> None:
    from starlette.testclient import TestClient
    from server import main as server_main
    from server.deps import trusted_base_url

    ctx = reset_context(tmp_path / "acl-405")
    try:
        ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        with TestClient(server_main.app) as client:
            assert client.post("/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"}).status_code == 200
            # Included router route with wrong method must return 405 rather than 404.
            wrong_method = client.put("/api/admin/invites")
            assert wrong_method.status_code == 405

            # Untrusted client host cannot poison inviteUrl via X-Forwarded-Host.
            ctx.auth.set_lab_setting("trusted_proxies", {"cidrs": "10.0.0.1/32"})
            spoofed = client.post(
                "/api/admin/invites",
                json={"email": "newbie@lab.edu", "role": "member", "sendEmail": False},
                headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"},
            )
            assert spoofed.status_code == 200
            assert "evil.example" not in spoofed.json()["inviteUrl"]
            assert callable(trusted_base_url)
    finally:
        ctx.close()
        reset_context(tmp_path / "acl-405-after")


def test_agent_token_cannot_receive_private_sse_events(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from starlette.testclient import TestClient
    from nexttex import webbuild
    from server import main as server_main

    ctx = reset_context(tmp_path / "sse-private")
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed)
    try:
        alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
        with TestClient(server_main.app) as client:
            assert client.post("/api/login", json={"email": "alice@lab.edu", "password": "AlicePass123!"}).status_code == 200
            proj = client.post("/api/projects/create", json={"name": "SsePaper"}).json()
            pid = proj["id"]
            assert client.post(f"/api/projects/{pid}/open").status_code == 200
            tok = client.post(
                f"/api/projects/{pid}/agent-tokens",
                json={"agentName": "ReadBot", "scopes": ["read"]},
            ).json()["token"]
            session = server_main.SESSIONS[pid]
            try:
                from server.events import CLOSED

                before_subs = len(session.events._subscribers)

                async def _publish_pair():
                    # Wait deterministically until the SSE route has subscribed.
                    for _ in range(500):
                        if len(session.events._subscribers) > before_subs:
                            break
                        await asyncio.sleep(0.01)
                    await session.events.publish({
                        "scope": "agent",
                        "type": "text",
                        "text": "TOP_SECRET_PRIVATE_CHAT",
                        "_private_for": alice.id,
                    })
                    await session.events.publish({
                        "type": "agent_presence",
                        "agents": [{"agentName": "ReadBot"}],
                    })
                    # Close the SSE queue cleanly so TestClient exits immediately.
                    for queue in list(session.events._subscribers):
                        queue.put_nowait(CLOSED)

                import threading

                def _sender():
                    client.portal.call(_publish_pair)

                t = threading.Thread(target=_sender, daemon=True)
                t.start()
                seen = []
                client.cookies.clear()
                with client.stream(
                    "GET",
                    f"/api/projects/{pid}/events",
                    headers={"Authorization": f"Bearer {tok}"},
                ) as resp:
                    assert resp.status_code == 200
                    for line in resp.iter_lines():
                        if not line.startswith("data: "):
                            continue
                        seen.append(line)
                        if '"agent_presence"' in line:
                            break
                t.join(timeout=5)
                joined = "\n".join(seen)
                assert "TOP_SECRET_PRIVATE_CHAT" not in joined
                assert '"agent_presence"' in joined
            finally:
                client.portal.call(server_main._close_session, pid, session)
    finally:
        server_main.SESSIONS.clear()
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(tmp_path / "sse-private-after")


def test_context_reset_isolates_db(tmp_path: Path) -> None:
    ctx = reset_context(tmp_path / "ctx1")
    try:
        assert ctx.db.path == tmp_path / "ctx1" / "texbang.db"
        assert ctx.db.schema_version() == 4
    finally:
        ctx.close()


def test_openapi_schema_and_route_annotations_resolve() -> None:
    import importlib
    import inspect
    import typing
    from pydantic import BaseModel
    from server import main as server_main

    schema = server_main.app.openapi()
    assert len(schema.get("paths", {})) > 150
    routers_dir = Path(__file__).resolve().parents[2] / "server" / "routers"
    for py in sorted(routers_dir.glob("*.py")):
        if py.name == "__init__.py":
            continue
        mod = importlib.import_module(f"server.routers.{py.stem}")
        for _name, obj in inspect.getmembers(mod):
            if inspect.isclass(obj) and issubclass(obj, BaseModel) and obj is not BaseModel:
                obj.model_rebuild(force=True)
            elif inspect.isfunction(obj) and obj.__module__ == mod.__name__:
                typing.get_type_hints(obj, include_extras=True)
