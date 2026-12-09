"""Milestone 9 tests: audit logging, dynamic trusted-proxy real-IP resolution, and SQLite online backups."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest
from starlette.testclient import TestClient

from nexttex import webbuild
from server import main as server_main
from server.context import get_context, reset_context


@pytest.fixture
def ops_lab(tmp_path: Path, monkeypatch):
    state_dir = tmp_path / "lab-ops"
    ctx = reset_context(state_dir)
    managed_root = tmp_path / "managed-projects"
    managed_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed_root)
    yield server_main, state_dir
    for pid, session in list(server_main.SESSIONS.items()):
        server_main.SESSIONS.pop(pid, None)
        try:
            session.collab.close()
        except Exception:
            pass
    server_main.REGISTRY._write([])
    ctx.close()
    reset_context(tmp_path / "lab-ops-after")


def test_audit_trail_captures_auth_admin_sharing_ssh_and_agent_tokens(ops_lab):
    server_main, _state_dir = ops_lab
    ctx = get_context()
    ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    with TestClient(server_main.app) as client:
        try:
            # 1. Failed login is audited.
            bad = client.post("/api/login", json={"email": "admin@lab.edu", "password": "wrong-password"})
            assert bad.status_code == 401

            # 2. Successful admin login is audited.
            ok = client.post("/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"})
            assert ok.status_code == 200
            admin_cookie = ok.cookies.get(server_main.COOKIE)
            assert admin_cookie
            admin_hdr = {"Cookie": f"{server_main.COOKIE}={admin_cookie}"}
            client.cookies.clear()

            # 3. Create & register invite + create second invite and revoke it.
            inv1 = client.post(
                "/api/admin/invites",
                headers=admin_hdr,
                json={"email": "member@lab.edu", "role": "member", "sendEmail": False},
            )
            assert inv1.status_code == 200
            tok1 = inv1.json()["invitePath"].split("token=")[1]

            inv2 = client.post(
                "/api/admin/invites",
                headers=admin_hdr,
                json={"email": "revoked@lab.edu", "role": "member", "sendEmail": False},
            )
            assert inv2.status_code == 200
            inv2_id = inv2.json()["invite"]["id"]
            assert client.delete(f"/api/admin/invites/{inv2_id}", headers=admin_hdr).status_code == 200

            reg = client.post(
                "/api/register",
                json={"token": tok1, "displayName": "Member One", "password": "MemberPass123!"},
            )
            assert reg.status_code == 200
            member_id = reg.json()["user"]["id"]
            member_cookie = reg.cookies.get(server_main.COOKIE)
            assert member_cookie
            member_hdr = {"Cookie": f"{server_main.COOKIE}={member_cookie}"}
            client.cookies.clear()

            # 4. Member cannot access admin audit or backup routes.
            assert client.get("/api/admin/audit", headers=member_hdr).status_code == 403
            assert client.post("/api/admin/backup", headers=member_hdr).status_code == 403
            assert client.get("/api/admin/backup/download", headers=member_hdr).status_code == 403

            # 5. Project sharing, SSH key, and Agent token actions are audited.
            proj = client.post("/api/projects/create", headers=admin_hdr, json={"name": "AuditPaper"})
            assert proj.status_code == 200
            pid = proj.json()["id"]
            assert client.post(
                f"/api/projects/{pid}/members",
                headers=admin_hdr,
                json={"userId": member_id, "role": "editor"},
            ).status_code == 200
            assert client.delete(f"/api/projects/{pid}/members/{member_id}", headers=admin_hdr).status_code == 200

            ssh_key = client.post("/api/ssh/keys", headers=admin_hdr, json={"name": "audit-key"})
            assert ssh_key.status_code == 200
            key_id = ssh_key.json()["key"]["id"]
            assert client.delete(f"/api/ssh/keys/{key_id}", headers=admin_hdr).status_code == 200

            agt = client.post(
                f"/api/projects/{pid}/agent-tokens",
                headers=admin_hdr,
                json={"agentName": "claude-ssh", "scopes": ["read", "write"], "ttlDays": 7},
            )
            assert agt.status_code == 200
            agt_id = agt.json()["record"]["id"]
            assert client.delete(f"/api/projects/{pid}/agent-tokens/{agt_id}", headers=admin_hdr).status_code == 200

            # 6. Verify audit log contains all expected actions and supports prefix filters.
            all_logs = client.get("/api/admin/audit?limit=100", headers=admin_hdr)
            assert all_logs.status_code == 200
            actions = {entry["action"] for entry in all_logs.json()["entries"]}
            expected = {
                "auth.login_failed",
                "auth.login",
                "auth.register",
                "admin.invite_created",
                "admin.invite_revoked",
                "project.member_added",
                "project.member_removed",
                "ssh.key_created",
                "ssh.key_deleted",
                "agent.token_created",
                "agent.token_revoked",
            }
            assert expected.issubset(actions), f"Missing audit actions: {expected - actions}"

            auth_only = client.get("/api/admin/audit?action=auth.", headers=admin_hdr).json()
            assert auth_only["total"] >= 3
            assert all(e["action"].startswith("auth.") for e in auth_only["entries"])

            proj_only = client.get("/api/admin/audit?action=project.", headers=admin_hdr).json()
            assert proj_only["total"] >= 2
            assert all(e["action"].startswith("project.") for e in proj_only["entries"])
        finally:
            for pid, sess in list(server_main.SESSIONS.items()):
                client.portal.call(server_main._close_session, pid, sess)


def test_dynamic_trusted_proxy_ip_in_audit_and_rate_limit(ops_lab):
    """Admin-configured trusted_proxies controls whether X-Forwarded-For is honored."""
    server_main, _state_dir = ops_lab
    ctx = get_context()
    ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    with TestClient(server_main.app, client=("10.10.0.5", 50000)) as client:
        # Initially trusted_proxies defaults to 127.0.0.1,::1 -> 10.10.0.5 is NOT trusted.
        res1 = client.post(
            "/api/login",
            headers={"X-Forwarded-For": "203.0.113.42"},
            json={"email": "admin@lab.edu", "password": "wrong-password"},
        )
        assert res1.status_code == 401
        latest1 = ctx.audit.query(limit=1, action="auth.login_failed")[0]
        assert latest1.ip_address == "10.10.0.5"

        # Admin logs in and adds 10.10.0.0/16 to trusted_proxies.
        ok = client.post("/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"})
        assert ok.status_code == 200
        upd = client.put(
            "/api/admin/settings",
            json={"trustedProxies": {"cidrs": "127.0.0.1,::1,10.10.0.0/16"}},
        )
        assert upd.status_code == 200

        # Now X-Forwarded-For from 10.10.0.5 IS honored and real client IP 203.0.113.42 is recorded!
        client.cookies.clear()
        res2 = client.post(
            "/api/login",
            headers={"X-Forwarded-For": "203.0.113.42, 10.10.0.5"},
            json={"email": "admin@lab.edu", "password": "wrong-password"},
        )
        assert res2.status_code == 401
        latest2 = ctx.audit.query(limit=1, action="auth.login_failed")[0]
        assert latest2.ip_address == "203.0.113.42"


def test_sqlite_online_backup_snapshot_and_download(ops_lab, tmp_path: Path):
    """POST /api/admin/backup writes a consistent snapshot; GET /download streams valid SQLite bytes."""
    server_main, state_dir = ops_lab
    ctx = get_context()
    ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    with TestClient(server_main.app) as client:
        assert client.post("/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"}).status_code == 200

        # 1. On-server backup snapshot
        snap = client.post("/api/admin/backup")
        assert snap.status_code == 200, snap.text
        data = snap.json()
        assert data["ok"] is True
        assert data["sizeBytes"] > 0
        saved_file = state_dir / "backups" / data["filename"]
        assert saved_file.is_file()

        conn = sqlite3.connect(str(saved_file))
        try:
            emails = [row[0] for row in conn.execute("SELECT email FROM users").fetchall()]
            assert emails == ["admin@lab.edu"]
        finally:
            conn.close()

        # 2. Streaming download backup
        dl = client.get("/api/admin/backup/download")
        assert dl.status_code == 200
        assert dl.content.startswith(b"SQLite format 3\x00")
        dl_file = tmp_path / "downloaded.db"
        dl_file.write_bytes(dl.content)

        conn2 = sqlite3.connect(str(dl_file))
        try:
            emails2 = [row[0] for row in conn2.execute("SELECT email FROM users").fetchall()]
            assert emails2 == ["admin@lab.edu"]
        finally:
            conn2.close()

        # Both backup operations were audited.
        actions = {e.action for e in ctx.audit.query(limit=20, action="admin.")}
        assert "admin.backup_created" in actions
        assert "admin.backup_downloaded" in actions
