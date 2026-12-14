"""Regression tests for Milestone 4 (P2) server and platform consolidation."""

from __future__ import annotations

from pathlib import Path
import pytest

from nexttex.atomic import NotAFile, atomic_temp_path
from nexttex.auth import RateLimiter
from nexttex import tools
from texbang.agent_gateway import AgentGatewayError
from texbang.auth_service import AuthError
from texbang.git_ssh_service import GitSshError
from texbang.models import TexBangError
from texbang.paths import ensure_private_dir
from texbang.project_service import ProjectError
from texbang.ssh_service import SshConfigError
from texbang.web_agent_manager import WebAgentError


def test_all_domain_errors_inherit_from_texbang_error():
    for cls in (AuthError, ProjectError, SshConfigError, GitSshError, AgentGatewayError):
        err = cls("boom", status=409)
        assert isinstance(err, TexBangError)
        assert err.status == 409
    web_err = WebAgentError("nope", status=403)
    assert isinstance(web_err, TexBangError)
    assert web_err.status == 403


def test_atomic_temp_path_commits_and_cleans_up(tmp_path: Path):
    target = tmp_path / "out.bin"
    with atomic_temp_path(target, mode=0o600, durable=True) as tmp:
        tmp.write_bytes(b"payload")
        assert not target.exists()
    assert target.read_bytes() == b"payload"
    assert list(tmp_path.iterdir()) == [target]

    with pytest.raises(RuntimeError):
        with atomic_temp_path(target) as tmp:
            tmp.write_bytes(b"corrupt")
            raise RuntimeError("abort")
    assert target.read_bytes() == b"payload"
    assert list(tmp_path.iterdir()) == [target]

    folder = tmp_path / "dir"
    folder.mkdir()
    with pytest.raises(NotAFile):
        with atomic_temp_path(folder):
            pass


def test_unified_rate_limiter_backoff_and_reset():
    now = [1000.0]
    limiter = RateLimiter(
        max_delay=4.0,
        reset_after=60.0,
        grace_count=1,
        base_delay=0.25,
        clock=lambda: now[0],
    )
    assert limiter.note_failure("ip1") == 0.0
    assert limiter.note_failure("ip1") == 0.25
    assert limiter.note_failure("ip1") == 0.5
    assert limiter.delay_for("ip1") == 0.5
    now[0] += 61.0
    assert limiter.delay_for("ip1") == 0.0
    assert limiter.failure_count("ip1") == 0


def test_tools_read_config_and_find_executable(tmp_path: Path):
    (tmp_path / "config.json").write_text('{"tex": "/opt/tex"}', encoding="utf-8")
    assert tools.read_config_json(tmp_path) == {"tex": "/opt/tex"}
    assert tools.read_config_json(tmp_path / "missing") == {}

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "latexdiff.bat"
    exe.write_text("@echo off\n", encoding="utf-8")
    assert tools.find_executable_in_dir(bin_dir, "latexdiff") == str(exe)


def test_ensure_private_dir_creates_dir(tmp_path: Path):
    created = ensure_private_dir(tmp_path / "nested" / "secret")
    assert created.is_dir()


def test_rate_limiter_eviction_preserves_active_throttles_and_is_thread_safe():
    import threading

    now = [1000.0]
    limiter = RateLimiter(
        max_delay=4.0,
        reset_after=60.0,
        grace_count=1,
        base_delay=0.25,
        max_keys=10,
        clock=lambda: now[0],
    )
    # Build an actively throttled bucket first.
    limiter.note_failure("victim")
    limiter.note_failure("victim")
    limiter.note_failure("victim")
    assert limiter.delay_for("victim") == 0.5

    # Spray 20 distinct single-probe keys past max_keys=10.
    for i in range(20):
        now[0] += 0.1
        limiter.note_failure(f"spray-{i}")

    # Victim's active throttle must NOT have been wiped by single-probe spray eviction.
    assert limiter.delay_for("victim") == 0.5

    # Concurrent threads hitting the limiter must not raise RuntimeError.
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            for j in range(30):
                k = f"t{idx}-{j % 5}"
                limiter.note_failure(k)
                limiter.delay_for(k)
                if j % 4 == 0:
                    limiter.note_success(k)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_atomic_temp_path_rejects_symlink_and_write_atomically_cleans_on_encode_error(tmp_path: Path):
    from nexttex.atomic import write_atomically

    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(outside)

    with pytest.raises(NotAFile):
        with atomic_temp_path(link) as tmp:
            tmp.write_text("overwrite", encoding="utf-8")
    assert outside.read_text(encoding="utf-8") == "keep"

    target = tmp_path / "utf8.txt"
    with pytest.raises(UnicodeEncodeError):
        write_atomically(target, "\ud800")
    assert not target.exists()
    assert not any(p.name.endswith(".nexttex-tmp") for p in tmp_path.iterdir())


