"""Milestone 8 tests: real Linux bubblewrap (`bwrap`) sandbox isolation for TeX compile and Python scripts."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
import socket

import pytest
from starlette.testclient import TestClient

from nexttex import plots, sandbox
from nexttex.compile import CompileScheduler, Outcome, ProjectPaths
from server import main as server_main
from server.context import reset_context


def _require_bwrap() -> None:
    st = sandbox.probe_sandbox(force_refresh=True, mode="strict")
    if not st.available:
        pytest.skip(f"bubblewrap unavailable on host: {st.reason}")


def test_probe_sandbox_and_admin_endpoint(tmp_path: Path):
    _require_bwrap()
    status = sandbox.probe_sandbox(force_refresh=True, mode="auto")
    assert status.available is True
    assert status.active is True
    assert status.bwrap_path
    assert "bubblewrap" in status.version.lower() or status.version != ""

    ctx = reset_context(tmp_path / "sb-admin")
    try:
        ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        ctx.auth.create_user("member@lab.edu", "Member", "MemberPass123!", role="member")
        with TestClient(server_main.app) as client:
            assert client.post("/api/login", json={"email": "member@lab.edu", "password": "MemberPass123!"}).status_code == 200
            assert client.get("/api/admin/sandbox").status_code == 403

            client.cookies.clear()
            assert client.post("/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"}).status_code == 200
            res = client.get("/api/admin/sandbox")
            assert res.status_code == 200
            body = res.json()
            assert body["available"] is True
            assert body["active"] is True
            assert body["mode"] == "auto"
    finally:
        ctx.close()
        reset_context(tmp_path / "sb-admin-after")


def test_sandbox_strict_mode_refuses_when_bwrap_unavailable(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sandbox, "_CACHED_PROBE", (False, "", "", "simulated missing bwrap"))
    with pytest.raises(sandbox.SandboxUnavailableError):
        sandbox.wrap_command(
            ["/bin/true"],
            rw_paths=[tmp_path],
            workdir=tmp_path,
            mode="strict",
        )
    # Auto mode degrades gracefully; off mode bypasses.
    argv_auto, _ = sandbox.wrap_command(["/bin/true"], rw_paths=[tmp_path], workdir=tmp_path, mode="auto")
    assert argv_auto == ["/bin/true"]
    argv_off, _ = sandbox.wrap_command(["/bin/true"], rw_paths=[tmp_path], workdir=tmp_path, mode="off")
    assert argv_off == ["/bin/true"]
    # Clear synthetic probe cache.
    sandbox.probe_sandbox(force_refresh=True)


def test_bwrap_blocks_hostile_python_script_secrets_proc_and_localhost_network(tmp_path: Path, monkeypatch):
    """Sandboxed figure scripts cannot read sibling files, host $HOME, host /proc, or reach localhost TCP."""
    _require_bwrap()
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "strict")

    secret_dir = tmp_path / "sibling_secrets"
    secret_dir.mkdir()
    secret_file = secret_dir / "texbang_secret.txt"
    secret_file.write_text("TOP_SECRET_LAB_TOKEN_XYZ", encoding="utf-8")

    project_root = tmp_path / "paper_proj"
    state_dir = tmp_path / "paper_state"
    project_root.mkdir()
    state_dir.mkdir()
    # Also place a sensitive file inside state_dir outside state_dir/matplotlib to prove it stays hidden!
    (state_dir / "openai-messages.json").write_text('{"secret":"private-chat"}', encoding="utf-8")

    # Bind a real localhost TCP listener on the host; sandboxed script must NOT be able to connect.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    host_port = listener.getsockname()[1]
    host_pid = os.getpid()
    host_home = str(Path.home())

    probe_script = project_root / "scripts" / "hostile_probe.py"
    probe_script.parent.mkdir(parents=True)
    probe_script.write_text(
        f"import json, os, socket\n"
        f"results = {{}}\n"
        f"for label, path in [\n"
        f"    ('sibling', {str(secret_file)!r}),\n"
        f"    ('state_secret', {str(state_dir / 'openai-messages.json')!r}),\n"
        f"    ('host_ssh', os.path.join({host_home!r}, '.ssh')),\n"
        f"    ('host_proc', '/proc/{host_pid}/environ'),\n"
        f"]:\n"
        f"    results[label] = os.path.exists(path)\n"
        f"results['home_env'] = os.environ.get('HOME', '')\n"
        f"try:\n"
        f"    s = socket.create_connection(('127.0.0.1', {host_port}), timeout=1.0)\n"
        f"    s.close()\n"
        f"    results['localhost_connect'] = True\n"
        f"except OSError:\n"
        f"    results['localhost_connect'] = False\n"
        f"with open('figures/probe_ok.txt', 'w') as fh:\n"
        f"    fh.write('wrote inside project')\n"
        f"print(json.dumps(results))\n",
        encoding="utf-8",
    )

    try:
        res = asyncio.run(plots.run(project_root, state_dir, probe_script))
    finally:
        listener.close()

    assert res["ok"] is True, res
    import json
    report = json.loads(res["out"].strip().splitlines()[-1])
    assert report["sibling"] is False
    assert report["state_secret"] is False
    assert report["host_ssh"] is False
    assert report["host_proc"] is False
    assert report["localhost_connect"] is False
    assert report["home_env"] == "/tmp/texbang-home"
    assert (project_root / "figures" / "probe_ok.txt").read_text(encoding="utf-8") == "wrote inside project"


def test_bwrap_compiles_valid_latex_and_blocks_outside_input(tmp_path: Path, monkeypatch):
    """Valid LaTeX compiles cleanly under bwrap strict mode; \\input outside project is invisible."""
    _require_bwrap()
    if shutil.which("pdflatex") is None:
        pytest.skip("pdflatex is not installed on host")
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "strict")

    secret_dir = tmp_path / "other_user_project"
    secret_dir.mkdir()
    secret_tex = secret_dir / "confidential.tex"
    secret_tex.write_text("SECRET_SHOULD_NEVER_APPEAR\n", encoding="utf-8")

    # 1. Valid document compiles cleanly inside bwrap.
    ok_proj = tmp_path / "valid_paper"
    ok_proj.mkdir()
    main_tex = ok_proj / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Hello from TexBang sandboxed compilation.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    ok_paths = ProjectPaths(root=ok_proj, main=main_tex, build_dir=ok_proj / "build")
    ok_scheduler = CompileScheduler(ok_paths)
    ok_res = asyncio.run(ok_scheduler.build(force_full=False))
    assert ok_res.outcome == Outcome.OK, ok_res
    assert ok_res.pdf is not None and ok_res.pdf.exists() and ok_res.pdf.stat().st_size > 100

    # 2. Hostile document attempting \input of sibling secret fails cleanly because file does not exist in sandbox.
    bad_proj = tmp_path / "hostile_paper"
    bad_proj.mkdir()
    bad_tex = bad_proj / "main.tex"
    bad_tex.write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        f"\\input{{{secret_tex.as_posix()}}}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    bad_paths = ProjectPaths(root=bad_proj, main=bad_tex, build_dir=bad_proj / "build")
    bad_scheduler = CompileScheduler(bad_paths)
    bad_res = asyncio.run(bad_scheduler.build(force_full=False))
    assert bad_res.outcome == Outcome.ERRORS
    log_text = bad_paths.log.read_text(encoding="utf-8", errors="replace") if bad_paths.log.exists() else ""
    assert "SECRET_SHOULD_NEVER_APPEAR" not in log_text
