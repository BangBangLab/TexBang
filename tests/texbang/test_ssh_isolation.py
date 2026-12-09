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


def _login(client: TestClient, email: str, password: str) -> None:
    assert client.post("/api/login", json={"email": email, "password": password}).status_code == 200


def test_ssh_keys_and_hosts_are_isolated_per_user(ssh_lab) -> None:
    ctx = ssh_lab["ctx"]
    alice = ssh_lab["alice"]

    with TestClient(server_main.app) as c_alice, TestClient(server_main.app) as c_bob:
        _login(c_alice, "alice@lab.edu", "alice-pw-123")
        _login(c_bob, "bob@lab.edu", "bob-pw-123")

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

        # Deleting Alice's key also unlinks the private key file on disk.
        key_file = target.private_key_path
        assert key_file.is_file()
        assert c_alice.delete(f"/api/ssh/keys/{key['id']}").status_code == 200
        assert not key_file.exists()
        assert c_alice.delete(f"/api/ssh/hosts/{host['id']}").status_code == 200


def test_ssh_browser_session_cannot_be_hijacked_across_users(ssh_lab, monkeypatch) -> None:
    fake_sftp = MagicMock()
    fake_sftp.normalize.return_value = "/home/alice"
    fake_sftp.listdir_attr.return_value = []
    monkeypatch.setattr("server.ssh_projects.connect_isolated_sftp", lambda _target: fake_sftp)

    with TestClient(server_main.app) as c_alice, TestClient(server_main.app) as c_bob:
        _login(c_alice, "alice@lab.edu", "alice-pw-123")
        _login(c_bob, "bob@lab.edu", "bob-pw-123")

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
