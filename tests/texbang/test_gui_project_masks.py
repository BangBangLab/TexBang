"""GUI-only project overlays and refresh behavior for concurrent windows."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from nexttex import sandbox
from nexttex.harness import sandbox_exec


CONFIG_DIRS = (".codex", ".agents", ".agent", "_agents", "_agent", ".claude")
MIRRORS = (".agents/skills", ".claude/commands")


@pytest.fixture
def paper(tmp_path: Path) -> Path:
    root = tmp_path / "paper"
    root.mkdir()
    for name in CONFIG_DIRS:
        directory = root / name
        directory.mkdir()
        (directory / "hooks.json").write_text("{}")
    for name in MIRRORS:
        directory = root / name
        directory.mkdir()
        (directory / "prompt.md").write_text("Review the paper.")
    (root / "AGENTS.md").write_text("Preserve citations.")
    return root


@pytest.fixture
def fake_bwrap(monkeypatch: pytest.MonkeyPatch) -> None:
    status = sandbox.SandboxStatus(True, "strict", True, "/usr/bin/bwrap", "", "")
    monkeypatch.setattr(sandbox_exec, "_resolve_sandbox_policy", lambda *a, **kw: (True, status))
    monkeypatch.setattr(sandbox_exec, "_probe_userns_support", lambda _: True)


@pytest.mark.parametrize("isolate", [False, True])
def test_project_masks_are_opt_in_and_follow_the_project_mount(paper, fake_bwrap, isolate):
    prepared = sandbox_exec.prepare_harness_exec(
        "codex", ["/bin/true"], project_root=paper, auth_mode="api_key",
        isolate_project_config=isolate,
    )
    try:
        args = prepared.argv
        mount = args.index(str(paper))
        for name in CONFIG_DIRS:
            path = str(paper / name)
            if isolate:
                index = args.index(path)
                assert index > mount and args[index - 1] == "--tmpfs"
                assert args[args.index(path, index + 1) - 1] == "--remount-ro"
            else:
                assert path not in args
        for name in MIRRORS:
            path = str(paper / name)
            if isolate:
                index = args.index(path)
                assert args[index - 1:index + 2] == ["--ro-bind", path, path]
            else:
                assert path not in args
    finally:
        prepared.cleanup()


@pytest.mark.parametrize("name", CONFIG_DIRS)
def test_symlinked_config_root_is_rejected_before_staging(tmp_path, fake_bwrap, monkeypatch, name):
    project = tmp_path / "project"
    project.mkdir()
    (project / name).symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(sandbox_exec.tempfile, "mkdtemp", lambda **kw: pytest.fail("staged credentials"))
    with pytest.raises(PermissionError, match="project configuration"):
        sandbox_exec.prepare_harness_exec(
            "agy", ["/bin/true"], project_root=project, auth_home=tmp_path / "account",
            isolate_project_config=True,
        )


@pytest.mark.parametrize("name", MIRRORS)
def test_symlinked_mirror_is_never_mounted(tmp_path, name):
    root = tmp_path / "project"
    mirror = root / name
    mirror.parent.mkdir(parents=True)
    mirror.symlink_to(tmp_path, target_is_directory=True)
    assert sandbox_exec._project_config_masks(root) == [
        "--tmpfs", str(mirror.parent), "--remount-ro", str(mirror.parent),
    ]


def test_bwrap_keeps_prompts_read_only_and_the_manuscript_writable(paper):
    status = sandbox.probe_sandbox(force_refresh=True, mode="strict")
    if not status.available:
        pytest.skip(status.reason)
    probe = """
import json, os
from pathlib import Path
config_dirs, mirrors = json.loads(os.environ['PROBE_PATHS'])
assert all(not (Path(name) / 'hooks.json').exists() for name in config_dirs)
assert Path('AGENTS.md').read_text() == 'Preserve citations.'
for name in mirrors:
    prompt = Path(name) / 'prompt.md'
    assert prompt.read_text() == 'Review the paper.'
    try:
        prompt.write_text('changed')
    except OSError:
        pass
    else:
        raise AssertionError('prompt mirror writable')
Path('main.tex').write_text('updated')
"""
    prepared = sandbox_exec.prepare_harness_exec(
        "codex", ["/usr/bin/python3", "-c", probe], project_root=paper,
        auth_mode="api_key", isolate_project_config=True, mode="strict",
        env_overrides={"PROBE_PATHS": json.dumps([CONFIG_DIRS, MIRRORS])},
    )
    try:
        subprocess.run(prepared.argv, cwd=prepared.cwd, env=prepared.env, timeout=15, check=True)
    finally:
        prepared.cleanup()
    assert (paper / "main.tex").read_text() == "updated"
    assert all((paper / name / "hooks.json").exists() for name in CONFIG_DIRS)


@pytest.mark.parametrize(("provider", "relative"), [
    ("codex", ".codex/auth.json"),
    ("claude", ".claude/.credentials.json"),
    ("agy", ".gemini/antigravity-cli/antigravity-oauth-token"),
])
@pytest.mark.parametrize("change", ["logout", "refresh", "redirect"])
def test_old_window_cannot_restore_or_overwrite_account_tokens(tmp_path, fake_bwrap, provider, relative, change):
    member = tmp_path / "member"
    token = member / relative
    token.parent.mkdir(parents=True)
    token.write_bytes(b"initial")
    project = tmp_path / "project"
    project.mkdir()

    def open_window():
        prepared = sandbox_exec.prepare_harness_exec(
            provider, ["/bin/true"], project_root=project, auth_mode="account", auth_home=member,
            isolate_project_config=True,
        )
        assert prepared.staging_home
        return prepared

    old = open_window()
    try:
        (old.staging_home / relative).write_bytes(b"stale")
        if change == "logout":
            token.unlink()
        elif change == "redirect":
            other = tmp_path / "other"
            token.parent.rename(other)
            token.parent.symlink_to(other, target_is_directory=True)
        else:
            new = open_window()
            (new.staging_home / relative).write_bytes(b"fresh")
            new.cleanup()
    finally:
        old.cleanup()
    if change == "logout":
        assert not token.exists()
    else:
        assert token.read_bytes() == (b"fresh" if change == "refresh" else b"initial")
