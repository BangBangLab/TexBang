"""Cross-harness project instructions and command sync.

Bridges TexBang's project context (memory, formatting guide, writing voice,
and uploaded background reading) and reusable commands (`prompts/*.md` plus
built-in prompts) into the native conventions read by all four external coding
harnesses:

- Instructions:
  - `AGENTS.md` at the project root carries a non-destructive managed section
    (`<!-- texbang:context:start --> ... <!-- texbang:context:end -->`).
    Natively loaded by CodeX, Agy, and DSH.
  - `CLAUDE.md` at the project root carries a managed `@AGENTS.md` import
    (`<!-- texbang:agents-ref:start --> ... <!-- texbang:agents-ref:end -->`),
    referencing `AGENTS.md` via Claude Code's `@` file-import syntax, unless
    `CLAUDE.md` already references `AGENTS.md`. Natively expanded by Claude
    Code, while remaining a 1-line pointer for harnesses that read both files.
  - Auto-creation rule: untouched projects with no memory, distilled rules, or
    uploaded context documents do NOT get `AGENTS.md` or `CLAUDE.md`. Both are
    created automatically as soon as memory or project context becomes active,
    preserving any hand-written user content outside the managed markers.

- Commands / skills:
  - `.agents/skills/<name>/SKILL.md` with strict YAML frontmatter (`name` and
    `description`), natively discovered by CodeX, Agy, and DSH.
  - `.claude/commands/<name>.md` with YAML frontmatter (`description`),
    natively discovered as `/<name>` slash commands by Claude Code.
  - Every synced file carries `<!-- texbang:managed-prompt:<name> -->` so
    updates and pruning only touch TexBang-managed files and never overwrite
    hand-authored user skills or commands.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from nexttex import prompts as prompt_lib
from nexttex.atomic import NotAFile, write_atomically
from nexttex.context import KIND_LABEL, MEMORY_HEADING, ProjectContext

AGENTS_FILENAME = "AGENTS.md"
CLAUDE_FILENAME = "CLAUDE.md"

CONTEXT_START = "<!-- texbang:context:start -->"
CONTEXT_END = "<!-- texbang:context:end -->"
AGENTS_DEFAULT_HEADER = "# Project Instructions"

CLAUDE_REF_START = "<!-- texbang:agents-ref:start -->"
CLAUDE_REF_END = "<!-- texbang:agents-ref:end -->"
CLAUDE_REF_LINE = "@" + AGENTS_FILENAME
CLAUDE_REF_BLOCK = "\n".join((CLAUDE_REF_START, CLAUDE_REF_LINE, CLAUDE_REF_END))

MANAGED_PROMPT_PREFIX = "<!-- texbang:managed-prompt:"
MANAGED_PROMPT_RE = re.compile(r"<!--\s*texbang:managed-prompt:([a-z0-9-]+)\s*-->")

_CONTEXT_BLOCK_RE = re.compile(
    re.escape(CONTEXT_START) + r".*?" + re.escape(CONTEXT_END),
    re.DOTALL,
)
_CLAUDE_REF_BLOCK_RE = re.compile(
    re.escape(CLAUDE_REF_START) + r".*?" + re.escape(CLAUDE_REF_END),
    re.DOTALL,
)
_MENTIONS_AGENTS_RE = re.compile(r"(?:^|[\s@`(/\"'])AGENTS\.md\b", re.IGNORECASE | re.MULTILINE)


@dataclass
class InstructionSyncResult:
    """Outcome of syncing `AGENTS.md` and `CLAUDE.md` for one project."""

    active: bool = False
    agents_md_exists: bool = False
    claude_md_exists: bool = False
    changed_files: list[str] = field(default_factory=list)
    structural: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "active": self.active,
            "agents_md": self.agents_md_exists,
            "claude_md": self.claude_md_exists,
            "changed_files": list(self.changed_files),
            "structural": self.structural,
        }


@dataclass
class CommandSyncResult:
    """Outcome of syncing reusable prompts into harness skill/command folders."""

    command_names: list[str] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    skipped_unmanaged: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "commands": list(self.command_names),
            "written": list(self.written),
            "removed": list(self.removed),
            "skipped_unmanaged": list(self.skipped_unmanaged),
            "agent_skills_dir": ".agents/skills",
            "claude_commands_dir": ".claude/commands",
        }


def _safe_child(root: Path, *parts: str) -> Path | None:
    """Return a child path guaranteed not to escape `root` through symlinks."""
    resolved_root = root.resolve()
    candidate = root.joinpath(*parts)
    if candidate.is_symlink():
        return None
    for parent in candidate.parents:
        if parent == root:
            break
        if parent.is_symlink():
            return None
    try:
        candidate.parent.resolve().relative_to(resolved_root)
    except (OSError, ValueError):
        return None
    return candidate


def _read_utf8(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _write_if_changed(path: Path, text: str, *, durable: bool = True) -> bool:
    """Atomically write `text` only when the file does not already match."""
    existing = _read_utf8(path)
    if existing == text:
        return False
    try:
        write_atomically(path, text, durable=durable)
    except (NotAFile, OSError):
        return False
    return True


def _memory_body(context: ProjectContext) -> str:
    """Extract user memory for AGENTS.md, supporting both bulleted and plain prose."""
    notes = context.memory_notes()
    if notes:
        return "\n".join(f"- {note}" for note in notes)
    raw = context.memory_text().strip()
    if not raw:
        return ""
    lines = [
        line.rstrip()
        for line in raw.splitlines()
        if line.strip() and line.strip() != MEMORY_HEADING
    ]
    return "\n".join(lines).strip()


def _summary_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _sanitize_context_markers(text: str) -> str:
    """Prevent user-supplied text from breaking or duplicating managed context markers."""
    return (
        text.replace(CONTEXT_START, "")
        .replace(CONTEXT_END, "")
        .replace(CLAUDE_REF_START, "")
        .replace(CLAUDE_REF_END, "")
        .strip()
    )


def build_context_block(context: ProjectContext) -> str:
    """Build the managed Markdown section from `ProjectContext`, or `""` when empty."""
    sections: list[str] = []

    memory = _sanitize_context_markers(_memory_body(context))
    if memory:
        sections.append(
            "### Project Memory\n\n"
            f"{memory}\n\n"
            "Follow these standing project instructions across conversations unless the "
            "writer explicitly overrides them in the current session."
        )

    style_text = _sanitize_context_markers(_summary_text(context.style_summary))
    if style_text:
        sections.append(
            "### Template and Formatting Rules\n\n"
            f"{style_text}\n\n"
            "Follow these project-specific template and formatting rules over general defaults."
        )

    voice_text = _sanitize_context_markers(_summary_text(context.voice_summary))
    if voice_text:
        sections.append(
            "### Author Writing Voice\n\n"
            f"{voice_text}\n\n"
            "Match this author's writing voice whenever drafting or revising prose."
        )

    documents = context.documents()
    if documents:
        doc_lines = [
            "### Reference Material on Disk",
            "",
            "Read these extracted plain-text files when you need details beyond the "
            "summaries above (paths are relative to the project root):",
            "",
        ]
        for doc in documents:
            extracted_rel = f".nexttex/context/extracted/{doc.id}.txt"
            pages = f", {doc.pages} pages" if doc.pages else ""
            clean_name = _sanitize_context_markers(doc.filename)
            clean_note = _sanitize_context_markers(doc.note)
            note = f": {clean_note}" if clean_note else ""
            doc_lines.append(
                f"- `{extracted_rel}` ({clean_name}, {KIND_LABEL[doc.kind]}{pages}){note}"
            )
        sections.append("\n".join(doc_lines))

    if not sections:
        return ""

    header = (
        "## TexBang Project Context\n\n"
        "Managed automatically by TexBang from the project Context panel "
        "(`.nexttex/context/`). Edit custom project instructions outside these markers."
    )
    body = "\n\n".join([header, *sections])
    return f"{CONTEXT_START}\n{body}\n{CONTEXT_END}"


def _strip_block(text: str, pattern: re.Pattern[str]) -> str:
    cleaned = pattern.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _sync_claude_md_for_agents(
    project_root: Path,
    *,
    agents_exists: bool,
    changed_files: list[str],
) -> tuple[bool, bool]:
    """Ensure `CLAUDE.md` imports `AGENTS.md` when `AGENTS.md` exists.

    Returns `(claude_md_exists, structural_change)`.
    """
    claude_path = _safe_child(project_root, CLAUDE_FILENAME)
    if claude_path is None:
        return False, False

    existing = _read_utf8(claude_path)
    existed = existing is not None

    if agents_exists:
        if not existed:
            _write_if_changed(claude_path, CLAUDE_REF_BLOCK + "\n")
            changed_files.append(CLAUDE_FILENAME)
            return True, True

        assert existing is not None
        if _CLAUDE_REF_BLOCK_RE.search(existing):
            updated = _CLAUDE_REF_BLOCK_RE.sub(CLAUDE_REF_BLOCK, existing, count=1)
            if not updated.endswith("\n"):
                updated += "\n"
            if _write_if_changed(claude_path, updated):
                changed_files.append(CLAUDE_FILENAME)
            return True, False

        if _MENTIONS_AGENTS_RE.search(existing):
            # User already wired AGENTS.md into CLAUDE.md manually; leave untouched.
            return True, False

        stripped = existing.lstrip("\n")
        updated = (
            f"{CLAUDE_REF_BLOCK}\n\n{stripped}" if stripped else f"{CLAUDE_REF_BLOCK}\n"
        )
        if not updated.endswith("\n"):
            updated += "\n"
        if _write_if_changed(claude_path, updated):
            changed_files.append(CLAUDE_FILENAME)
        return True, False

    # AGENTS.md was removed (only existed as TexBang's empty scaffold): clean up
    # our managed reference block from CLAUDE.md if present.
    if not existed or existing is None or not _CLAUDE_REF_BLOCK_RE.search(existing):
        return existed, False

    remainder = _strip_block(existing, _CLAUDE_REF_BLOCK_RE)
    if not remainder:
        try:
            claude_path.unlink(missing_ok=True)
            changed_files.append(CLAUDE_FILENAME)
            return False, True
        except OSError:
            return True, False

    if _write_if_changed(claude_path, remainder + "\n"):
        changed_files.append(CLAUDE_FILENAME)
    return True, False


def sync_project_instructions(
    project_root: Path,
    context: ProjectContext,
) -> InstructionSyncResult:
    """Sync project memory/style/voice/sources into `AGENTS.md` and `CLAUDE.md`.

    Auto-creates `AGENTS.md` (and `CLAUDE.md` referencing it) only when
    memory or context items exist. Never overwrites user text outside markers.
    """
    result = InstructionSyncResult()
    agents_path = _safe_child(project_root, AGENTS_FILENAME)
    if agents_path is None:
        return result

    block = build_context_block(context)
    existing = _read_utf8(agents_path)
    existed = existing is not None

    if block:
        result.active = True
        if not existed:
            content = f"{AGENTS_DEFAULT_HEADER}\n\n{block}\n"
            _write_if_changed(agents_path, content)
            result.changed_files.append(AGENTS_FILENAME)
            result.structural = True
            result.agents_md_exists = True
        else:
            assert existing is not None
            if _CONTEXT_BLOCK_RE.search(existing):
                updated = _CONTEXT_BLOCK_RE.sub(lambda _m: block, existing, count=1)
            else:
                base = existing.rstrip()
                updated = f"{base}\n\n{block}" if base else f"{AGENTS_DEFAULT_HEADER}\n\n{block}"
            if not updated.endswith("\n"):
                updated += "\n"
            if _write_if_changed(agents_path, updated):
                result.changed_files.append(AGENTS_FILENAME)
            result.agents_md_exists = True

        claude_exists, claude_structural = _sync_claude_md_for_agents(
            project_root,
            agents_exists=True,
            changed_files=result.changed_files,
        )
        result.claude_md_exists = claude_exists
        result.structural = result.structural or claude_structural
        return result

    # Context is completely empty: never create AGENTS.md on untouched projects.
    if not existed or existing is None:
        claude_path = _safe_child(project_root, CLAUDE_FILENAME)
        result.agents_md_exists = False
        result.claude_md_exists = bool(claude_path and claude_path.is_file())
        return result

    if not _CONTEXT_BLOCK_RE.search(existing):
        # User's own AGENTS.md without TexBang markers: leave untouched.
        claude_path = _safe_child(project_root, CLAUDE_FILENAME)
        result.agents_md_exists = True
        result.claude_md_exists = bool(claude_path and claude_path.is_file())
        return result

    remainder = _strip_block(existing, _CONTEXT_BLOCK_RE)
    if not remainder or remainder == AGENTS_DEFAULT_HEADER:
        try:
            agents_path.unlink(missing_ok=True)
            result.changed_files.append(AGENTS_FILENAME)
            result.structural = True
            result.agents_md_exists = False
        except OSError:
            result.agents_md_exists = True
    else:
        if _write_if_changed(agents_path, remainder + "\n"):
            result.changed_files.append(AGENTS_FILENAME)
        result.agents_md_exists = True

    claude_exists, claude_structural = _sync_claude_md_for_agents(
        project_root,
        agents_exists=result.agents_md_exists,
        changed_files=result.changed_files,
    )
    result.claude_md_exists = claude_exists
    result.structural = result.structural or claude_structural
    return result


def _prompt_description(prompt: prompt_lib.Prompt) -> str:
    hint = str(prompt.as_dict().get("hint") or "").replace("\r", " ").replace("\n", " ").strip()
    if not hint:
        hint = f"TexBang reusable command /{prompt.name}"
    return hint[:200]


def _render_agent_skill(prompt: prompt_lib.Prompt) -> str:
    """Render `.agents/skills/<name>/SKILL.md` for CodeX, Agy, and DSH."""
    name_yaml = json.dumps(prompt.name, ensure_ascii=False)
    desc_yaml = json.dumps(_prompt_description(prompt), ensure_ascii=False)
    marker = f"{MANAGED_PROMPT_PREFIX}{prompt.name} -->"
    return (
        "---\n"
        f"name: {name_yaml}\n"
        f"description: {desc_yaml}\n"
        "---\n"
        f"{marker}\n\n"
        f"{prompt.text.strip()}\n"
    )


def _render_claude_command(prompt: prompt_lib.Prompt) -> str:
    """Render `.claude/commands/<name>.md` for Claude Code `/<name>`."""
    desc_yaml = json.dumps(_prompt_description(prompt), ensure_ascii=False)
    marker = f"{MANAGED_PROMPT_PREFIX}{prompt.name} -->"
    body = prompt.text.strip()
    if "$ARGUMENTS" not in body:
        body = f"{body}\n\nAdditional writer instructions (if any): $ARGUMENTS"
    return (
        "---\n"
        f"description: {desc_yaml}\n"
        "---\n"
        f"{marker}\n\n"
        f"{body}\n"
    )


def _is_managed_prompt_file(path: Path) -> bool:
    text = _read_utf8(path)
    return bool(text and MANAGED_PROMPT_RE.search(text))


def sync_project_commands(project_root: Path) -> CommandSyncResult:
    """Sync TexBang prompts into `.agents/skills/` and `.claude/commands/`.

    Never overwrites or removes hand-authored user skills or commands that do
    not carry TexBang's managed marker.
    """
    result = CommandSyncResult()
    available = prompt_lib.available(project_root)
    active_names = {p.name for p in available}
    result.command_names = [p.name for p in available]

    agents_skills_dir = _safe_child(project_root, ".agents", "skills")
    claude_commands_dir = _safe_child(project_root, ".claude", "commands")

    # Keep generated harness mirror folders untracked by git so Git-over-SSH
    # never commits `.agents/` or `.claude/` into user repositories.
    for mirror_dir in (".agents", ".claude"):
        ignore_path = _safe_child(project_root, mirror_dir, ".gitignore")
        if ignore_path is not None and not ignore_path.exists():
            _write_if_changed(ignore_path, "*\n", durable=False)

    # 1. Write / update active commands into both harness directories.
    for prompt in available:
        if agents_skills_dir is not None:
            skill_file = _safe_child(project_root, ".agents", "skills", prompt.name, "SKILL.md")
            if skill_file is not None:
                rel = f".agents/skills/{prompt.name}/SKILL.md"
                if skill_file.exists() and not _is_managed_prompt_file(skill_file):
                    result.skipped_unmanaged.append(rel)
                else:
                    if _write_if_changed(skill_file, _render_agent_skill(prompt), durable=False):
                        result.written.append(rel)

        if claude_commands_dir is not None:
            cmd_file = _safe_child(project_root, ".claude", "commands", f"{prompt.name}.md")
            if cmd_file is not None:
                rel = f".claude/commands/{prompt.name}.md"
                if cmd_file.exists() and not _is_managed_prompt_file(cmd_file):
                    result.skipped_unmanaged.append(rel)
                else:
                    if _write_if_changed(cmd_file, _render_claude_command(prompt), durable=False):
                        result.written.append(rel)

    # 2. Prune stale TexBang-managed files whose prompts were removed.
    if agents_skills_dir is not None and agents_skills_dir.is_dir():
        for entry in sorted(agents_skills_dir.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            if entry.name in active_names:
                continue
            skill_file = entry / "SKILL.md"
            if skill_file.is_file() and not skill_file.is_symlink() and _is_managed_prompt_file(skill_file):
                try:
                    skill_file.unlink()
                    result.removed.append(f".agents/skills/{entry.name}/SKILL.md")
                    if not any(entry.iterdir()):
                        entry.rmdir()
                except OSError:
                    pass

    if claude_commands_dir is not None and claude_commands_dir.is_dir():
        for entry in sorted(claude_commands_dir.iterdir()):
            if not entry.is_file() or entry.is_symlink() or entry.suffix.lower() != ".md":
                continue
            if entry.stem in active_names:
                continue
            if _is_managed_prompt_file(entry):
                try:
                    entry.unlink()
                    result.removed.append(f".claude/commands/{entry.name}")
                except OSError:
                    pass

    return result


def sync_project_harness_workspace(
    project_root: Path,
    context: ProjectContext,
) -> dict[str, object]:
    """Sync both project instructions (`AGENTS.md`/`CLAUDE.md`) and harness commands."""
    instructions = sync_project_instructions(project_root, context)
    commands = sync_project_commands(project_root)
    return {
        "instructions": instructions.as_dict(),
        "commands": commands.as_dict(),
    }


def build_harness_distill_prompt(context: ProjectContext, kind: str) -> tuple[str, str] | None:
    """Return a concise terminal-friendly distillation prompt and relative output path.

    Unlike `ProjectContext.distillation_request` (which embeds up to 24 kB of
    raw extracted text for an API call), interactive CLI/WebUI harnesses have
    file-reading tools of their own. Pointing them directly at
    `.nexttex/context/extracted/<id>.txt` avoids flooding PTY stdin and lets
    every harness read the full extracted files cleanly.
    """
    if kind not in ("style", "voice"):
        return None
    docs = [d for d in context.documents() if d.kind == kind]
    readable = [d for d in docs if context.extracted_text(d).strip()]
    if not readable:
        return None

    file_list = ", ".join(
        f".nexttex/context/extracted/{d.id}.txt ({d.filename})" for d in readable
    )
    output_rel = f".nexttex/context/{kind}.md"
    if kind == "style":
        prompt = (
            f"Read the uploaded template/formatting guide text in {file_list}. "
            f"Write a concise, checkable markdown summary of the formatting rules "
            f"(margins, headings, spacing, citations, section order, exact values) "
            f"to `{output_rel}`, replacing any existing content. "
            f"Omit submission logistics. Confirm in one short sentence when done."
        )
    else:
        prompt = (
            f"Read the author's writing sample text in {file_list}. "
            f"Analyze observable writing-voice traits (sentence length, paragraph flow, "
            f"person/voice, hedging, transitions, preferred vocabulary, technical notation, "
            f"and habits they avoid) and write a concise actionable markdown guide to "
            f"`{output_rel}`, replacing any existing content. "
            f"Confirm in one short sentence when done."
        )
    return prompt, output_rel
