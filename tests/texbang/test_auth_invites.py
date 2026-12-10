"""End-to-end tests for TexBang multi-user auth, email-bound invites, admin API and CLI."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from server import main as server_main
from server.context import reset_context
from texbang.auth_service import parse_trusted_proxies, resolve_client_ip
import texbang_cli


@pytest.fixture
def lab_env(tmp_path: Path):
    """Isolate the TexBang SQLite DB per test and restore clean state afterward."""
    ctx = reset_context(tmp_path / "lab-state")
    yield ctx
    ctx.close()
    reset_context(tmp_path / "lab-state-after")


def test_bootstrap_invite_register_and_login_flow(lab_env) -> None:
    with TestClient(server_main.app) as anon:
        # Initially needs admin bootstrap; /bootstrap serves setup page, / serves 401 setup form.
        status = anon.get("/api/bootstrap/status")
        assert status.status_code == 200
        assert status.json()["needsAdmin"] is True

        boot_page = anon.get("/bootstrap")
        assert boot_page.status_code == 200
        assert "Create administrator account" in boot_page.text
        assert "content-security-policy" in boot_page.headers
        assert boot_page.headers["x-frame-options"] == "DENY"

        root_before = anon.get("/", headers={"accept": "text/html"})
        assert root_before.status_code == 401
        assert "Create administrator account" in root_before.text

        # Rejects bootstrap without setup token.
        bad = anon.post(
            "/api/bootstrap/admin",
            json={
                "email": "admin@bangbang.lab",
                "displayName": "Lab Admin",
                "password": "password123",
                "setupToken": "wrong-token",
            },
        )
        assert bad.status_code == 403

        setup_token = lab_env.auth.ensure_bootstrap_token()
        assert lab_env.auth.bootstrap_token_path().is_file()

        # Succeeds with one-time bootstrap token and sets HttpOnly session cookie.
        ok = anon.post(
            "/api/bootstrap/admin",
            json={
                "email": "Admin@BangBang.Lab",
                "displayName": "Lab Admin",
                "password": "password123",
                "setupToken": setup_token,
            },
        )
        assert ok.status_code == 200
        assert ok.json()["user"]["email"] == "admin@bangbang.lab"
        assert ok.json()["user"]["role"] == "admin"
        assert server_main.COOKIE in ok.cookies
        # Ephemeral bootstrap token is destroyed once the first admin exists.
        assert not lab_env.auth.bootstrap_token_path().exists()

        # Cannot bootstrap a second time.
        second = anon.post(
            "/api/bootstrap/admin",
            json={
                "email": "second@bangbang.lab",
                "displayName": "Second",
                "password": "password123",
                "setupToken": setup_token,
            },
        )
        assert second.status_code == 409

        # Admin creates an email-bound invite link for Bob.
        inv_resp = anon.post(
            "/api/admin/invites",
            json={"email": "bob@bangbang.lab", "role": "member", "sendEmail": False},
        )
        assert inv_resp.status_code == 200
        inv_data = inv_resp.json()
        assert inv_data["invite"]["email"] == "bob@bangbang.lab"
        assert inv_data["invite"]["status"] == "pending"
        token = parse_qs(urlsplit(inv_data["invitePath"]).query)["token"][0]

    # Unauthenticated visitor gets lab email sign-in page on `/` and registration page on `/register`.
    with TestClient(server_main.app) as visitor:
        # Once initialized, /bootstrap redirects to /.
        boot_after = visitor.get("/bootstrap", follow_redirects=False)
        assert boot_after.status_code == 302
        assert boot_after.headers["location"] == "/"

        signin = visitor.get("/", headers={"accept": "text/html"})
        assert signin.status_code == 401
        assert "TexBang" in signin.text
        assert 'type=email' in signin.text
        assert "--print-url" not in signin.text

        reg_html = visitor.get(f"/register?token={token}")
        assert reg_html.status_code == 200
        assert "Create account" in reg_html.text
        assert "content-security-policy" in reg_html.headers

        preview = visitor.get(f"/api/register/preview?token={token}")
        assert preview.status_code == 200
        assert preview.json()["email"] == "bob@bangbang.lab"
        assert preview.json()["role"] == "member"

        # Complete registration as Bob.
        reg = visitor.post(
            "/api/register",
            json={"token": token, "displayName": "Bob Researcher", "password": "bob-secret-pw"},
        )
        assert reg.status_code == 200
        assert reg.json()["user"]["email"] == "bob@bangbang.lab"
        assert reg.json()["user"]["role"] == "member"

        # Bob is now authenticated via session cookie.
        me = visitor.get("/api/auth")
        assert me.status_code == 200
        assert me.json()["mode"] == "lab"
        assert me.json()["displayName"] == "Bob Researcher"
        assert me.json()["user"]["role"] == "member"

        # Regular member is blocked from admin endpoints and arbitrary local browse.
        assert visitor.get("/api/admin/users").status_code == 403
        assert visitor.get("/api/browse").status_code == 403

        # Re-using the single-use invite token fails with 410.
        reused = visitor.post(
            "/api/register",
            json={"token": token, "displayName": "Clone", "password": "bob-secret-pw"},
        )
        assert reused.status_code == 410

        # Bob can sign out and sign back in with email + password (case-insensitive).
        assert visitor.post("/api/logout").status_code == 200
        assert visitor.get("/api/auth").status_code == 401
        bad_login = visitor.post(
            "/api/login", json={"email": "BOB@bangbang.lab", "password": "wrong"}
        )
        assert bad_login.status_code == 401
        good_login = visitor.post(
            "/api/login", json={"email": "BOB@bangbang.lab", "password": "bob-secret-pw"}
        )
        assert good_login.status_code == 200
        assert visitor.get("/api/auth").json()["user"]["email"] == "bob@bangbang.lab"


def test_session_isolation_disable_and_last_admin_protection(lab_env) -> None:
    admin = lab_env.auth.bootstrap_admin("alice@lab.edu", "Alice", "alice-pw-123")
    bob = lab_env.auth.create_user("bob@lab.edu", "Bob", "bob-pw-123", role="member")

    with TestClient(server_main.app) as client:
        def _login_cookie(email: str, password: str) -> dict[str, str]:
            client.cookies.clear()
            res = client.post("/api/login", json={"email": email, "password": password})
            assert res.status_code == 200
            cookie = res.cookies.get(server_main.COOKIE)
            assert cookie
            client.cookies.clear()
            return {"Cookie": f"{server_main.COOKIE}={cookie}"}

        h_alice1 = _login_cookie("alice@lab.edu", "alice-pw-123")
        h_alice2 = _login_cookie("alice@lab.edu", "alice-pw-123")
        h_bob = _login_cookie("bob@lab.edu", "bob-pw-123")

        # Alice changing her password rotates her session and revokes Alice's second browser, NOT Bob's!
        ch = client.post(
            "/api/auth/password",
            json={"current": "alice-pw-123", "password": "alice-new-pw-456"},
            headers=h_alice1,
        )
        assert ch.status_code == 200
        rotated = ch.cookies.get(server_main.COOKIE)
        assert rotated
        h_alice1 = {"Cookie": f"{server_main.COOKIE}={rotated}"}
        client.cookies.clear()
        assert client.get("/api/auth", headers=h_alice1).status_code == 200
        assert client.get("/api/auth", headers=h_alice2).status_code == 401
        assert client.get("/api/auth", headers=h_bob).status_code == 200

        # Cannot demote or disable the last active admin.
        assert client.patch(f"/api/admin/users/{admin.id}", json={"role": "member"}, headers=h_alice1).status_code == 409
        assert client.patch(f"/api/admin/users/{admin.id}", json={"status": "disabled"}, headers=h_alice1).status_code == 409

        # Disabling Bob revokes Bob's active session immediately.
        dis = client.patch(f"/api/admin/users/{bob.id}", json={"status": "disabled"}, headers=h_alice1)
        assert dis.status_code == 200
        assert client.get("/api/auth", headers=h_bob).status_code == 401

        # Inviting & revoking an invite works cleanly.
        inv = client.post(
            "/api/admin/invites", json={"email": "carol@lab.edu", "sendEmail": False}, headers=h_alice1
        ).json()
        inv_id = inv["invite"]["id"]
        token = parse_qs(urlsplit(inv["invitePath"]).query)["token"][0]
        assert client.delete(f"/api/admin/invites/{inv_id}", headers=h_alice1).status_code == 200
        assert client.get(f"/api/register/preview?token={token}").status_code == 410


def test_trusted_proxy_ip_resolution() -> None:
    proxies = parse_trusted_proxies("127.0.0.1,10.0.0.0/8")
    # Untrusted peer cannot spoof X-Forwarded-For.
    assert resolve_client_ip("203.0.113.5", "198.51.100.9", proxies) == "203.0.113.5"
    # Trusted reverse proxy forwards the real rightmost untrusted client IP.
    assert resolve_client_ip("127.0.0.1", "1.1.1.1, 198.51.100.42", proxies) == "198.51.100.42"
    assert resolve_client_ip("10.0.1.5", "198.51.100.42, 10.0.2.8", proxies) == "198.51.100.42"


def test_cli_init_admin_invite_and_backup(lab_env, tmp_path: Path, capsys) -> None:
    assert texbang_cli.main(["init-admin", "--email", "root@lab.edu", "--name", "Root", "--password", "supersecret99"]) == 0
    assert texbang_cli.main(["invite", "--email", "student@lab.edu", "--base-url", "https://tex.lab.edu"]) == 0
    out = capsys.readouterr().out
    assert "https://tex.lab.edu/register?token=tb_inv_" in out

    assert texbang_cli.main(["list-users"]) == 0
    assert "root@lab.edu" in capsys.readouterr().out

    snap = tmp_path / "cli-backup.db"
    assert texbang_cli.main(["backup", "--output", str(snap)]) == 0
    assert snap.is_file()


def test_run_py_host_flag_parsing() -> None:
    from server import run as server_run

    args = server_run.build_arg_parser().parse_args(["--host", "0.0.0.0", "--port", "9123"])
    assert args.host == "0.0.0.0"
    assert args.port == 9123