def test_middleware_texbang_error_handler_ws_rules_admin_demotion_and_path_fencing(tmp_path: Path):
    from fastapi.testclient import TestClient

    from server import acl, main as server_main, runtime as rt
    from server.context import reset_context

    ctx = reset_context(tmp_path / "lab-state")
    try:
        admin1 = ctx.auth.bootstrap_admin("admin1@lab.edu", "Admin1", "AdminPass123!")
        admin2 = ctx.auth.create_user("admin2@lab.edu", "Admin2", "AdminPass123!", role="admin")
        proj_dir = tmp_path / "paper"
        proj_dir.mkdir()
        (proj_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8")
        (proj_dir / ".git").mkdir()
        (proj_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (proj_dir / ".agents").mkdir()
        (proj_dir / ".agents" / "evil.py").write_text("print(1)\n", encoding="utf-8")
        outside = tmp_path / "secret.txt"
        outside.write_text("TOP_SECRET", encoding="utf-8")
        (proj_dir / "sym.txt").symlink_to(outside)

        proj = rt.REGISTRY.add(proj_dir)
        ctx.projects.register_project(proj.id, "Paper", proj_dir, owner_id=admin1.id)

        # WS_RULES must match both bare dsh-web/ and subpaths.
        rule_root, params_root = acl.match_ws_rule(f"/api/projects/{proj.id}/agent/dsh-web/")
        assert rule_root is not None and params_root["project_id"] == proj.id
        assert acl.uncovered_routes(server_main.app) == []
        assert acl.phantom_rules(server_main.app) == []

        token1, _ = ctx.auth.issue_session(admin1.id, "test")
        token2, _ = ctx.auth.issue_session(admin2.id, "test")

        with TestClient(server_main.app) as client:
            client.cookies.set(rt.COOKIE, token1)

            # Centralized TexBangError handler maps WebAgentError(404) cleanly with security headers.
            r_err = client.delete(f"/api/projects/{proj.id}/agent/conversations/nonexistent-conv-id")
            assert r_err.status_code == 404
            body = r_err.json()
            assert body["detail"] == body["error"]
            assert "x-content-type-options" in {k.lower() for k in r_err.headers}

            # Control-dir fencing across scripts, lint, words, git/diff, git/blame, comments.
            for method, url, payload in (
                ("POST", f"/api/projects/{proj.id}/scripts/run", {"path": ".agents/evil.py"}),
                ("GET", f"/api/projects/{proj.id}/lint?path=.git/config", None),
                ("GET", f"/api/projects/{proj.id}/words?path=.git/config", None),
                ("GET", f"/api/projects/{proj.id}/git/diff?path=.git/config", None),
                ("GET", f"/api/projects/{proj.id}/git/blame?path=.git/config&line=1", None),
            ):
                resp = client.request(method, url, json=payload)
                assert resp.status_code == 403, (method, url, resp.status_code, resp.text)

            # Upload refuses symlink WITHOUT copying target bytes into `.nexttex` history,
            # and refuses `..` and raw NUL filenames (sent directly so httpx does not escape NUL).
            boundary = "----TexBangSecTestBoundary"
            raw_multipart = (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="files"; filename="sym.txt"\r\n'
                "Content-Type: text/plain\r\n\r\n"
                "replacement\r\n"
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="files"; filename=".."\r\n'
                "Content-Type: text/plain\r\n\r\n"
                "dotdot\r\n"
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="files"; filename="bad\x00name.txt"\r\n'
                "Content-Type: text/plain\r\n\r\n"
                "nul\r\n"
                f"--{boundary}--\r\n"
            ).encode("latin-1")
            r_up = client.post(
                f"/api/projects/{proj.id}/upload",
                content=raw_multipart,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            assert r_up.status_code == 200
            outcomes = [row["outcome"] for row in r_up.json()["results"]]
            assert outcomes == ["refused", "refused", "refused"]
            assert outside.read_text(encoding="utf-8") == "TOP_SECRET"
            hist_dir = proj_dir / ".nexttex" / "history"
            if hist_dir.exists():
                for blob in hist_dir.rglob("*"):
                    if blob.is_file():
                        assert b"TOP_SECRET" not in blob.read_bytes()

            # Non-UTF-8 file in agent/undo returns 400 rather than 500.
            (proj_dir / "bin.dat").write_bytes(b"\xff\xfe\x00\x01")
            r_undo = client.post(
                f"/api/projects/{proj.id}/agent/undo",
                json={"path": "bin.dat", "before": "a", "after": "b"},
            )
            assert r_undo.status_code == 400

            # Admin demotion triggers revocation of demoted admin's handles.
            revoked: list[str] = []
            from server.routers import admin as admin_router

            orig_revoke = admin_router.revoke_principal

            async def _spy_revoke(uid: str, **kw):
                revoked.append(uid)
                await orig_revoke(uid, **kw)

            admin_router.revoke_principal = _spy_revoke
            try:
                r_demote = client.patch(f"/api/admin/users/{admin2.id}", json={"role": "member"})
                assert r_demote.status_code == 200
                assert admin2.id in revoked
            finally:
                admin_router.revoke_principal = orig_revoke
                assert token2  # keep referenced
    finally:
        for pid, session in list(server_main.SESSIONS.items()):
            server_main.SESSIONS.pop(pid, None)
            try:
                session.collab.close()
            except Exception:
                pass
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(tmp_path / "lab-state-after")

