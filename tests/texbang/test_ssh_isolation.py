"""Tests for per-user isolated SSH keys, host configs, argv hardening and browser session isolation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from starlette.testclient import TestClient

from server import main as server_main
from server.context import reset_context
from texbang.ssh_service import build_isolated_ssh_argv


@pytest.fixture
def ssh_lab(tmp_path: Path):
    ctx = reset_context(tmp_path / "lab-ssh")
    alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "alice-pw-123")
    bob = ctx.auth.create_user("bob@lab.edu", "Bob", "bob-pw-123", role="member")
    yield {"ctx": ctx, "alice": alice, "bob": bob}
    ctx.close()
    reset_context(tmp_path / "lab-ssh-after")


class _UserSession:
    """Thin wrapper sharing one TestClient event loop with isolated per-user session cookies."""

    def __init__(self, client: TestClient, cookie_value: str) -> None:
        self._client = client
        self._headers = {"Cookie": f"{server_main.COOKIE}={cookie_value}"}

    def get(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.get(url, headers=headers, **kw)

    def post(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.post(url, headers=headers, **kw)

    def put(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.put(url, headers=headers, **kw)

    def delete(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.delete(url, headers=headers, **kw)


def _login_as(client: TestClient, email: str, password: str) -> _UserSession:
    client.cookies.clear()
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    cookie = res.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return _UserSession(client, cookie)


def test_ssh_keys_and_hosts_are_isolated_per_user(ssh_lab) -> None:
    ctx = ssh_lab["ctx"]
    alice = ssh_lab["alice"]

    with TestClient(server_main.app) as client:
        c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")
        c_bob = _login_as(client, "bob@lab.edu", "bob-pw-123")

        # Alice generates an Ed25519 keypair.
        k_resp = c_alice.post("/api/ssh/keys", json={"name": "gpu01-key"})
        assert k_resp.status_code == 200
        key = k_resp.json()["key"]
        assert key["publicKey"].startswith("ssh-ed25519 ")
        assert key["fingerprint"].startswith("SHA256:")
        assert "privateKeyPath" not in key

        # Bob cannot see or delete Alice's key, nor attach it to his host.
        assert c_bob.get("/api/ssh/keys").json()["keys"] == []
        assert c_bob.delete(f"/api/ssh/keys/{key['id']}").status_code == 404
        steal = c_bob.post(
            "/api/ssh/hosts",
            json={"alias": "gpu01", "hostname": "10.0.0.5", "username": "bob", "keyId": key["id"]},
        )
        assert steal.status_code == 404

        # Alice creates her host bound to her key; Bob sees empty host list (never server ~/.ssh/config).
        h_resp = c_alice.post(
            "/api/ssh/hosts",
            json={
                "alias": "gpu01",
                "hostname": "10.0.0.5",
                "username": "alice",
                "port": 2222,
                "keyId": key["id"],
            },
        )
        assert h_resp.status_code == 200
        host = h_resp.json()["host"]
        assert [h["alias"] for h in c_alice.get("/api/ssh/hosts").json()["hosts"]] == ["gpu01"]
        assert c_bob.get("/api/ssh/hosts").json()["hosts"] == []

        # Verify OpenSSH argv uses -F /dev/null, IdentitiesOnly=yes, isolated key and isolated known_hosts.
        target = ctx.ssh.resolve_target(alice.id, alias="gpu01")
        argv = build_isolated_ssh_argv(target, subsystem="sftp")
        assert "-F" in argv and "/dev/null" in argv
        assert "IdentitiesOnly=yes" in argv
        assert "GlobalKnownHostsFile=/dev/null" in argv
        assert f"UserKnownHostsFile={target.known_hosts_path}" in argv
        assert str(target.private_key_path) in argv
        assert "alice@10.0.0.5" in argv

        # Alice updates her host: audit logs ssh.host_updated and invalid fingerprint is rejected.
        bad_fp = c_alice.put(
            f"/api/ssh/hosts/{host['id']}",
            json={"hostKeyFingerprint": "not-a-sha256"},
        )
        assert bad_fp.status_code == 400
        upd = c_alice.put(
            f"/api/ssh/hosts/{host['id']}",
            json={"port": 2200, "hostKeyFingerprint": "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"},
        )
        assert upd.status_code == 200
        assert upd.json()["host"]["port"] == 2200
        audit_actions = [e.action for e in ctx.audit.query(action="ssh.")]
        assert "ssh.host_updated" in audit_actions
        assert "ssh.host_created" in audit_actions

        # Deleting Alice's key also unlinks the private key file on disk.
        key_file = target.private_key_path
        assert key_file.is_file()
        assert c_alice.delete(f"/api/ssh/keys/{key['id']}").status_code == 200
        assert not key_file.exists()
        assert c_alice.delete(f"/api/ssh/hosts/{host['id']}").status_code == 200


def test_ensure_pinned_host_key_verifies_and_pins(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    from nexttex.ssh_transport import SSHError
    from texbang.ssh_service import ResolvedSshTarget, ensure_pinned_host_key

    known_hosts = tmp_path / "alice.known_hosts"
    key_file = tmp_path / "id_ed25519"
    key_file.write_text("dummy", encoding="utf-8")
    expected_fp = "SHA256:BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
    target = ResolvedSshTarget(
        host_id="h1",
        owner_user_id="u1",
        alias="gpu01",
        hostname="10.0.0.5",
        port=2222,
        username="alice",
        private_key_path=key_file,
        known_hosts_path=known_hosts,
        host_key_fingerprint=expected_fp,
    )

    def fake_run(cmd, **kwargs):
        if cmd[0] == "ssh-keyscan":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=b"[10.0.0.5]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey\n", stderr=b""
            )
        if cmd[0] == "ssh-keygen" and "-F" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")
        if cmd[0] == "ssh-keygen" and "-lf" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"256 {expected_fp} host (ED25519)\n".encode(), stderr=b"")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ensure_pinned_host_key(target)
    assert "[10.0.0.5]:2222 ssh-ed25519" in known_hosts.read_text(encoding="utf-8")

    # Mismatched fingerprint must raise SSHError and not write to known_hosts.
    bad_known = tmp_path / "bad.known_hosts"
    bad_target = ResolvedSshTarget(
        host_id="h2",
        owner_user_id="u1",
        alias="gpu02",
        hostname="10.0.0.6",
        port=22,
        username="alice",
        private_key_path=key_file,
        known_hosts_path=bad_known,
        host_key_fingerprint="SHA256:CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC",
    )
    with pytest.raises(SSHError, match="fingerprint mismatch"):
        ensure_pinned_host_key(bad_target)
    assert bad_known.read_text(encoding="utf-8") == ""


def test_ssh_browser_session_cannot_be_hijacked_across_users(ssh_lab, monkeypatch) -> None:
    fake_sftp = MagicMock()
    fake_sftp.normalize.return_value = "/home/alice"
    fake_sftp.listdir_attr.return_value = []
    monkeypatch.setattr("server.ssh_projects.connect_isolated_sftp", lambda _target: fake_sftp)

    with TestClient(server_main.app) as client:
        c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")
        c_bob = _login_as(client, "bob@lab.edu", "bob-pw-123")

        key_id = c_alice.post("/api/ssh/keys", json={"name": "k1"}).json()["key"]["id"]
        c_alice.post(
            "/api/ssh/hosts",
            json={"alias": "labgpu", "hostname": "10.0.0.9", "username": "alice", "keyId": key_id},
        )
        conn = c_alice.post("/api/ssh/connections", json={"alias": "labgpu"})
        assert conn.status_code == 200
        conn_id = conn.json()["connectionId"]

        # Alice can browse folders; Bob attempting to use Alice's connectionId gets 403!
        assert c_alice.get(f"/api/ssh/connections/{conn_id}/folders").status_code == 200
        assert c_bob.get(f"/api/ssh/connections/{conn_id}/folders").status_code == 403
        assert c_bob.delete(f"/api/ssh/connections/{conn_id}").status_code == 403
        assert c_alice.delete(f"/api/ssh/connections/{conn_id}").status_code == 204
