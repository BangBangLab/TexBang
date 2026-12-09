"""Unit tests for TexBang SQLite storage engine, models and route ACL coverage."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from server.acl import AccessLevel, evaluate_access, match_http_rule, match_ws_rule, uncovered_routes
from server.context import reset_context
from texbang.db import Database
from texbang.models import Principal, role_allows


def test_database_migrations_and_foreign_keys(tmp_path: Path) -> None:
    db_file = tmp_path / "state" / "texbang.db"
    db = Database(db_file)
    try:
        assert db.schema_version() == 1
        # Re-opening is idempotent.
        db2 = Database(db_file)
        assert db2.schema_version() == 1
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
            "agent_tokens",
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

    # Agent cannot compile without compile scope, nor perform project admin.
    compile_rule, _ = match_http_rule("POST", "/api/projects/proj-1/compile")
    assert evaluate_access(agent, compile_rule, project_id="proj-1")[:2] == (False, 403)
    del_rule, _ = match_http_rule("DELETE", "/api/projects/proj-1")
    assert evaluate_access(agent, del_rule, project_id="proj-1")[:2] == (False, 403)
    assert evaluate_access(member, del_rule, project_id="proj-1", project_role="editor")[:2] == (False, 403)
    assert evaluate_access(member, del_rule, project_id="proj-1", project_role="owner")[0] is True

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
    """Fail immediately if any `/api/*` route in FastAPI is missing from `server/acl.py`."""
    from server import main as server_main

    missing = uncovered_routes(server_main.app)
    assert missing == [], f"Uncovered API routes without ACL rules: {missing}"


def test_context_reset_isolates_db(tmp_path: Path) -> None:
    ctx = reset_context(tmp_path / "ctx1")
    try:
        assert ctx.db.path == tmp_path / "ctx1" / "texbang.db"
        assert ctx.db.schema_version() == 1
    finally:
        ctx.close()
