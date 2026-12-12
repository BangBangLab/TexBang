"""Batch 2 regression tests: Harness + Git-SSH, PTY, DSH WebUI, Compile, MCP, WebPreviews, Comments, Trash, Downloads."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import pytest
from starlette.testclient import TestClient

from nexttex import gitrepo, venues, webbuild
from nexttex.context import ProjectContext
from nexttex.compile import CompileResult, CompileScheduler, Outcome, ProjectPaths
from nexttex.harness.config_store import prepare_codex_config, prepare_dsh_config
from nexttex.harness.dsh_web import DshWebError, DshWebInstance, DshWebManager, _read_stream_lines
from nexttex.harness.workspace_sync import build_context_block, sync_project_commands
from nexttex.history import History
from nexttex.latexlog import Diagnostic, ParsedLog
from nexttex.preamble_cache import preamble_fingerprint
from nexttex.sandbox import SandboxUnavailableError
from nexttex.trash import Trash
from server import main as server_main
from server.collab import persist
from server.collab.comments import CommentError, Comments
from server.collab.store import CollabStore
from server.context import reset_context
from server.git_ssh_sync import GitSyncContext, prepare_repo_for_ssh
from server.routers.dsh_web_proxy import _build_downstream_headers
from server.webpreviews import WebPreviews
from texbang.agent_gateway import compute_patched_text
from texbang.db import Database
from texbang.mailer import SmtpConfig


def test_h1_harness_commands_do_not_block_git_ssh_snapshot(tmp_path: Path) -> None:
    """Syncing Harness `.agents`/`.claude` commands must not pollute Git-SSH working trees."""
    ctx = reset_context(tmp_path / "h1-state")
    try:
        proj = tmp_path / "paper"
        proj.mkdir()
        (proj / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
        (proj / "prompts").mkdir()
        (proj / "prompts" / "polish.md").write_text("Polish the introduction.\n")

        sync_project_commands(proj)
        assert (proj / ".agents" / ".gitignore").read_text(encoding="utf-8").strip() == "*"
        assert (proj / ".claude" / ".gitignore").read_text(encoding="utf-8").strip() == "*"

        gitrepo.initialise(proj)
        reg = server_main.REGISTRY.add(proj)
        ctx.projects.register_project(reg.id, "paper", proj)
        sync = GitSyncContext(server_main.SESSIONS.get, server_main.REGISTRY.touch, tmp_path)
        snapshot = asyncio.run(prepare_repo_for_ssh(reg.id, sync, allow_mutate=True))
        try:
            tracked = gitrepo._run(proj, "ls-files").splitlines()
            assert "main.tex" in tracked
            assert not any(p.startswith((".agents/", ".claude/", ".nexttex/")) for p in tracked)
        finally:
            if snapshot.ephemeral_dir is not None:
                snapshot.ephemeral_dir.cleanup()
            server_main.REGISTRY.remove(proj)
    finally:
        reset_context(None)


def test_h1_read_only_git_ssh_snapshot_uses_ephemeral_repo(tmp_path: Path) -> None:
    """Read-only Git-SSH snapshot (`allow_mutate=False`) must never create `.git` in the live project."""
    ctx = reset_context(tmp_path / "h1-ro-state")
    try:
        proj = tmp_path / "viewer-paper"
        proj.mkdir()
        (proj / "main.tex").write_text("\\documentclass{article}\\begin{document}V\\end{document}\n")

        reg = server_main.REGISTRY.add(proj)
        ctx.projects.register_project(reg.id, "viewer-paper", proj)
        sync = GitSyncContext(server_main.SESSIONS.get, server_main.REGISTRY.touch, tmp_path)
        snapshot = asyncio.run(prepare_repo_for_ssh(reg.id, sync, allow_mutate=False))
        try:
            assert not (proj / ".git").exists()
            assert snapshot.ephemeral_dir is not None
            assert (snapshot.root / ".git").is_dir()
        finally:
            if snapshot.ephemeral_dir is not None:
                snapshot.ephemeral_dir.cleanup()
            server_main.REGISTRY.remove(proj)
    finally:
        reset_context(None)


def test_h5_database_close_current_thread_releases_connection(tmp_path: Path) -> None:
    """Worker threads calling `close_current_thread()` must not leak SQLite connections."""
    db = Database(tmp_path / "state.db")
    try:
        import threading

        def worker() -> None:
            db.query_one("SELECT 1")
            db.close_current_thread()

        for _ in range(10):
            t = threading.Thread(target=worker)
            t.start()
            t.join(timeout=5)
        assert len(db._all_connections) <= 1
    finally:
        db.close()


def test_h3_compute_patched_text_supports_append_at_eof() -> None:
    """`start_line == len(lines) + 1` must append cleanly instead of raising out-of-range."""
    updated, landing = compute_patched_text("line1\nline2", start_line=3, new_text="line3\n")
    assert updated == "line1\nline2\nline3\n"
    assert landing == 3


def test_h3_texbang_compile_reads_duration_and_log_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP/REST `texbang_compile` must read `CompileResult.duration` and `log.diagnostics`."""
    ctx = reset_context(tmp_path / "agent-compile-state")
    try:
        admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        proj_dir = tmp_path / "paper-mcp"
        proj_dir.mkdir()
        main_tex = proj_dir / "main.tex"
        main_tex.write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
        registered = server_main.REGISTRY.add(proj_dir)
        pid = registered.id
        ctx.projects.register_project(pid, "paper-mcp", proj_dir, owner_id=admin.id)
        raw_token, _rec = ctx.agent_gw.create_token(
            pid, "TestAgent", scopes=("read", "write", "compile", "comment"), created_by=admin.id
        )

        from server.session import ProjectSession

        async def fake_compile(self, *, document=None, force_full=False, cause="agent"):
            parsed = ParsedLog(
                diagnostics=[
                    Diagnostic(severity="warning", message="Overfull hbox", file=main_tex, line=2)
                ]
            )
            return CompileResult(
                outcome=Outcome.OK,
                log=parsed,
                pdf=None,
                duration=1.25,
                scope="full",
                engine_pass="fast",
            )

        monkeypatch.setattr(ProjectSession, "compile", fake_compile)
        with TestClient(server_main.app) as client:
            res = client.post(
                f"/api/agent-api/v1/projects/{pid}/compile",
                headers={"Authorization": f"Bearer {raw_token}"},
                json={},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["outcome"] == "ok"
            assert body["durationMs"] == 1250
            assert body["diagnostics"] == [
                {"severity": "warning", "message": "Overfull hbox", "file": "main.tex", "line": 2}
            ]
    finally:
        server_main.REGISTRY.remove(proj_dir)
        reset_context(None)


def test_h4_compile_strict_sandbox_unavailable_no_unbound_local_and_include_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SandboxUnavailableError` must not raise UnboundLocalError; `\\include` cannot escape `build_dir`."""
    proj = tmp_path / "paper"
    proj.mkdir()
    outside = tmp_path / "outside.aux"
    outside.write_text("keep-me\n", encoding="utf-8")
    main = proj / "main.tex"
    main.write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\include{../outside}\n"
        "\\include{/tmp/abs-evil}\n"
        "\\include{chapters/ch1}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    build_dir = proj / "build"
    paths = ProjectPaths(root=proj, main=main, build_dir=build_dir)
    sched = CompileScheduler(paths)

    assert sched._safe_build_target("../outside", ".aux") is None
    assert sched._safe_build_target("/tmp/abs-evil", ".aux") is None
    safe_ch = sched._safe_build_target("chapters/ch1", ".aux")
    assert safe_ch is not None and safe_ch.is_relative_to(build_dir.resolve())

    sched._clean(main.read_text(encoding="utf-8"))
    assert outside.is_file()

    import nexttex.sandbox as sb_mod

    def fail_wrap(*args: Any, **kwargs: Any):
        raise SandboxUnavailableError("bwrap unavailable in test")

    monkeypatch.setattr(sb_mod, "wrap_command", fail_wrap)
    result = asyncio.run(sched.build(force_full=True))
    assert result.outcome is Outcome.NO_ENGINE


def test_h8_dsh_web_concurrent_cap_epoch_and_large_stdout(tmp_path: Path) -> None:
    """Concurrent DSH opens must respect `max_per_user`, honour epoch stops, and handle >64 KiB lines."""

    async def scenario() -> None:
        # 1. >64 KiB single line on stdout must not raise LimitOverrunError or deadlock.
        reader = asyncio.StreamReader()
        reader.feed_data(b"A" * 100_000 + b"\nshort line\n")
        reader.feed_eof()
        lines = [line async for line in _read_stream_lines(reader)]
        assert len(lines) == 2
        assert lines[0].endswith("...")
        assert lines[1] == "short line"

        # 2. Concurrent `ensure_running` cannot exceed `max_per_user` and `stop_user` cancels mid-spawn.
        ports = iter(range(43000, 44000))
        spawn_started = asyncio.Event()
        allow_finish = asyncio.Event()

        class SlowFakeManager(DshWebManager):
            async def _spawn(self, **kwargs: Any) -> DshWebInstance:
                if kwargs["project_id"] == "race-proj":
                    spawn_started.set()
                    await allow_finish.wait()
                else:
                    await asyncio.sleep(0.01)
                port = next(ports)
                return DshWebInstance(
                    user_scope=kwargs["user_scope"],
                    project_id=kwargs["project_id"],
                    project_root=kwargs["project_root"],
                    dsh_dir=tmp_path / kwargs["project_id"],
                    port=port,
                    cookie_header=f"dsh-auth-x={port}",
                    config_fingerprint=kwargs["fingerprint"],
                    process=None,
                    prepared=None,
                    created_at=self._clock(),
                    last_active=self._clock(),
                )

        mgr = SlowFakeManager(max_per_user=3)
        tasks = []
        for idx in range(6):
            p = tmp_path / f"p{idx}"
            p.mkdir(exist_ok=True)
            tasks.append(
                asyncio.create_task(
                    mgr.ensure_running(
                        "u1",
                        f"proj-{idx}",
                        project_root=p,
                        state_dir=tmp_path / f"s{idx}",
                        auth_home=tmp_path / "ah",
                        api_key="sk-test",
                    )
                )
            )
        await asyncio.gather(*tasks)
        assert mgr.active_count("u1") <= 3
        assert mgr._locks == {}
        assert mgr._user_locks == {}

        # 3. `stop_user` while `_spawn` is in flight must reject the stale instance.
        race_dir = tmp_path / "race"
        race_dir.mkdir()
        spawn_task = asyncio.create_task(
            mgr.ensure_running(
                "u2",
                "race-proj",
                project_root=race_dir,
                state_dir=tmp_path / "s-race",
                auth_home=tmp_path / "ah2",
                api_key="sk-test",
            )
        )
        await spawn_started.wait()
        await mgr.stop_user("u2")
        allow_finish.set()
        with pytest.raises(DshWebError):
            await spawn_task
        assert mgr.active_count("u2") == 0
        await mgr.shutdown()

    asyncio.run(scenario())


def test_h8_dsh_proxy_location_rewrite_and_file_csp() -> None:
    """Proxy must rewrite absolute loopback `Location` headers and isolate file-preview routes."""
    headers = _build_downstream_headers(
        {"Location": "http://127.0.0.1:41234/settings", "Content-Type": "text/html"},
        project_id="proj1",
        port=41234,
        subpath="",
    )
    assert headers["Location"] == "/api/projects/proj1/agent/dsh-web/settings"
    assert headers["x-content-type-options"] == "nosniff"

    file_headers = _build_downstream_headers(
        {"Content-Type": "text/html"},
        project_id="proj1",
        port=41234,
        subpath="api/files/evil.html",
    )
    assert file_headers["content-disposition"] == "attachment"
    assert "sandbox" in file_headers["content-security-policy"]
    assert "default-src 'none'" in file_headers["content-security-policy"]


def test_h9_codex_clear_key_removes_auth_and_dsh_preserves_other_plugins(tmp_path: Path) -> None:
    """Clearing CodeX API key removes old `auth.json`; DSH keeps user-added plugins."""
    home = tmp_path / "user-home"
    codex_dir = home / ".codex-apikey"
    prepare_codex_config(codex_dir, auth_mode="api_key", api_key="sk-secret", base_url="", model="o3")
    auth_file = codex_dir / "auth.json"
    assert auth_file.is_file()

    prepare_codex_config(codex_dir, auth_mode="api_key", api_key="", base_url="", model="o3")
    assert not auth_file.exists()

    dsh_dir = home / ".dsh"
    patch_file = dsh_dir / "cordis.patch.yml"
    patch_file.parent.mkdir(parents=True, exist_ok=True)
    patch_file.write_text(
        "- id: my-custom-plugin\n"
        "  config:\n"
        "    items:\n"
        "      - alpha\n"
        "      - beta\n",
        encoding="utf-8",
    )
    prepare_dsh_config(dsh_dir, model="deepseek-reasoner")
    after = patch_file.read_text(encoding="utf-8")
    assert "my-custom-plugin" in after
    assert "alpha" in after
    assert "deepseek-reasoner" in after


def test_h13_broken_local_template_skipped_and_symlink_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One broken local template must not crash `venues.templates()`; symlinks are never copied."""
    local_root = tmp_path / "local-templates"
    broken = local_root / "broken-tpl"
    broken.mkdir(parents=True)
    (broken / "template.toml").write_text("not valid toml === [", encoding="utf-8")

    good = local_root / "good-tpl"
    good.mkdir(parents=True)
    (good / "template.toml").write_text(
        'title = "Good Local"\nkind = "xjtu"\norder = 1\nscaffold = false\n',
        encoding="utf-8",
    )
    (good / "main.tex").write_text("\\documentclass{article}\\begin{document}Ok\\end{document}\n")
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP SECRET", encoding="utf-8")
    (good / "leak.tex").symlink_to(outside)

    monkeypatch.setenv("TEXBANG_LOCAL_TEMPLATES_DIR", str(local_root))
    venues.forget()
    try:
        all_tpls = venues.templates()
        names = [t.name for t in all_tpls]
        assert "good-tpl" in names
        assert "broken-tpl" not in names
        copied = [p.name for p in venues.files("good-tpl")]
        assert "main.tex" in copied
        assert "leak.tex" not in copied
    finally:
        venues.forget()


def test_h13_trash_restore_cross_device_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Trash.restore()` must fall back to `shutil.move` when `rename()` raises EXDEV."""
    proj = tmp_path / "proj"
    proj.mkdir()
    doc = proj / "chapter.tex"
    doc.write_text("Hello chapter\n", encoding="utf-8")
    hist = History(tmp_path / "history")
    trash = Trash(tmp_path / "trash", hist, proj)

    entry = trash.delete(doc)
    assert not doc.exists()

    orig_rename = Path.rename

    def fail_exdev(self: Path, target: Path):
        if self == trash.payload_of(entry):
            raise OSError(18, "Invalid cross-device link")
        return orig_rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_exdev)
    restored = trash.restore(entry.id)
    assert restored["restored"] == ["chapter.tex"]
    assert doc.read_text(encoding="utf-8") == "Hello chapter\n"


def test_h13_webpreviews_flush_before_revision_and_close_raises_build_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`WebPreviews._build()` must flush before snapshotting `revision` so it does not self-invalidate."""
    proj_dir = tmp_path / "paper"
    proj_dir.mkdir()
    (proj_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")

    from nexttex.project import Project

    proj = Project.open(proj_dir)
    build_calls = 0

    def fake_build(project, main, stop):
        nonlocal build_calls
        build_calls += 1
        bid = "a" * 64
        out = webbuild.store(project.id) / bid
        (out / "site").mkdir(parents=True, exist_ok=True)
        (out / "site" / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        (out / "website.zip").write_bytes(b"PK")
        (out / "warnings.txt").write_text("", encoding="utf-8")
        return bid

    monkeypatch.setattr(webbuild, "store", lambda pid: tmp_path / "wb" / pid)
    monkeypatch.setattr(webbuild, "build", fake_build)

    async def scenario() -> None:
        flushed = False

        def flush() -> None:
            nonlocal flushed
            if not flushed:
                flushed = True
                previews.changed(["main.tex"])

        previews = WebPreviews(proj, flush=flush, owners=lambda p, names: list(names))
        res = await previews.request("main.tex")
        assert res["build"] == "a" * 64
        assert build_calls == 1

    asyncio.run(scenario())


def test_h15_chinese_filename_downloads_do_not_crash_with_500(tmp_path: Path) -> None:
    """Downloading Chinese-named project/files or history blobs/exports must not raise UnicodeEncodeError."""
    ctx = reset_context(tmp_path / "cn-dl-state")
    try:
        admin = ctx.auth.bootstrap_admin("cn@lab.edu", "CN Admin", "AdminPass123!")
        proj_dir = tmp_path / "毕业论文测试"
        proj_dir.mkdir()
        cn_file = proj_dir / "第一章.tex"
        cn_file.write_text("\\documentclass{article}\\begin{document}中文\\end{document}\n", encoding="utf-8")
        registered = server_main.REGISTRY.add(proj_dir)
        pid = registered.id
        ctx.projects.register_project(pid, "毕业论文测试", proj_dir, owner_id=admin.id)

        with TestClient(server_main.app) as client:
            assert client.post(
                "/api/login", json={"email": "cn@lab.edu", "password": "AdminPass123!"}
            ).status_code == 200
            assert client.post(f"/api/projects/{pid}/open").status_code == 200
            put_res = client.put(
                f"/api/projects/{pid}/file",
                json={
                    "path": "第一章.tex",
                    "text": "\\documentclass{article}\\begin{document}中文版本2\\end{document}\n",
                },
            )
            assert put_res.status_code == 200
            hist_res = client.get(f"/api/projects/{pid}/history", params={"path": "第一章.tex"})
            assert hist_res.status_code == 200
            versions = hist_res.json()["versions"]
            assert versions
            sha = versions[0]["sha"]

            zip_res = client.get(f"/api/projects/{pid}/download")
            assert zip_res.status_code == 200
            assert "filename*=utf-8''" in zip_res.headers.get("content-disposition", "").lower()

            file_res = client.get(f"/api/projects/{pid}/download", params={"path": "第一章.tex"})
            assert file_res.status_code == 200
            assert "filename*=utf-8''" in file_res.headers.get("content-disposition", "").lower()

            blob_res = client.get(
                f"/api/projects/{pid}/history/blob",
                params={"path": "第一章.tex", "sha": sha, "download": "true"},
            )
            assert blob_res.status_code == 200
            assert "filename*=utf-8''" in blob_res.headers.get("content-disposition", "").lower()

            exp_res = client.get(
                f"/api/projects/{pid}/history/export",
                params={"path": "第一章.tex"},
            )
            assert exp_res.status_code == 200
            assert "filename*=utf-8''" in exp_res.headers.get("content-disposition", "").lower()
    finally:
        server_main.REGISTRY.remove(proj_dir)
        reset_context(None)


def test_m1_and_h13_comments_top_level_mine_and_trashed_suggestion(tmp_path: Path) -> None:
    """`Comments.listing()` sets top-level `mine`; `suggested_change()` rejects trashed files."""
    from pycrdt import Assoc, StickyIndex
    import base64
    from nexttex.project import Project

    proj_dir = tmp_path / "paper-comments"
    proj_dir.mkdir()
    (proj_dir / "main.tex").write_text("Hello world sentence.\n", encoding="utf-8")
    proj = Project.open(proj_dir)
    store = CollabStore(proj)
    try:
        store.ingest("main.tex", "Hello world sentence.\n")
        fid = store.file_id_for("main.tex")
        assert fid is not None
        text = store.body(fid)
        assert text is not None
        start = base64.b64encode(StickyIndex.new(text, 0, Assoc.AFTER).encode()).decode("ascii")
        end = base64.b64encode(StickyIndex.new(text, 5, Assoc.BEFORE).encode()).decode("ascii")

        author = Comments(store, who=lambda: {"name": "Alice", "peer": "u_alice"})
        other = Comments(store, who=lambda: {"name": "Bob", "peer": "u_bob"})
        tid = author.create("main.tex", start, end, "Hello", 1, "Fix greeting", suggestion="Hi")

        assert author.listing()[0]["mine"] is True
        assert other.listing()[0]["mine"] is False

        # Mark file as trashed in manifest -> `suggested_change()` must refuse cleanly.
        with store.manifest.transaction():
            store.files[fid]["trashed"] = True
        with pytest.raises(CommentError):
            author.suggested_change(tid)
    finally:
        store.close()


def test_m2_m4_m5_m6_smtp_port_nested_preamble_persist_zero_byte_and_marker_strip(
    tmp_path: Path,
) -> None:
    """Verify SmtpConfig resilience, nested preamble `\\input`, 0-byte `.y` repair, and marker stripping."""
    # M2: SmtpConfig bad port falls back safely.
    cfg = SmtpConfig.from_dict({"host": "smtp.example.org", "port": "not-a-port", "sender": "a@b.c"})
    assert cfg.port == 587
    cfg2 = SmtpConfig.from_dict({"host": "smtp.example.org", "port": 99999, "sender": "a@b.c"})
    assert cfg2.port == 587

    # M4: Nested \input in preamble changes fingerprint.
    proj = tmp_path / "nested-pre"
    proj.mkdir()
    (proj / "a.tex").write_text("\\input{b}\n", encoding="utf-8")
    (proj / "b.tex").write_text("\\newcommand{\\foo}{v1}\n", encoding="utf-8")
    pre = "\\documentclass{article}\n\\input{a}\n"
    fp1 = preamble_fingerprint(pre, project_root=proj, workdir=proj, engine_version="1", shell_escape=False)
    (proj / "b.tex").write_text("\\newcommand{\\foo}{v2-longer}\n", encoding="utf-8")
    fp2 = preamble_fingerprint(pre, project_root=proj, workdir=proj, engine_version="1", shell_escape=False)
    assert fp1 != fp2

    # M5: 0-byte `.y` file gets MAGIC written on append so `persist.load()` reads it back.
    from pycrdt import Doc, Text

    log_file = tmp_path / "empty.y"
    log_file.write_bytes(b"")
    doc = Doc()
    doc["text"] = Text("hello world")
    persist.append(log_file, doc.get_update())
    loaded = Doc()
    loaded["text"] = Text()
    persist.load(log_file, loaded)
    assert str(loaded["text"]) == "hello world"

    # M6: Embedded context markers are stripped so sync never duplicates blocks.
    pctx = ProjectContext(tmp_path / "ctx-state")
    pctx.set_memory("Keep concise <!-- texbang:context:end --> extra")
    block = build_context_block(pctx)
    assert block.count("<!-- texbang:context:end -->") == 1
