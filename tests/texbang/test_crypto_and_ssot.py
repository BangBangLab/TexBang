"""Tests for at-rest credential encryption and atomic project relocation/SSOT."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3

from texbang.container import reset_context
from texbang.crypto import ENCRYPTED_PREFIX, KEY_FILENAME


def test_secrets_are_encrypted_at_rest_and_in_online_backups(tmp_path: Path) -> None:
    state_dir = tmp_path / "encrypted-state"
    ctx = reset_context(state_dir)
    try:
        alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
        ctx.auth.set_lab_setting(
            "smtp",
            {"host": "smtp.lab.edu", "port": 587, "username": "bot", "password": "smtp-plain-secret-password"},
        )
        ctx.auth.set_lab_setting(
            "llm_gateway",
            {"provider": "openai", "baseUrl": "https://llm.lab.edu/v1", "apiKey": "sk-lab-plain-gateway-key"},
        )
        ctx.auth.set_user_llm_config(
            alice.id,
            {"provider": "openai", "baseUrl": "https://me.lab.edu/v1", "apiKey": "sk-alice-personal-key"},
        )

        # Runtime APIs transparently decrypt all stored secrets.
        assert ctx.auth.get_lab_setting("smtp")["password"] == "smtp-plain-secret-password"
        assert ctx.auth.get_lab_setting("llm_gateway")["apiKey"] == "sk-lab-plain-gateway-key"
        assert ctx.auth.get_user_llm_config(alice.id)["apiKey"] == "sk-alice-personal-key"

        # Key file sits outside the DB with 0600 permissions.
        key_file = state_dir / KEY_FILENAME
        assert key_file.is_file()
        if os.name == "posix":
            assert (key_file.stat().st_mode & 0o777) == 0o600

        # Online SQLite backup must contain ciphertext only, zero plaintext secrets.
        backup_path = ctx.db.backup_to(tmp_path / "backup.db")
        raw_bytes = backup_path.read_bytes()
        assert b"smtp-plain-secret-password" not in raw_bytes
        assert b"sk-lab-plain-gateway-key" not in raw_bytes
        assert b"sk-alice-personal-key" not in raw_bytes

        conn = sqlite3.connect(str(backup_path))
        try:
            smtp_raw = conn.execute("SELECT value_json FROM lab_settings WHERE key='smtp'").fetchone()[0]
            gw_raw = conn.execute("SELECT value_json FROM lab_settings WHERE key='llm_gateway'").fetchone()[0]
            user_raw = conn.execute("SELECT llm_config_json FROM users WHERE id=?", (alice.id,)).fetchone()[0]
            assert ENCRYPTED_PREFIX in smtp_raw
            assert ENCRYPTED_PREFIX in gw_raw
            assert ENCRYPTED_PREFIX in user_raw
        finally:
            conn.close()
    finally:
        ctx.close()
        reset_context(tmp_path / "encrypted-state-after")


def test_project_relocate_preserves_members_tokens_bindings_and_conversations(tmp_path: Path) -> None:
    ctx = reset_context(tmp_path / "relocate-state")
    try:
        alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
        bob = ctx.auth.create_user("bob@lab.edu", "Bob", "BobPass123!", role="member")

        old_dir = tmp_path / "old-paper"
        new_dir = tmp_path / "new-paper"
        old_dir.mkdir()
        new_dir.mkdir()

        ctx.projects.register_project("proj_old", "Paper", old_dir, owner_id=alice.id, source_kind="local")
        ctx.projects.add_or_update_member("proj_old", user_id=bob.id, role="editor", added_by=alice.id)
        _raw_tok, tok = ctx.agent_gw.create_token("proj_old", "ClaudeSSH", scopes=["read", "write"], created_by=alice.id)
        conv = ctx.web_agent.ensure_default_shared("proj_old", creator_id=alice.id)
        ctx.auth.set_preference(bob.id, "project:proj_old", "active_conv", conv.id)
        host = ctx.ssh.create_host(alice.id, alias="gpu1", hostname="10.0.0.1", username="alice")
        ctx.ssh.bind_project("proj_old", alice.id, host.id, "/work/paper", allow_remote_exec=True)

        moved = ctx.projects.relocate_project("proj_old", "proj_new", new_dir, name="Moved Paper")
        assert moved is not None
        assert moved.id == "proj_new"
        assert moved.name == "Moved Paper"
        assert moved.root_path == str(new_dir.resolve())

        # Every child record survived intact under proj_new (no ON DELETE CASCADE wipe!).
        assert ctx.projects.get_project("proj_old") is None
        assert ctx.projects.role_for("proj_new", alice.id) == "owner"
        assert ctx.projects.role_for("proj_new", bob.id) == "editor"
        assert [t.id for t in ctx.agent_gw.list_tokens("proj_new")] == [tok.id]
        binding = ctx.ssh.get_project_binding("proj_new")
        assert binding is not None and binding["allowRemoteExec"] is True
        assert ctx.auth.get_preference(bob.id, "project:proj_new", "active_conv") == conv.id
        convs = ctx.db.query_all("SELECT id FROM agent_conversations WHERE project_id = 'proj_new'")
        assert [r["id"] for r in convs] == [conv.id]
    finally:
        ctx.close()
        reset_context(tmp_path / "relocate-state-after")
