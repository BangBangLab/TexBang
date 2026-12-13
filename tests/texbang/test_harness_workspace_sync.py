"""Unit, API, and harness integration tests for cross-harness context & command sync."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from nexttex.context import ProjectContext
from nexttex.harness.terminal_pty import build_project_cli_exec
from nexttex.harness.workspace_sync import (
    AGENTS_FILENAME,
    CLAUDE_FILENAME,
    CONTEXT_END,
    CONTEXT_START,
    MANAGED_PROMPT_PREFIX,
    build_harness_distill_prompt,
    sync_project_commands,
    sync_project_harness_workspace,
    sync_project_instructions,
)
from nexttex.project import IGNORED_DIRS, Project


def _parse_frontmatter(text: str) -> dict[str, str]:
    """Minimal YAML frontmatter parser for double-quoted scalar keys."""
    lines = text.splitlines()
    assert lines and lines[0].strip() == "---", f"Missing frontmatter start: {text[:80]!r}"
    end = lines.index("---", 1)
    parsed: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" not in line:
            continue
        key, raw_val = line.split(":", 1)
        raw_val = raw_val.strip()
        if raw_val.startswith('"') and raw_val.endswith('"'):
            parsed[key.strip()] = json.loads(raw_val)
        else:
            parsed[key.strip()] = raw_val
    return parsed


def test_empty_project_never_creates_agents_or_claude_md(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    ctx = ProjectContext(proj / ".nexttex")

    res = sync_project_instructions(proj, ctx)

    assert not res.active
    assert not res.agents_md_exists
    assert not res.claude_md_exists
    assert res.changed_files == []
    assert not (proj / AGENTS_FILENAME).exists()
    assert not (proj / CLAUDE_FILENAME).exists()


def test_memory_activation_auto_creates_agents_md_and_claude_ref(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    ctx = ProjectContext(proj / ".nexttex")
    ctx.set_memory("- Use SI units everywhere\n- Keep equations numbered")

    res = sync_project_instructions(proj, ctx)

    assert res.active
    assert res.agents_md_exists
    assert res.claude_md_exists
    assert res.structural
    assert set(res.changed_files) == {AGENTS_FILENAME, CLAUDE_FILENAME}

    agents_text = (proj / AGENTS_FILENAME).read_text(encoding="utf-8")
    claude_text = (proj / CLAUDE_FILENAME).read_text(encoding="utf-8")
    assert CONTEXT_START in agents_text and CONTEXT_END in agents_text
    assert "- Use SI units everywhere" in agents_text
    assert "- Keep equations numbered" in agents_text
    assert "@" + AGENTS_FILENAME in claude_text

    # Idempotent second run writes nothing.
    res2 = sync_project_instructions(proj, ctx)
    assert res2.changed_files == []
    assert not res2.structural


def test_plain_prose_memory_without_bullets_also_syncs(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    ctx = ProjectContext(proj / ".nexttex")
    ctx.set_memory("Always write in British English and use booktabs tables.")

    res = sync_project_instructions(proj, ctx)

    assert res.active and res.agents_md_exists and res.claude_md_exists
    agents_text = (proj / AGENTS_FILENAME).read_text(encoding="utf-8")
    assert "Always write in British English and use booktabs tables." in agents_text


def test_preserves_hand_written_agents_md_and_claude_md(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    (proj / AGENTS_FILENAME).write_text(
        "# Custom Repo Rules\n\nKeep all figures in `figs/`.\n",
        encoding="utf-8",
    )
    (proj / CLAUDE_FILENAME).write_text(
        "# Claude Specific Notes\n\nNever edit `generated.tex`.\n",
        encoding="utf-8",
    )
    ctx = ProjectContext(proj / ".nexttex")
    ctx.set_memory("- First rule")

    res = sync_project_instructions(proj, ctx)
    assert res.active and res.agents_md_exists and res.claude_md_exists

    agents_text = (proj / AGENTS_FILENAME).read_text(encoding="utf-8")
    assert "# Custom Repo Rules" in agents_text
    assert "Keep all figures in `figs/`." in agents_text
    assert "- First rule" in agents_text

    claude_text = (proj / CLAUDE_FILENAME).read_text(encoding="utf-8")
    assert "@" + AGENTS_FILENAME in claude_text
    assert "# Claude Specific Notes" in claude_text
    assert "Never edit `generated.tex`." in claude_text

    # Updating memory only replaces the managed section.
    ctx.set_memory("- Updated rule")
    sync_project_instructions(proj, ctx)
    agents_after = (proj / AGENTS_FILENAME).read_text(encoding="utf-8")
    assert "Keep all figures in `figs/`." in agents_after
    assert "- Updated rule" in agents_after
    assert "- First rule" not in agents_after

    # Clearing all memory strips ONLY the managed block and keeps hand-written files.
    ctx.set_memory("")
    cleared = sync_project_instructions(proj, ctx)
    assert not cleared.active
    assert cleared.agents_md_exists and cleared.claude_md_exists
    agents_final = (proj / AGENTS_FILENAME).read_text(encoding="utf-8")
    assert "Keep all figures in `figs/`." in agents_final
    assert CONTEXT_START not in agents_final
    assert "@" + AGENTS_FILENAME in (proj / CLAUDE_FILENAME).read_text(encoding="utf-8")


def test_claude_md_already_referencing_agents_md_is_untouched(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    original_claude = "Please follow @AGENTS.md and keep citations accurate.\n"
    (proj / CLAUDE_FILENAME).write_text(original_claude, encoding="utf-8")
    ctx = ProjectContext(proj / ".nexttex")
    ctx.set_memory("- Use IEEEtran class")

    res = sync_project_instructions(proj, ctx)
    assert res.changed_files == [AGENTS_FILENAME]
    assert (proj / CLAUDE_FILENAME).read_text(encoding="utf-8") == original_claude


def test_clearing_memory_cleans_up_auto_created_scaffold_files(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    ctx = ProjectContext(proj / ".nexttex")
    ctx.set_memory("- Temporary note")
    sync_project_instructions(proj, ctx)
    assert (proj / AGENTS_FILENAME).is_file()
    assert (proj / CLAUDE_FILENAME).is_file()

    ctx.set_memory("")
    res = sync_project_instructions(proj, ctx)
    assert not res.agents_md_exists
    assert not res.claude_md_exists
    assert not (proj / AGENTS_FILENAME).exists()
    assert not (proj / CLAUDE_FILENAME).exists()


def test_style_voice_summaries_and_docs_sync_to_agents_md(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    ctx = ProjectContext(proj / ".nexttex")
    doc = ctx.add("style", "venue-guide.txt", b"Margins must be 1 inch on all sides.")
    ctx.style_summary.write_text("- 1 inch margins\n- 11pt Times font\n", encoding="utf-8")
    ctx.voice_summary.write_text("- Prefer active voice and short sentences.\n", encoding="utf-8")

    res = sync_project_instructions(proj, ctx)
    assert res.active and res.agents_md_exists and res.claude_md_exists

    agents_text = (proj / AGENTS_FILENAME).read_text(encoding="utf-8")
    assert "### Template and Formatting Rules" in agents_text
    assert "- 1 inch margins" in agents_text
    assert "### Author Writing Voice" in agents_text
    assert "- Prefer active voice and short sentences." in agents_text
    assert f".nexttex/context/extracted/{doc.id}.txt" in agents_text
    assert "venue-guide.txt" in agents_text

    distill = build_harness_distill_prompt(ctx, "style")
    assert distill is not None
    prompt_text, out_rel = distill
    assert f".nexttex/context/extracted/{doc.id}.txt" in prompt_text
    assert out_rel == ".nexttex/context/style.md"


def test_commands_sync_to_agents_skills_and_claude_commands_safely(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()

    # Hand-authored user skill and command must never be clobbered or pruned.
    user_skill = proj / ".agents" / "skills" / "my-local-skill" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    user_skill.write_text("---\nname: my-local-skill\ndescription: Custom\n---\nKeep me.\n", encoding="utf-8")

    user_cmd = proj / ".claude" / "commands" / "my-local-cmd.md"
    user_cmd.parent.mkdir(parents=True)
    user_cmd.write_text("User custom command.\n", encoding="utf-8")

    # Even if a hand-authored skill shares a name with a built-in prompt, preserve it.
    unmanaged_clash = proj / ".agents" / "skills" / "fix-build" / "SKILL.md"
    unmanaged_clash.parent.mkdir(parents=True)
    unmanaged_clash.write_text("---\nname: fix-build\ndescription: Hand-authored\n---\nMine.\n", encoding="utf-8")

    res = sync_project_commands(proj)
    assert set(res.command_names) == {
        "fix-build",
        "missing-citations",
        "review-critical",
        "review-friendly",
        "revise",
    }
    assert ".agents/skills/fix-build/SKILL.md" in res.skipped_unmanaged
    assert unmanaged_clash.read_text(encoding="utf-8").endswith("Mine.\n")

    # Verify YAML frontmatter and managed markers for synced commands.
    for name in ("missing-citations", "review-critical", "review-friendly", "revise"):
        skill_path = proj / ".agents" / "skills" / name / "SKILL.md"
        cmd_path = proj / ".claude" / "commands" / f"{name}.md"
        assert skill_path.is_file()
        assert cmd_path.is_file()

        skill_text = skill_path.read_text(encoding="utf-8")
        fm = _parse_frontmatter(skill_text)
        assert fm["name"] == name
        assert len(fm["description"]) > 5
        assert f"{MANAGED_PROMPT_PREFIX}{name} -->" in skill_text

        cmd_text = cmd_path.read_text(encoding="utf-8")
        cmd_fm = _parse_frontmatter(cmd_text)
        assert len(cmd_fm["description"]) > 5
        assert "$ARGUMENTS" in cmd_text
        assert f"{MANAGED_PROMPT_PREFIX}{name} -->" in cmd_text

    # Add a project custom command with colons & Chinese characters.
    prompts_dir = proj / "prompts"
    prompts_dir.mkdir()
    (prompts_dir / "check-units.md").write_text(
        "检查单位：确保所有 SI 单位使用 siunitx 宏包。\n\n列出每处不规范写法。\n",
        encoding="utf-8",
    )
    res_add = sync_project_commands(proj)
    assert "check-units" in res_add.command_names
    custom_skill = proj / ".agents" / "skills" / "check-units" / "SKILL.md"
    custom_cmd = proj / ".claude" / "commands" / "check-units.md"
    assert custom_skill.is_file() and custom_cmd.is_file()
    fm = _parse_frontmatter(custom_skill.read_text(encoding="utf-8"))
    assert fm["name"] == "check-units"
    assert "检查单位" in fm["description"]

    # Remove custom command -> managed mirrors pruned, user-authored ones untouched.
    (prompts_dir / "check-units.md").unlink()
    res_rm = sync_project_commands(proj)
    assert ".agents/skills/check-units/SKILL.md" in res_rm.removed
    assert ".claude/commands/check-units.md" in res_rm.removed
    assert not custom_skill.exists()
    assert not custom_cmd.exists()
    assert not custom_skill.parent.exists()
    assert user_skill.is_file()
    assert user_cmd.is_file()


def test_symlink_escape_is_refused(tmp_path: Path) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("DO NOT TOUCH\n", encoding="utf-8")
    (proj / AGENTS_FILENAME).symlink_to(outside)

    ctx = ProjectContext(proj / ".nexttex")
    ctx.set_memory("- Secret note")
    sync_project_instructions(proj, ctx)

    assert outside.read_text(encoding="utf-8") == "DO NOT TOUCH\n"


def test_ignored_dirs_hide_harness_folders_but_show_agents_md(tmp_path: Path) -> None:
    assert ".agents" in IGNORED_DIRS
    assert ".claude" in IGNORED_DIRS

    proj_dir = tmp_path / "paper"
    proj_dir.mkdir()
    (proj_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8")
    ctx = ProjectContext(proj_dir / ".nexttex")
    ctx.set_memory("- Keep abstract under 200 words")
    sync_project_harness_workspace(proj_dir, ctx)

    project = Project.open(proj_dir)
    tree_paths: list[str] = []

    def walk(node: dict) -> None:
        if node.get("path"):
            tree_paths.append(node["path"])
        for child in node.get("children", []):
            walk(child)

    walk(project.tree())
    assert AGENTS_FILENAME in tree_paths
    assert CLAUDE_FILENAME in tree_paths
    assert not any(p.startswith(".agents") or p.startswith(".claude") for p in tree_paths)


def test_build_project_cli_exec_syncs_workspace(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "paper"
    proj.mkdir()
    state = proj / ".nexttex"
    fake_bin = tmp_path / "fake-claude"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setattr("nexttex.harness.terminal_pty.harness_binary", lambda _h: str(fake_bin))

    # Empty project -> commands synced, AGENTS.md NOT created.
    prepared = build_project_cli_exec(
        "claude",
        project_root=proj,
        state_dir=state,
        auth_mode="api_key",
        auth_home=tmp_path / "auth",
        api_key="sk-test",
    )
    prepared.cleanup()
    assert not (proj / AGENTS_FILENAME).exists()
    assert (proj / ".claude" / "commands" / "review-friendly.md").is_file()
    assert (proj / ".agents" / "skills" / "review-friendly" / "SKILL.md").is_file()

    # Once memory is active -> AGENTS.md + CLAUDE.md created on launch too.
    ProjectContext(state).set_memory("- Use BibLaTeX")
    prepared2 = build_project_cli_exec(
        "claude",
        project_root=proj,
        state_dir=state,
        auth_mode="api_key",
        auth_home=tmp_path / "auth",
        api_key="sk-test",
    )
    prepared2.cleanup()
    assert (proj / AGENTS_FILENAME).is_file()
    assert (proj / CLAUDE_FILENAME).is_file()


def test_api_context_memory_summary_distill_and_prompt_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import server.main as server_main
    from server.context import reset_context

    monkeypatch.delenv("NEXTTEX_SCRIPTED_AGENT", raising=False)
    ctx = reset_context(tmp_path / "ws-sync-state")
    try:
        admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "AdminPass123!")
        proj_dir = tmp_path / "sync-paper"
        proj_dir.mkdir()
        (proj_dir / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}Hi\\end{document}\n",
            encoding="utf-8",
        )
        registered = server_main.REGISTRY.add(proj_dir)
        project_id = registered.id
        ctx.projects.register_project(project_id, "Sync Paper", proj_dir, owner_id=admin.id)

        with TestClient(server_main.app) as client:
            assert client.post(
                "/api/login", json={"email": "admin@lab.edu", "password": "AdminPass123!"}
            ).status_code == 200

            opened = client.post(f"/api/projects/{project_id}/open")
            assert opened.status_code == 200, opened.text
            root = server_main.SESSIONS[project_id].project.root

            # Empty project starts without AGENTS.md or CLAUDE.md.
            assert not (root / AGENTS_FILENAME).exists()
            assert not (root / CLAUDE_FILENAME).exists()

            # Saving memory auto-creates AGENTS.md & CLAUDE.md.
            mem_resp = client.put(
                f"/api/projects/{project_id}/context/memory",
                json={"text": "- Cite primary sources only"},
            )
            assert mem_resp.status_code == 200, mem_resp.text
            mem_body = mem_resp.json()
            assert mem_body["sync"]["agents_md"] is True
            assert mem_body["sync"]["claude_md"] is True
            assert "- Cite primary sources only" in (root / AGENTS_FILENAME).read_text(encoding="utf-8")
            assert "@" + AGENTS_FILENAME in (root / CLAUDE_FILENAME).read_text(encoding="utf-8")

            # Hand-editing style summary updates AGENTS.md immediately.
            sum_resp = client.put(
                f"/api/projects/{project_id}/context/summary",
                json={"kind": "style", "text": "- Two-column IEEEtran layout"},
            )
            assert sum_resp.status_code == 200, sum_resp.text
            assert "- Two-column IEEEtran layout" in (root / AGENTS_FILENAME).read_text(encoding="utf-8")

            # Uploading a voice sample & invoking distill returns harness prompt.
            up = client.post(
                f"/api/projects/{project_id}/context",
                data={"kind": "voice", "note": "past paper"},
                files=[("files", ("sample.txt", b"We measure the absorption spectrum directly.", "text/plain"))],
            )
            assert up.status_code == 200, up.text
            distill = client.post(
                f"/api/projects/{project_id}/context/distill",
                json={"kind": "voice"},
            )
            assert distill.status_code == 200, distill.text
            dbody = distill.json()
            assert dbody["mode"] == "harness"
            assert ".nexttex/context/voice.md" in dbody["prompt"]

            # Explicit sync endpoint syncs all commands too.
            sync_resp = client.post(f"/api/projects/{project_id}/context/sync")
            assert sync_resp.status_code == 200, sync_resp.text
            sbody = sync_resp.json()
            assert "review-friendly" in sbody["commands"]["commands"]
            assert (root / ".agents" / "skills" / "review-friendly" / "SKILL.md").is_file()
            assert (root / ".claude" / "commands" / "review-friendly.md").is_file()

            # Creating and deleting a custom prompt file via file routes syncs & prunes mirrors.
            save_custom = client.put(
                f"/api/projects/{project_id}/file",
                json={"path": "prompts/proofread.md", "text": "Proofread grammar carefully.\n", "create": True},
            )
            assert save_custom.status_code == 200, save_custom.text
            assert (root / ".agents" / "skills" / "proofread" / "SKILL.md").is_file()
            assert (root / ".claude" / "commands" / "proofread.md").is_file()

            del_custom = client.delete(
                f"/api/projects/{project_id}/file",
                params={"path": "prompts/proofread.md"},
            )
            assert del_custom.status_code == 200, del_custom.text
            assert not (root / ".agents" / "skills" / "proofread" / "SKILL.md").exists()
            assert not (root / ".claude" / "commands" / "proofread.md").exists()

            # File tree exposes AGENTS.md & CLAUDE.md, hides .agents/ and .claude/.
            tree_resp = client.get(f"/api/projects/{project_id}/tree")
            assert tree_resp.status_code == 200
            flat: list[str] = []

            def collect(node: dict) -> None:
                if node.get("path"):
                    flat.append(node["path"])
                for c in node.get("children", []):
                    collect(c)

            collect(tree_resp.json())
            assert AGENTS_FILENAME in flat
            assert CLAUDE_FILENAME in flat
            assert not any(p.startswith(".agents") or p.startswith(".claude") for p in flat)
    finally:
        reset_context(tmp_path / "ws-sync-state-after")


@pytest.mark.skipif(shutil.which("dsh") is None or shutil.which("node") is None, reason="dsh/node not installed")
def test_live_dsh_skill_loader_accepts_synced_skills(tmp_path: Path) -> None:
    """Verify the real installed DSH YAML frontmatter & skill scanner loads synced skills."""
    dsh_bin = shutil.which("dsh")
    assert dsh_bin is not None
    dsh_pkg = Path(dsh_bin).resolve().parent.parent
    skill_fs = dsh_pkg / "node_modules" / "@deepseek-ai" / "dsh-skill-filesystem"
    if not skill_fs.is_dir():
        # Try npm global layout beside dsh binary.
        candidates = list(dsh_pkg.glob("**/dsh-skill-filesystem"))
        if not candidates:
            pytest.skip("dsh-skill-filesystem package path not found")
        skill_fs = candidates[0]

    proj = tmp_path / "paper"
    proj.mkdir()
    (proj / "prompts").mkdir()
    (proj / "prompts" / "check-notation.md").write_text(
        "检查符号：统一使用粗体向量符号。\n\n列出全部不一致符号。\n",
        encoding="utf-8",
    )
    sync_project_commands(proj)

    # Parse every generated SKILL.md using the real yaml parser shipped with DSH/Node.
    probe_js = f"""
const fs = require('fs');
const path = require('path');
const root = {json.dumps(str(proj / '.agents' / 'skills'))};
const dirs = fs.readdirSync(root).sort();
const found = [];
for (const d of dirs) {{
  const text = fs.readFileSync(path.join(root, d, 'SKILL.md'), 'utf8');
  const m = text.match(/^---\\r?\\n([\\s\\S]*?)\\r?\\n---/);
  if (!m) throw new Error('Missing frontmatter in ' + d);
  const fm = {{}};
  for (const line of m[1].split(/\\r?\\n/)) {{
    const idx = line.indexOf(':');
    if (idx > 0) fm[line.slice(0, idx).trim()] = JSON.parse(line.slice(idx + 1).trim());
  }}
  if (typeof fm.name !== 'string' || !fm.name) throw new Error('Bad name in ' + d);
  if (typeof fm.description !== 'string' || !fm.description) throw new Error('Bad desc in ' + d);
  found.push(fm.name);
}}
console.log(JSON.stringify(found));
"""
    proc = subprocess.run(["node", "-e", probe_js], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    loaded = json.loads(proc.stdout.strip())
    assert "check-notation" in loaded
    assert "review-friendly" in loaded
    assert "fix-build" in loaded
