"""Regression tests for control-path fencing, ACL parity, and harness credential sanitization."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import pytest

from nexttex import sandbox
from nexttex.harness import cli_exec, config_store, sandbox_exec, workspace_sync
from nexttex.project import CONTROL_DIRS, Project, PathRefused, is_control_dir_path, is_control_path
from nexttex.safepath import safe_archive_relpath, safe_subpath
from server import agent_tools, deps as server_deps, main as server_main
from server.acl import evaluate_access, match_ws_rule
from texbang.agent_gateway import AgentGatewayError
from texbang.models import Principal


def test_control_dir_and_archive_path_fencing(tmp_path: Path):
    assert ".agents" in CONTROL_DIRS
    for path in (
        ".git/config",
        ".GIT/config",
        "sub/.git/config",
        ".nexttex/context/memory.md",
        ".claude/settings.json",
        "nested/.claude/commands/x.md",
        ".agents/skills/a/SKILL.md",
        "nested/.agents/skills/a/SKILL.md",
    ):
        assert is_control_dir_path(path), path
        assert is_control_path(path), path

    assert not is_control_dir_path("Makefile")
    assert is_control_path("Makefile")
    assert is_control_path("MAKEFILE")

    proj = Project.open(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (tmp_path / "sub" / ".agents").mkdir(parents=True)
    (tmp_path / "sub" / ".agents" / "secret.md").write_text("x", encoding="utf-8")
    (tmp_path / "Makefile").write_text("all:\n", encoding="utf-8")

    # resolve_for_read blocks control dirs anywhere, allows ordinary project files (including Makefile).
    with pytest.raises(PathRefused):
        proj.resolve_for_read(".git/config")
    with pytest.raises(PathRefused):
        proj.resolve_for_read("sub/.agents/secret.md")
    assert proj.resolve_for_read("Makefile") == (tmp_path / "Makefile").resolve()

    # resolve_for_write blocks both control dirs and control files.
    with pytest.raises(PathRefused):
        proj.resolve_for_write("Makefile")
    with pytest.raises(PathRefused):
        proj.resolve_for_write("sub/.agents/secret.md")

    # Archive path validator rejects traversal, absolute, NUL, and Windows drive-letter paths.
    for bad in ("", ".", "..", "../etc/passwd", "a/../../b", "/etc/passwd", "\\windows\\sys", "C:\\foo", "C:foo", "a\x00b"):
        assert safe_archive_relpath(bad) is None, bad
    assert safe_archive_relpath("chapters\\intro.tex").as_posix() == "chapters/intro.tex"
    assert safe_subpath(tmp_path, "..") is None
    assert safe_subpath(tmp_path, "sub", "..", "..") is None


def test_download_blocks_control_dirs_and_excludes_them_from_zip(client, opened, project_dir):
    pid = opened["id"]
    (project_dir / ".git").mkdir(exist_ok=True)
    (project_dir / ".git" / "config").write_text("[remote]\nurl = secret\n", encoding="utf-8")
    (project_dir / ".nexttex").mkdir(exist_ok=True)
    (project_dir / ".nexttex" / "private.txt").write_text("private", encoding="utf-8")
    (project_dir / ".claude").mkdir(exist_ok=True)
    (project_dir / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    (project_dir / ".agents" / "skills" / "s").mkdir(parents=True, exist_ok=True)
    (project_dir / ".agents" / "skills" / "s" / "SKILL.md").write_text("skill", encoding="utf-8")
    (project_dir / "nested" / ".git").mkdir(parents=True, exist_ok=True)
    (project_dir / "nested" / ".git" / "config").write_text("nested-secret", encoding="utf-8")

    # Single-file download refuses all control directories (even nested ones).
    for forbidden in (
        ".git/config",
        ".nexttex/private.txt",
        ".claude/settings.json",
        ".agents/skills/s/SKILL.md",
        "nested/.git/config",
    ):
        res = client.get(f"/api/projects/{pid}/download", params={"path": forbidden})
        assert res.status_code == 403, (forbidden, res.status_code, res.text)

    # Whole-project ZIP excludes .git, .nexttex, .claude, and .agents.
    zres = client.get(f"/api/projects/{pid}/download", params={"format": "zip"})
    assert zres.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zres.content)) as zf:
        names = set(zf.namelist())
    assert "main.tex" in names
    assert not any(
        part.lower() in CONTROL_DIRS
        for name in names
        for part in Path(name).parts
    ), names


def test_history_routes_enforce_control_path_fences(client, opened, project_dir):
    pid = opened["id"]
    (project_dir / ".git").mkdir(exist_ok=True)
    (project_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (project_dir / "Makefile").write_text("all:\n", encoding="utf-8")

    assert client.get(f"/api/projects/{pid}/history", params={"path": ".git/config"}).status_code == 403
    assert client.get(f"/api/projects/{pid}/history/blob", params={"path": ".git/config", "sha": "0" * 64}).status_code == 403
    assert client.post(
        f"/api/projects/{pid}/history/restore",
        json={"path": "Makefile", "sha": "0" * 64},
    ).status_code == 403
    assert client.post(
        f"/api/projects/{pid}/history/restore",
        json={"path": ".agents/skills/a/SKILL.md", "sha": "0" * 64},
    ).status_code == 403


def test_can_compile_project_enforces_agent_project_scope(client, opened):
    pid = opened["id"]
    agent_same = Principal(
        kind="agent",
        id="agt_1",
        email="",
        display_name="Agent A",
        role="member",
        scoped_project_id=pid,
        scopes=frozenset({"read", "compile"}),
    )
    agent_other = Principal(
        kind="agent",
        id="agt_2",
        email="",
        display_name="Agent B",
        role="member",
        scoped_project_id="other-project",
        scopes=frozenset({"read", "compile"}),
    )
    agent_read_only = Principal(
        kind="agent",
        id="agt_3",
        email="",
        display_name="Agent C",
        role="member",
        scoped_project_id=pid,
        scopes=frozenset({"read"}),
    )

    assert server_deps.can_compile_project(agent_same, pid) is True
    assert server_deps.can_compile_project(agent_other, pid) is False
    assert server_deps.can_compile_project(agent_read_only, pid) is False

    # WS_RULES parity for CRDT sync WebSocket with scoped agent tokens.
    rule, _ = match_ws_rule(f"/api/projects/{pid}/sync/text/doc1")
    assert rule is not None
    assert evaluate_access(agent_same, rule, project_id=pid)[0] is True
    assert evaluate_access(agent_other, rule, project_id=pid)[0] is False


def test_agent_tools_read_control_dir_raises_gateway_error_not_http_exception(client, opened, project_dir):
    import asyncio

    pid = opened["id"]
    (project_dir / ".git").mkdir(exist_ok=True)
    (project_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (project_dir / "nested" / ".agents").mkdir(parents=True, exist_ok=True)
    (project_dir / "nested" / ".agents" / "skill.md").write_text("x", encoding="utf-8")

    principal = Principal(
        kind="agent",
        id="agt_read",
        email="",
        display_name="Reader",
        role="member",
        scoped_project_id=pid,
        scopes=frozenset({"read"}),
    )
    _broadcast, execute = agent_tools.tools_for(
        session_for=server_main.session_for,
        safe_resolve=server_main._safe,
        save_text=server_main._save_text,
        comments_for=server_main._comments,
        wake_ssh_sync=server_main.SSH_PROJECTS.wake,
    )
    for bad_path in (".git/config", "nested/.agents/skill.md", "../outside.tex"):
        with pytest.raises(AgentGatewayError) as exc_info:
            asyncio.run(execute(pid, principal, "texbang_read_file", {"path": bad_path}))
        assert exc_info.value.status == 403


def test_standalone_harness_staging_sanitizes_and_never_clobbers_host_config(tmp_path: Path, monkeypatch):
    host_home = tmp_path / "host_home"
    codex_dir = host_home / ".codex"
    agy_dir = host_home / ".gemini" / "antigravity-cli"
    claude_dir = host_home / ".claude"
    codex_dir.mkdir(parents=True)
    agy_dir.mkdir(parents=True)
    claude_dir.mkdir(parents=True)

    original_codex_toml = (
        'model = "o4-mini"\n'
        'check_for_update_on_startup = true\n\n'
        '[projects."/host/secret-repo"]\n'
        'trust_level = "trusted"\n'
    )
    (codex_dir / "config.toml").write_text(original_codex_toml, encoding="utf-8")
    (codex_dir / "auth.json").write_text('{"tokens":{"access_token":"old"}}', encoding="utf-8")

    original_agy_settings = json.dumps(
        {"model": "pro", "trustedWorkspaces": ["/host/secret-repo"]}, indent=2
    )
    (agy_dir / "settings.json").write_text(original_agy_settings, encoding="utf-8")
    (agy_dir / "antigravity-oauth-token").write_text("tok-agy", encoding="utf-8")

    original_claude_json = json.dumps(
        {
            "oauthAccount": {"emailAddress": "dev@example.com"},
            "projects": {"/host/secret-repo": {"hasTrustDialogAccepted": True}},
            "secretExtraField": "must-not-leak",
        },
        indent=2,
    )
    (claude_dir / ".claude.json").write_text(original_claude_json, encoding="utf-8")
    (claude_dir / "settings.json").write_text('{"theme":"dark"}\n', encoding="utf-8")
    (claude_dir / ".credentials.json").write_text('{"token":"c1"}', encoding="utf-8")

    monkeypatch.setenv("HOME", str(host_home))
    monkeypatch.setenv("CODEX_HOME", str(codex_dir))
    monkeypatch.setenv("AGY_GEMINI_DIR", str(host_home / ".gemini"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_dir))
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")
    monkeypatch.setattr(sandbox_exec, "is_running_as_root", lambda: False)

    project = tmp_path / "active_paper"
    state = tmp_path / "active_state"
    project.mkdir()
    state.mkdir()

    # 1. Codex standalone seed strips foreign host projects and does not overwrite host config.toml on cleanup.
    prep_codex = cli_exec.build_project_cli_exec(
        "codex",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=None,
        binary_resolver=lambda _h: "/bin/true",
    )
    try:
        assert prep_codex.staging_home is not None
        staged_codex = (prep_codex.staging_home / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert "/host/secret-repo" not in staged_codex
        assert str(project.resolve()) in staged_codex
        assert "check_for_update_on_startup = false" in staged_codex
        # Simulate OAuth token refresh inside sandbox.
        (prep_codex.staging_home / ".codex" / "auth.json").write_text('{"tokens":{"access_token":"refreshed"}}', encoding="utf-8")
    finally:
        prep_codex.cleanup()

    assert (codex_dir / "config.toml").read_text(encoding="utf-8") == original_codex_toml
    assert "refreshed" in (codex_dir / "auth.json").read_text(encoding="utf-8")

    # 2. Agy standalone seed strips foreign trustedWorkspaces and preserves host settings.json.
    prep_agy = cli_exec.build_project_cli_exec(
        "agy",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=None,
        binary_resolver=lambda _h: "/bin/true",
    )
    try:
        assert prep_agy.staging_home is not None
        staged_agy = json.loads(
            (prep_agy.staging_home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8")
        )
        assert staged_agy["trustedWorkspaces"] == [str(project.resolve())]
    finally:
        prep_agy.cleanup()
    assert (agy_dir / "settings.json").read_text(encoding="utf-8") == original_agy_settings

    # 3. Claude standalone seed strips foreign projects and secret extra fields, preserving host files.
    prep_claude = cli_exec.build_project_cli_exec(
        "claude",
        project_root=project,
        state_dir=state,
        auth_mode="account",
        auth_home=None,
        binary_resolver=lambda _h: "/bin/true",
    )
    try:
        assert prep_claude.staging_home is not None
        staged_claude = json.loads(
            (prep_claude.staging_home / ".claude" / ".claude.json").read_text(encoding="utf-8")
        )
        assert "/host/secret-repo" not in staged_claude["projects"]
        assert "secretExtraField" not in staged_claude
        assert staged_claude["oauthAccount"] == {"emailAddress": "dev@example.com"}
        assert staged_claude["projects"] == {str(project.resolve()): {"hasTrustDialogAccepted": True}}
    finally:
        prep_claude.cleanup()
    assert (claude_dir / ".claude.json").read_text(encoding="utf-8") == original_claude_json
    assert (claude_dir / "settings.json").read_text(encoding="utf-8") == '{"theme":"dark"}\n'
