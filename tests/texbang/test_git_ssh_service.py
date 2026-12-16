"""Unit tests for the Git-over-SSH domain layer (`texbang/git_ssh_service.py`)."""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
import pytest

from texbang.container import build_context
from texbang.git_ssh_service import GitSshError, parse_ssh_public_key


def _make_ed25519_pub(comment: str = "laptop@test") -> tuple[str, bytes]:
    priv = ed25519.Ed25519PrivateKey.generate()
    openssh = priv.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    ).decode("ascii")
    key_blob = base64.b64decode(openssh.split()[1])
    return f"{openssh} {comment}", key_blob


def _make_ed25519_priv_pem() -> str:
    priv = ed25519.Ed25519PrivateKey.generate()
    return priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def test_parse_public_key_accepts_ed25519_and_rejects_private_or_weak_keys():
    pub_line, _blob = _make_ed25519_pub("alice@laptop")
    parsed = parse_ssh_public_key(pub_line)
    assert parsed.key_type == "ssh-ed25519"
    assert parsed.fingerprint.startswith("SHA256:")
    assert parsed.public_key.endswith("alice@laptop")

    with pytest.raises(GitSshError, match="private key"):
        parse_ssh_public_key(_make_ed25519_priv_pem())

    with pytest.raises(GitSshError, match="single OpenSSH public key"):
        parse_ssh_public_key(f"{pub_line}\n{pub_line}")

    weak_rsa = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    weak_pub = weak_rsa.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    ).decode("ascii")
    with pytest.raises(GitSshError, match="at least 2048 bits"):
        parse_ssh_public_key(weak_pub)


def test_client_key_lifecycle_uniqueness_and_authentication(tmp_path):
    ctx = build_context(tmp_path / "state")
    try:
        assert ctx.db.schema_version() >= 2
        alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "StrongPass123!")
        bob = ctx.auth.create_user("bob@lab.edu", "Bob", "StrongPass123!", role="member")

        pub_a, blob_a = _make_ed25519_pub("alice-win")
        rec = ctx.git_ssh.add_client_key(alice.id, "Alice Windows Laptop", pub_a)
        assert rec.name == "Alice Windows Laptop"
        assert rec.fingerprint.startswith("SHA256:")
        assert len(ctx.git_ssh.list_client_keys(alice.id)) == 1
        assert ctx.git_ssh.list_client_keys(bob.id) == []

        # Duplicate key on same user or another user is refused.
        with pytest.raises(GitSshError) as dup_same:
            ctx.git_ssh.add_client_key(alice.id, "Duplicate", pub_a)
        assert dup_same.value.status == 409

        with pytest.raises(GitSshError) as dup_other:
            ctx.git_ssh.add_client_key(bob.id, "Stolen key", pub_a)
        assert dup_other.value.status == 409

        # Authenticate by raw wire blob.
        authed = ctx.git_ssh.authenticate_key_blob(blob_a)
        assert authed is not None
        user, key_rec = authed
        assert user.id == alice.id
        assert key_rec.id == rec.id
        assert ctx.git_ssh.list_client_keys(alice.id)[0].last_used_at is not None

        # Disabled user cannot authenticate.
        pub_b, blob_b = _make_ed25519_pub("bob-mac")
        ctx.git_ssh.add_client_key(bob.id, "Bob Mac", pub_b)
        assert ctx.git_ssh.authenticate_key_blob(blob_b) is not None
        ctx.auth.update_user_by_admin(bob.id, status="disabled")
        assert ctx.git_ssh.authenticate_key_blob(blob_b) is None

        # Deleting removes authentication immediately.
        ctx.git_ssh.delete_client_key(alice.id, rec.id)
        assert ctx.git_ssh.authenticate_key_blob(blob_a) is None
        with pytest.raises(GitSshError) as not_found:
            ctx.git_ssh.delete_client_key(alice.id, rec.id)
        assert not_found.value.status == 404
    finally:
        ctx.close()


def test_authorize_project_acl_matrix_and_host_key_persistence(tmp_path):
    ctx = build_context(tmp_path / "state")
    try:
        admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "StrongPass123!")
        owner = ctx.auth.create_user("owner@lab.edu", "Owner", "StrongPass123!", role="member")
        editor = ctx.auth.create_user("editor@lab.edu", "Editor", "StrongPass123!", role="member")
        viewer = ctx.auth.create_user("viewer@lab.edu", "Viewer", "StrongPass123!", role="member")
        outsider = ctx.auth.create_user("outsider@lab.edu", "Outsider", "StrongPass123!", role="member")

        proj_dir = tmp_path / "paper1"
        proj_dir.mkdir()
        ctx.projects.register_project("paper1", "Paper One", proj_dir, owner_id=owner.id)
        ctx.projects.add_or_update_member("paper1", user_id=editor.id, role="editor", added_by=owner.id)
        ctx.projects.add_or_update_member("paper1", user_id=viewer.id, role="viewer", added_by=owner.id)

        # Owner and editor can both read and write.
        for u in (owner, editor):
            assert ctx.git_ssh.authorize_project(u, "paper1", write=False).id == "paper1"
            assert ctx.git_ssh.authorize_project(u, "paper1", write=True).id == "paper1"

        # Non-member lab admin is denied just like any other outsider.
        for write in (False, True):
            with pytest.raises(GitSshError) as admin_denied:
                ctx.git_ssh.authorize_project(admin, "paper1", write=write)
            assert admin_denied.value.status == 404

        # Explicit membership grants admin only the assigned project role.
        ctx.projects.add_or_update_member("paper1", user_id=admin.id, role="viewer", added_by=owner.id)
        assert ctx.git_ssh.authorize_project(admin, "paper1", write=False).id == "paper1"
        with pytest.raises(GitSshError) as admin_viewer_push:
            ctx.git_ssh.authorize_project(admin, "paper1", write=True)
        assert admin_viewer_push.value.status == 403
        ctx.projects.remove_member("paper1", admin.id)

        # Viewer can read (clone/pull) but cannot write (push).
        assert ctx.git_ssh.authorize_project(viewer, "paper1", write=False).id == "paper1"
        with pytest.raises(GitSshError) as viewer_push:
            ctx.git_ssh.authorize_project(viewer, "paper1", write=True)
        assert viewer_push.value.status == 403

        # Outsider gets denied for both read and write.
        for write in (False, True):
            with pytest.raises(GitSshError) as denied:
                ctx.git_ssh.authorize_project(outsider, "paper1", write=write)
            assert denied.value.status == 404

        # Non-existent project is never auto-created.
        with pytest.raises(GitSshError) as missing:
            ctx.git_ssh.authorize_project(owner, "does-not-exist", write=True)
        assert missing.value.status == 404

        # SSH-bound remote folder projects cannot be pushed to over Git-SSH.
        ssh_dir = tmp_path / "sshproj"
        ssh_dir.mkdir()
        ctx.projects.register_project("sshproj", "Remote", ssh_dir, owner_id=owner.id, source_kind="ssh")
        assert ctx.git_ssh.authorize_project(owner, "sshproj", write=False).id == "sshproj"
        with pytest.raises(GitSshError) as conflict:
            ctx.git_ssh.authorize_project(owner, "sshproj", write=True)
        assert conflict.value.status == 409

        # Host key is generated once and persisted across calls.
        path1, fp1 = ctx.git_ssh.ensure_server_host_key()
        path2, fp2 = ctx.git_ssh.ensure_server_host_key()
        assert path1 == path2
        assert fp1 == fp2
        assert fp1.startswith("SHA256:")
    finally:
        ctx.close()
