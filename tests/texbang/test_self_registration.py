"""Tests for deployment-time-only non-admin email self-registration."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from server import main as server_main
from server.context import reset_context
from server.run import build_arg_parser
from texbang.mailer import MailResult, SmtpConfig, send_self_register_email


def test_registration_mail_keeps_the_link_and_expiry_without_role_labels(monkeypatch) -> None:
    def capture(config, msg, success_detail):
        return MailResult(sent=True, detail=msg.get_content())

    monkeypatch.setattr("texbang.mailer._deliver_email", capture)
    url = "https://lab.example/register?token=example"
    body = send_self_register_email(
        SmtpConfig(host="smtp.example", sender="lab@example.org"),
        "reader@example.org",
        url,
        expires_hours=12,
    ).detail
    assert "非管理员" not in body and "member account" not in body
    assert "12 小时" in body and "12 hours" in body
    assert "如非本人申请" in body and "If you did not request" in body
    assert body.count(url) == 2


def _configure_smtp(ctx) -> None:
    ctx.auth.set_lab_setting(
        "smtp",
        {
            "host": "smtp.example.test",
            "port": 587,
            "username": "texbang@example.test",
            "password": "smtp-secret-value",
            "sender": "texbang@example.test",
            "useTls": True,
            "useSsl": False,
        },
    )


@pytest.fixture
def closed_lab(tmp_path: Path):
    ctx = reset_context(tmp_path / "closed-state", allow_self_register=False)
    ctx.auth.bootstrap_admin("admin@bangbang.lab", "Lab Admin", "admin-pass-123")
    yield ctx
    ctx.close()
    reset_context(tmp_path / "after-closed")


@pytest.fixture
def open_lab(tmp_path: Path):
    ctx = reset_context(tmp_path / "open-state", allow_self_register=True)
    ctx.auth.bootstrap_admin("admin@bangbang.lab", "Lab Admin", "admin-pass-123")
    yield ctx
    ctx.close()
    reset_context(tmp_path / "after-open")


def test_disabled_by_default_and_immutable_at_runtime(closed_lab, monkeypatch) -> None:
    # Attempting to mutate the deployment-time flag via attribute or env fails to alter policy.
    with pytest.raises(AttributeError):
        closed_lab.allow_self_register = True  # type: ignore[misc]
    monkeypatch.setenv("TEXBANG_ALLOW_SELF_REGISTER", "1")
    assert closed_lab.allow_self_register is False

    with TestClient(server_main.app) as client:
        signin = client.get("/", headers={"accept": "text/html"})
        assert signin.status_code == 401
        assert 'href="/signup"' not in signin.text
        assert 'data-testid="self-register-link"' not in signin.text

        assert client.get("/signup").status_code == 403

        st = client.get("/api/register/status")
        assert st.status_code == 200
        assert st.json()["allowSelfRegister"] is False

        req = client.post("/api/register/request", json={"email": "new@bangbang.lab"})
        assert req.status_code == 403

        # Sign in as admin and verify GET shows read-only immutable state, PUT rejects changes.
        login = client.post(
            "/api/login",
            json={"email": "admin@bangbang.lab", "password": "admin-pass-123"},
        )
        assert login.status_code == 200

        settings = client.get("/api/admin/settings")
        assert settings.status_code == 200
        assert settings.json()["selfRegistration"] == {"enabled": False, "immutable": True}

        bad_put = client.put(
            "/api/admin/settings",
            json={"selfRegistration": {"enabled": True}},
        )
        assert bad_put.status_code == 400
        bad_put_2 = client.put(
            "/api/admin/settings",
            json={"allowSelfRegister": True},
        )
        assert bad_put_2.status_code == 400
        assert closed_lab.allow_self_register is False


def test_env_and_cli_flag_enable_deployment_time_self_registration(tmp_path: Path, monkeypatch) -> None:
    parser = build_arg_parser()
    parsed = parser.parse_args(["--allow-self-register"])
    assert parsed.allow_self_register is True

    monkeypatch.setenv("TEXBANG_ALLOW_SELF_REGISTER", "1")
    ctx = reset_context(tmp_path / "env-state")
    try:
        assert ctx.allow_self_register is True
        # Changing the env var after startup does not alter the already-built context.
        monkeypatch.setenv("TEXBANG_ALLOW_SELF_REGISTER", "0")
        assert ctx.allow_self_register is True

        # Before first admin exists, /signup redirects to /bootstrap and API refuses requests.
        with TestClient(server_main.app) as client:
            r = client.get("/signup", follow_redirects=False)
            assert r.status_code == 302
            assert r.headers["location"] == "/bootstrap"
            r_api = client.post("/api/register/request", json={"email": "early@bangbang.lab"})
            assert r_api.status_code == 403
    finally:
        ctx.close()
        reset_context(tmp_path / "env-after")


def test_open_self_registration_email_flow_creates_non_admin_member(open_lab, monkeypatch) -> None:
    sent_calls: list[dict] = []

    def fake_send(config, recipient, register_url, *, expires_hours=24):
        sent_calls.append(
            {"host": config.host, "recipient": recipient, "url": register_url, "expires": expires_hours}
        )
        return MailResult(sent=True, detail=f"sent to {recipient}")

    monkeypatch.setattr("server.routers.auth.send_self_register_email", fake_send)

    with TestClient(server_main.app) as visitor:
        # Sign-in page advertises the /signup button when enabled at deployment time.
        signin = visitor.get("/", headers={"accept": "text/html"})
        assert signin.status_code == 401
        assert 'href="/signup"' in signin.text
        assert 'data-testid="self-register-link"' in signin.text

        # /signup serves strict-CSP standalone HTML page.
        signup_page = visitor.get("/signup")
        assert signup_page.status_code == 200
        assert "<html lang=zh-CN>" in signup_page.text
        assert "content-security-policy" in signup_page.headers
        assert signup_page.headers["x-frame-options"] == "DENY"

        # Without SMTP configured, request returns 503 and creates no invite.
        no_smtp = visitor.post("/api/register/request", json={"email": "alice@bangbang.lab"})
        assert no_smtp.status_code == 503
        assert len(open_lab.auth.list_invites()) == 0

        # Configure SMTP and clear throttle for the clean test request.
        _configure_smtp(open_lab)
        open_lab.auth.signup_throttle.clear()

        status = visitor.get("/api/register/status")
        assert status.status_code == 200
        assert status.json() == {"allowSelfRegister": True, "smtpConfigured": True}

        # Submit self-registration (even attempting role=admin must be ignored).
        resp = visitor.post(
            "/api/register/request",
            json={"email": "Alice@BangBang.Lab", "role": "admin"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        # Must never expose the raw token or inviteUrl in the HTTP response.
        assert "token" not in str(body).lower()
        assert "inviteurl" not in str(body).lower()
        assert len(sent_calls) == 1
        assert sent_calls[0]["recipient"] == "alice@bangbang.lab"

        # Extract the emailed one-time link and verify preview shows member (non-admin) role.
        emailed_url = sent_calls[0]["url"]
        parsed = urlsplit(emailed_url)
        assert parsed.path == "/register"
        token = parse_qs(parsed.query)["token"][0]

        preview = visitor.get(f"/api/register/preview?token={token}")
        assert preview.status_code == 200
        assert preview.json()["email"] == "alice@bangbang.lab"
        assert preview.json()["role"] == "member"

        # Complete registration via the emailed one-time link.
        reg = visitor.post(
            "/api/register",
            json={"token": token, "displayName": "Alice Student", "password": "alice-password-123"},
        )
        assert reg.status_code == 200
        user = reg.json()["user"]
        assert user["email"] == "alice@bangbang.lab"
        assert user["role"] == "member"

        # Newly registered user is signed in as non-admin and denied admin routes.
        assert visitor.get("/api/auth").status_code == 200
        assert visitor.get("/api/admin/users").status_code == 403

        # One-time link cannot be reused.
        reuse = visitor.post(
            "/api/register",
            json={"token": token, "displayName": "Replay", "password": "another-password-123"},
        )
        assert reuse.status_code == 410


def test_self_registration_anti_enumeration_mail_failure_and_throttling(open_lab, monkeypatch) -> None:
    _configure_smtp(open_lab)
    sent: list[str] = []

    def ok_send(config, recipient, register_url, *, expires_hours=24):
        sent.append(recipient)
        return MailResult(sent=True, detail="ok")

    monkeypatch.setattr("server.routers.auth.send_self_register_email", ok_send)

    with TestClient(server_main.app) as client:
        # Existing admin email gets generic 200 without sending email or creating an invite.
        existing = client.post("/api/register/request", json={"email": "admin@bangbang.lab"})
        assert existing.status_code == 200
        assert sent == []
        assert len(open_lab.auth.list_invites()) == 0

        # Repeating the same email within cooldown triggers 429.
        again = client.post("/api/register/request", json={"email": "admin@bangbang.lab"})
        assert again.status_code == 429

        # If SMTP delivery fails, newly created invite is revoked and 502 is returned.
        def fail_send(config, recipient, register_url, *, expires_hours=24):
            return MailResult(sent=False, detail="SMTP connection refused")

        monkeypatch.setattr("server.routers.auth.send_self_register_email", fail_send)
        failed = client.post("/api/register/request", json={"email": "failing@bangbang.lab"})
        assert failed.status_code == 502
        invites = open_lab.auth.list_invites()
        assert len(invites) == 1
        assert invites[0].revoked_at is not None

        # Per-IP rate limit triggers 429 once exceeded.
        open_lab.auth.signup_throttle.clear()
        open_lab.auth.signup_throttle.ip_limit = 2
        monkeypatch.setattr("server.routers.auth.send_self_register_email", ok_send)
        assert client.post("/api/register/request", json={"email": "u1@bangbang.lab"}).status_code == 200
        assert client.post("/api/register/request", json={"email": "u2@bangbang.lab"}).status_code == 200
        assert client.post("/api/register/request", json={"email": "u3@bangbang.lab"}).status_code == 429
