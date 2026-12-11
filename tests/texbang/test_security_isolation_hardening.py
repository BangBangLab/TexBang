"""Regression suite for Batch 1 security isolation, sandbox, ACL, and revocation hardening."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from nexttex import gitrepo, prompts, sandbox, safepath, sshpaths, webbuild
from nexttex.atomic import NotAFile, write_atomically
from nexttex.harness import sandbox_exec
from nexttex.pages import Pages
from server import main as server_main
from server.context import get_context, reset_context
from server.deps import trusted_base_url
from server.revocation import active_handle_count, register_handle, revoke_principal
from texbang.project_service import ProjectError


@pytest.fixture
def lab_env(tmp_path: Path, monkeypatch):
    state_dir = tmp_path / "lab-sec"
    ctx = reset_context(state_dir)
    managed_root = tmp_path / "managed"
    managed_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed_root)
    yield server_main, ctx, tmp_path
    for pid, session in list(server_main.SESSIONS.items()):
        server_main.SESSIONS.pop(pid, None)
        try:
            session.collab.close()
        except Exception:
            pass
    server_main.REGISTRY._write([])
    ctx.close()
    reset_context(tmp_path / "lab-sec-after")


class _UserClient:
    def __init__(self, client: TestClient, cookie: str) -> None:
        self._client = client
        self.cookie = cookie
        self._headers = {"Cookie": f"{server_main.COOKIE}={cookie}"}

    def get(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.get(url, headers=headers, **kw)

    def post(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.post(url, headers=headers, **kw)

    def put(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.put(url, headers=headers, **kw)

    def patch(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.patch(url, headers=headers, **kw)

    def delete(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.delete(url, headers=headers, **kw)

    def ws(self, url: str):
        return self._client.websocket_connect(url, headers=self._headers)


def _login(client: TestClient, email: str, password: str) -> _UserClient:
    client.cookies.clear()
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    cookie = res.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return _UserClient(client, cookie)


# --- C1 & C2: Safe atomic writes and symlink rejection ----------------------


def test_c1_atomic_write_refuses_symlinks_and_randomizes_temp(tmp_path: Path):
    secret = tmp_path / "secret.txt"
    secret.write_text("original-secret", encoding="utf-8")

    # Direct symlink target is refused without touching the target file.
    link = tmp_path / "target.tex"
    link.symlink_to(secret)
    with pytest.raises(NotAFile):
        write_atomically(link, "attacker")
    assert secret.read_text(encoding="utf-8") == "original-secret"

    # Pre-planted legacy predictable `.nexttex-tmp` symlink is ignored because temp is randomized.
    normal = tmp_path / "paper.tex"
    planted = tmp_path / "paper.tex.nexttex-tmp"
    planted.symlink_to(secret)
    write_atomically(normal, "safe-content")
    assert normal.read_text(encoding="utf-8") == "safe-content"
    assert secret.read_text(encoding="utf-8") == "original-secret"


def test_c2_safepath_and_prompts_and_sandbox_exec_reject_symlinks(tmp_path: Path, monkeypatch):
    outside = tmp_path / "outside.txt"
    outside.write_text("top-secret", encoding="utf-8")
    root = tmp_path / "proj"
    (root / "prompts").mkdir(parents=True)
    (root / "prompts" / "evil.md").symlink_to(outside)

    # safepath refuses symlink components and O_NOFOLLOW reads.
    assert safepath.safe_subpath(root, "prompts", "evil.md") is None
    assert safepath.read_text_nofollow(root / "prompts" / "evil.md", root=root) is None
    with pytest.raises(PermissionError):
        safepath.ensure_private_dir_nofollow(root, "prompts", "evil.md")

    # prompts.available skips symlinked prompt files pointing outside the project.
    loaded = {p.name: p for p in prompts.available(root)}
    assert "evil" not in loaded

    # sandbox_exec refuses symlinked extra_rw_bindings.
    auth_home = tmp_path / "auth"
    auth_home.mkdir()
    bad_binding = auth_home / "codex"
    bad_binding.symlink_to(tmp_path)
    monkeypatch.setattr(sandbox_exec, "is_running_as_root", lambda: False)
    monkeypatch.setattr(
        sandbox,
        "probe_sandbox",
        lambda mode=None: sandbox.SandboxStatus(
            available=True,
            active=True,
            mode="strict",
            bwrap_path="/usr/bin/bwrap",
            version="0.9",
            reason="",
        ),
    )
    monkeypatch.setattr(sandbox_exec, "_probe_userns_support", lambda _p: True)
    with pytest.raises(PermissionError):
        sandbox_exec.prepare_harness_exec(
            "codex",
            argv=["/bin/echo", "hi"],
            project_root=root,
            auth_mode="account",
            auth_home=auth_home,
            extra_rw_bindings={bad_binding: "/opt/texbang-home/.codex"},
            mode="strict",
        )


def test_c7_sandbox_wrap_command_root_fail_closed_and_masks(tmp_path: Path, monkeypatch):
    proj = tmp_path / "paper"
    (proj / ".git" / "hooks").mkdir(parents=True)
    (proj / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (proj / ".nexttex").mkdir(parents=True)

    # Under root without bwrap, wrap_command fails closed even when mode=off.
    monkeypatch.setattr(sandbox, "is_running_as_root", lambda: True)
    monkeypatch.setattr(
        sandbox, "_probe_bwrap_capability", lambda: (False, "", "", "bwrap not installed")
    )
    with pytest.raises(sandbox.SandboxUnavailableError):
        sandbox.wrap_command(["echo", "hi"], workdir=proj, rw_paths=[proj], mode="off")

    # When bwrap is available, wrap_command includes --new-session and masks .git/.nexttex.
    monkeypatch.setattr(sandbox, "is_running_as_root", lambda: False)
    monkeypatch.setattr(
        sandbox, "_probe_bwrap_capability", lambda: (True, "/usr/bin/bwrap", "0.9", "")
    )
    monkeypatch.setattr(sandbox, "probe_userns_support", lambda _p: True)
    argv, _env = sandbox.wrap_command(
        ["pdflatex", "main.tex"],
        workdir=proj,
        rw_paths=[proj],
        mode="strict",
    )
    assert "--new-session" in argv
    assert "--unshare-user" in argv
    assert "--cap-drop" in argv
    assert str((proj / ".nexttex").resolve()) in argv
    assert str((proj / ".git" / "hooks").resolve()) in argv


# --- C4 & C6 & H2: Git isolation, SSH scope, and recursive API key crypto ---


def test_c4_git_attach_remote_validation_and_multiuser_isolation(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    gitrepo.initialise(repo)

    # Rejects unsafe schemes and newline/control injection.
    for bad_url in ("file:///etc/passwd", "ext::sh -c id", "https://example.com/a\nb.git"):
        with pytest.raises(gitrepo.GitError):
            gitrepo.attach_remote(repo, bad_url, isolate_credentials=True)

    # Multi-user mode writes credentials inside the repo, never touching ~/.git-credentials.
    gitrepo.attach_remote(
        repo,
        "https://github.com/example/paper.git",
        token="ghp_testtoken123",
        isolate_credentials=True,
    )
    cred_file = repo / ".git" / ".texbang-credentials"
    assert cred_file.is_file()
    assert (cred_file.stat().st_mode & 0o777) == 0o600


def test_c6_sshpaths_scope_isolation_and_foreign_owner_collision(lab_env):
    _main, ctx, tmp_path = lab_env
    alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
    bob = ctx.auth.create_user("bob@lab.edu", "Bob", "BobPass123!", role="member")

    dir_a = sshpaths.directory_for("gpu-node", "/data/paper", scope=f"{alice.id}:host1")
    dir_b = sshpaths.directory_for("gpu-node", "/data/paper", scope=f"{bob.id}:host2")
    assert dir_a != dir_b

    shared_root = tmp_path / "shared-proj"
    shared_root.mkdir()
    ctx.projects.register_project("proj-dup", "Alice Paper", shared_root, owner_id=alice.id)
    with pytest.raises(ProjectError) as exc_info:
        ctx.projects.register_project("proj-dup", "Hijack", shared_root, owner_id=bob.id)
    assert exc_info.value.status == 409


def test_h2_recursive_provider_api_key_encryption_at_rest(lab_env):
    _main, ctx, _tmp = lab_env
    alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
    ctx.auth.set_user_llm_config(
        alice.id,
        {
            "provider": "dsh",
            "apiKey": "sk-top-secret-top",
            "providers": {
                "dsh": {"authMode": "api_key", "apiKey": "sk-dsh-secret-999", "baseUrl": "https://api.deepseek.com"},
                "codex": {"authMode": "api_key", "apiKey": "sk-codex-secret-888"},
            },
        },
    )
    raw_row = ctx.db.query_one("SELECT llm_config_json FROM users WHERE id = ?", (alice.id,))
    raw_json = raw_row["llm_config_json"]
    assert "sk-top-secret-top" not in raw_json
    assert "sk-dsh-secret-999" not in raw_json
    assert "sk-codex-secret-888" not in raw_json
    assert "enc:v1:" in raw_json

    decrypted = ctx.auth.get_user_llm_config(alice.id)
    assert decrypted["apiKey"] == "sk-top-secret-top"
    assert decrypted["providers"]["dsh"]["apiKey"] == "sk-dsh-secret-999"
    assert decrypted["providers"]["codex"]["apiKey"] == "sk-codex-secret-888"


# --- C3, C5, H11, H12, H14: End-to-end multi-user API, ACL, and revocation --


def test_c3_c5_h11_h14_multiuser_fences_and_viewer_readonly(lab_env, monkeypatch):
    main, ctx, tmp_path = lab_env
    admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
    editor = ctx.auth.create_user("editor@lab.edu", "Editor", "EditorPass123!", role="member")
    viewer = ctx.auth.create_user("viewer@lab.edu", "Viewer", "ViewerPass123!", role="member")

    # H14: Self-register invite never revokes an existing pending admin-issued invite.
    _raw_adm, adm_inv = ctx.auth.create_invite("newbie@lab.edu", role="admin", created_by=admin.id)
    assert ctx.auth.create_self_register_invite("newbie@lab.edu") is None
    still_open = [i for i in ctx.auth.list_invites() if i.id == adm_inv.id][0]
    assert still_open.revoked_at is None

    # H14: trusted_base_url rejects Host header injection and honors TEXBANG_PUBLIC_URL.
    class _FakeURL:
        scheme = "http"
        netloc = "127.0.0.1:8450"

    class _FakeClient:
        host = "10.0.0.5"

    class _FakeReq:
        url = _FakeURL()
        client = _FakeClient()
        headers = {"host": "evil.com/path@attacker"}

    assert trusted_base_url(_FakeReq()) == "http://127.0.0.1:8450"
    monkeypatch.setenv("TEXBANG_PUBLIC_URL", "https://tex.lab.example.edu/")
    assert trusted_base_url(_FakeReq()) == "https://tex.lab.example.edu"

    # Build a project with git config, a second .tex file, and a published page.
    proj_dir = tmp_path / "paper"
    proj_dir.mkdir()
    (proj_dir / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n", encoding="utf-8")
    (proj_dir / "supplement.tex").write_text("\\documentclass{article}\n\\begin{document}\nSupp\n\\end{document}\n", encoding="utf-8")
    (proj_dir / "references.bib").write_text("", encoding="utf-8")
    (proj_dir / ".git").mkdir()
    (proj_dir / ".git" / "config").write_text("[remote \"origin\"]\n\turl = https://secret@example.com/r.git\n", encoding="utf-8")
    outside_dir = tmp_path / "other-user-pdfs"
    outside_dir.mkdir()
    (outside_dir / "private.pdf").write_bytes(b"%PDF-1.4\n")

    reg = main.REGISTRY.add(proj_dir)
    pid = reg.id
    ctx.projects.register_project(pid, "Paper", proj_dir, owner_id=editor.id)
    ctx.projects.add_or_update_member(pid, user_id=viewer.id, role="viewer", added_by=editor.id)

    Pages(proj_dir / ".nexttex").save("board", "<html><head></head><body>ok</body></html>")

    with TestClient(main.app) as client:
        # H14: HTTPS TEXBANG_PUBLIC_URL sets Secure flag on session cookie.
        login_resp = client.post("/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"})
        assert login_resp.status_code == 200
        set_cookie = login_resp.headers.get("set-cookie", "")
        assert "secure" in set_cookie.lower()
        client.cookies.clear()
        monkeypatch.delenv("TEXBANG_PUBLIC_URL", raising=False)

        admin_c = _login(client, "admin@lab.edu", "AdminPass123!")
        editor_c = _login(client, "editor@lab.edu", "EditorPass123!")
        viewer_c = _login(client, "viewer@lab.edu", "ViewerPass123!")

        # H14: Non-admin /api/instance hides INSTALL_ROOT.
        assert admin_c.get("/api/instance").json()["root"] != ""
        assert editor_c.get("/api/instance").json()["root"] == ""

        # C3: Reading/writing/duplicating control paths is refused.
        assert editor_c.get(f"/api/projects/{pid}/file", params={"path": ".git/config"}).status_code == 403
        assert editor_c.put(
            f"/api/projects/{pid}/file", json={"path": ".git/config", "text": "pwn", "create": True}
        ).status_code == 403
        assert editor_c.put(
            f"/api/projects/{pid}/file", json={"path": "latexmkrc", "text": "system('id');", "create": True}
        ).status_code == 403
        assert editor_c.post(
            f"/api/projects/{pid}/file/duplicate", json={"path": ".git"}
        ).status_code == 403
        assert editor_c.post(
            f"/api/projects/{pid}/agent/undo",
            json={"path": ".git/config", "before": "a", "after": "b"},
        ).status_code == 403

        # C3: Non-admin cannot enable -shell-escape when bwrap sandbox is inactive.
        monkeypatch.setattr(
            sandbox,
            "probe_sandbox",
            lambda: sandbox.SandboxStatus(
                active=False,
                mode="off",
                available=False,
                bwrap_path="",
                version="",
                reason="off",
            ),
        )
        assert editor_c.post(f"/api/projects/{pid}/shell-escape", json={"allow": True}).status_code == 403

        # C5: Non-admin cannot scan host folders outside the project via library/scan.
        assert editor_c.post(
            f"/api/projects/{pid}/library/scan", json={"path": str(outside_dir)}
        ).status_code == 403

        # H11: Archived project opened by viewer stays archived.
        assert editor_c.post(f"/api/projects/{pid}/state", json={"state": "archived"}).status_code == 200
        open_v = viewer_c.post(f"/api/projects/{pid}/open")
        assert open_v.status_code == 200
        assert open_v.json()["canEdit"] is False
        reg_state = [p["state"] for p in main.REGISTRY.list() if p["id"] == pid][0]
        assert reg_state == "archived"

        # H11: Viewer cannot register/remove previews or mutate shared editor state.
        assert viewer_c.post(f"/api/projects/{pid}/previews", json={"path": "supplement.tex"}).status_code == 403
        assert viewer_c.delete(f"/api/projects/{pid}/previews", params={"path": "main.tex"}).status_code == 403
        assert "supplement.tex" not in main.SESSIONS[pid].documents

        # H11: Viewer GET /context does not write AGENTS.md.
        assert viewer_c.get(f"/api/projects/{pid}/context").status_code == 200
        assert not (proj_dir / "AGENTS.md").exists()

        # H11: Viewer GET /pages/{name} does NOT receive the write key or state connect-src.
        viewer_page = viewer_c.get(f"/api/projects/{pid}/pages/board")
        assert viewer_page.status_code == 200
        assert "key=" not in viewer_page.text
        assert "connect-src 'none'" in viewer_page.headers["content-security-policy"]
        editor_page = editor_c.get(f"/api/projects/{pid}/pages/board")
        assert editor_page.status_code == 200
        assert "key=" in editor_page.text

        # H11: Viewer GET /download?format=pdf does not trigger a compile when unbuilt (returns 409).
        assert viewer_c.get(f"/api/projects/{pid}/download", params={"format": "pdf"}).status_code == 409

        # H11: Non-admin POST /agent/model does NOT mutate global rt.SETTINGS.model.
        prev_global_model = main.SETTINGS.model
        res_model = editor_c.post(f"/api/projects/{pid}/agent/model", json={"model": "claude-sonnet-5"})
        assert res_model.status_code == 200, res_model.text
        assert main.SETTINGS.model == prev_global_model


def test_h12_sync_manifest_read_only_and_revocation_hub(lab_env):
    from pycrdt import Doc, Map, create_sync_message, create_update_message

    main, ctx, tmp_path = lab_env
    admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
    member = ctx.auth.create_user("member@lab.edu", "Member", "MemberPass123!", role="member")

    proj_dir = tmp_path / "collab-proj"
    proj_dir.mkdir()
    (proj_dir / "main.tex").write_text("hello\n", encoding="utf-8")
    reg = main.REGISTRY.add(proj_dir)
    pid = reg.id
    ctx.projects.register_project(pid, "Collab", proj_dir, owner_id=admin.id)
    ctx.projects.add_or_update_member(pid, user_id=member.id, role="editor", added_by=admin.id)

    with TestClient(main.app) as client:
        admin_c = _login(client, "admin@lab.edu", "AdminPass123!")
        member_c = _login(client, "member@lab.edu", "MemberPass123!")
        assert admin_c.post(f"/api/projects/{pid}/open").status_code == 200

        # H12: Client writes to /sync/manifest (e.g. tampering with comments) are ignored.
        with member_c.ws(f"/api/projects/{pid}/sync/manifest") as ws:
            _server_step1 = ws.receive_bytes()
            client_doc = Doc()
            comments = client_doc.get("comments", type=Map)
            comments["forged"] = {"body": "tampered"}
            ws.send_bytes(create_update_message(client_doc.get_update()))
            # Follow up with a read sync step 1 to ensure the server processed earlier frames.
            ws.send_bytes(create_sync_message(Doc()))
            _reply = ws.receive_bytes()

        server_comments = main.SESSIONS[pid].collab.manifest.get("comments", type=Map)
        assert "forged" not in dict(server_comments)

        # H12: Revocation hub closes registered handles on member downgrade / removal.
        closed_events: list[str] = []
        unreg_ro = register_handle(
            member.id,
            project_id=pid,
            write_only=False,
            close_cb=lambda: closed_events.append("sse"),
        )
        unreg_rw = register_handle(
            member.id,
            project_id=pid,
            write_only=True,
            close_cb=lambda: closed_events.append("pty"),
        )
        try:
            assert active_handle_count(member.id) == 2

            # Downgrading to viewer closes write-only handles (PTY/DSH) but keeps SSE open.
            res_down = admin_c.patch(
                f"/api/projects/{pid}/members/{member.id}", json={"role": "viewer"}
            )
            assert res_down.status_code == 200, res_down.text
            assert closed_events == ["pty"]
            assert active_handle_count(member.id) == 1

            # Removing member closes remaining SSE handle as well.
            res_rm = admin_c.delete(f"/api/projects/{pid}/members/{member.id}")
            assert res_rm.status_code == 200, res_rm.text
            assert closed_events == ["pty", "sse"]
            assert active_handle_count(member.id) == 0
        finally:
            unreg_ro()
            unreg_rw()

        # Disabling a user revokes global handles across projects.
        global_closed: list[str] = []
        unreg_global = register_handle(
            member.id,
            project_id=None,
            write_only=True,
            close_cb=lambda: global_closed.append("login_ws"),
        )
        try:
            res_dis = admin_c.patch(f"/api/admin/users/{member.id}", json={"status": "disabled"})
            assert res_dis.status_code == 200, res_dis.text
            assert global_closed == ["login_ws"]
        finally:
            unreg_global()

        # Direct revoke_principal on SyncHub connection marks alive=False with code 1008.
        sync = main.SESSIONS[pid].sync
        fake_conn = sync._join("text/f1", read_only=False, principal_id="u_test", session_id="ses_1")
        assert fake_conn.read_only is False
        asyncio.run(revoke_principal("u_test", project_id=pid, downgrade_to_readonly=True, stop_dsh=False))
        assert fake_conn.read_only is True
        assert fake_conn.alive is True
        asyncio.run(revoke_principal("u_test", project_id=pid, stop_dsh=False))
        assert fake_conn.alive is False
        assert fake_conn.close_code == 1008
        sync._leave(fake_conn)
