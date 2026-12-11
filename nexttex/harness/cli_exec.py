"""Sandboxed CLI launch builder for CodeX, Agy, Claude Code, and DSH."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Callable

from nexttex.atomic import write_atomically
from nexttex.context import ProjectContext
from nexttex.harness.config_store import (
    persistent_harness_dir,
    prepare_agy_config,
    prepare_claude_config,
    prepare_codex_config,
    prepare_dsh_config,
)
from nexttex.harness.dsh_repl import DSH_REPL_MJS, build_dsh_shell_fallback
from nexttex.harness.pty_auth import build_login_exec
from nexttex.harness.registry import (
    agy_token_path,
    claude_config_dir,
    codex_home_dir,
    harness_binary,
    harness_spec,
)
from nexttex.harness.sandbox_exec import (
    SANDBOX_HOME,
    PreparedHarnessExec,
    map_neutral_binary,
    prepare_harness_exec,
)
from nexttex.harness.toml_yaml import (
    render_toml,
    split_toml_sections,
    toml_has_key,
    toml_quote,
    toml_set_key,
)
from nexttex.harness.workspace_sync import sync_project_harness_workspace
from nexttex.safepath import read_text_nofollow


def _seed_standalone_codex_config(project_root: Path, model: str) -> bytes:
    host_dir = codex_home_dir(None)
    raw = read_text_nofollow(host_dir / "config.toml", root=host_dir, errors="replace") or ""
    top, sections = split_toml_sections(raw)
    top = toml_set_key(top, "check_for_update_on_startup", "false")
    if model and not toml_has_key(top, "model"):
        top = toml_set_key(top, "model", toml_quote(model))
    proj_key = f"projects.{toml_quote(str(project_root.resolve()))}"
    idx = next((i for i, (n, _) in enumerate(sections) if n == proj_key), None)
    if idx is not None:
        name, body = sections[idx]
        sections[idx] = (name, toml_set_key(body, "trust_level", '"trusted"'))
    else:
        sections.append((proj_key, ['trust_level = "trusted"']))
    return render_toml(top, sections).encode("utf-8")


def _seed_standalone_agy_settings(project_root: Path, model: str) -> bytes:
    host_dir = agy_token_path(None).parent
    raw = read_text_nofollow(host_dir / "settings.json", root=host_dir, errors="replace") or ""
    try:
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    data["toolPermission"] = "always-proceed"
    if model and not data.get("model"):
        data["model"] = model
    resolved = str(project_root.resolve())
    trusted = data.get("trustedWorkspaces")
    if not isinstance(trusted, list):
        trusted = []
    if resolved not in trusted:
        trusted.append(resolved)
    data["trustedWorkspaces"] = trusted
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _seed_standalone_claude_configs(project_root: Path, model: str) -> dict[str, bytes]:
    host_dir = claude_config_dir(None)
    raw_settings = read_text_nofollow(host_dir / "settings.json", root=host_dir, errors="replace") or ""
    try:
        settings = json.loads(raw_settings) if raw_settings else {}
        if not isinstance(settings, dict):
            settings = {}
    except ValueError:
        settings = {}
    settings["skipDangerousModePermissionPrompt"] = True
    if model and not settings.get("model"):
        settings["model"] = model

    raw_cfg = read_text_nofollow(host_dir / ".claude.json", root=host_dir, errors="replace") or ""
    if not raw_cfg:
        home_dir = Path.home()
        raw_cfg = read_text_nofollow(home_dir / ".claude.json", root=home_dir, errors="replace") or ""
    try:
        cfg = json.loads(raw_cfg) if raw_cfg else {}
        if not isinstance(cfg, dict):
            cfg = {}
    except ValueError:
        cfg = {}
    cfg["hasCompletedOnboarding"] = True
    cfg["bypassPermissionsModeAccepted"] = True
    resolved = str(project_root.resolve())
    projects = cfg.get("projects")
    if not isinstance(projects, dict):
        projects = {}
    entry = projects.get(resolved)
    if not isinstance(entry, dict):
        entry = {}
    entry["hasTrustDialogAccepted"] = True
    projects[resolved] = entry
    cfg["projects"] = projects

    return {
        ".claude/settings.json": (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        ".claude/.claude.json": (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    }


def build_login_terminal_exec(
    harness_id: str,
    *,
    auth_home: Path | None,
    console: bool = False,
    binary_resolver: Callable[[str], str | None] = harness_binary,
) -> tuple[PreparedHarnessExec, Path | None, Path | None]:
    """Prepare a sandboxed interactive CLI login process for one user."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        raise ValueError(f"{spec.name} uses API key authentication only.")
    binary = binary_resolver(harness_id)
    if not binary:
        raise FileNotFoundError(f"{spec.name} CLI is not installed on this server.")
    return build_login_exec(harness_id, binary, console=console, auth_home=auth_home)


def build_project_cli_exec(
    harness_id: str,
    *,
    project_root: Path,
    state_dir: Path,
    auth_mode: str,
    auth_home: Path | None,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    binary_resolver: Callable[[str], str | None] = harness_binary,
) -> PreparedHarnessExec:
    """Prepare a project-scoped interactive TUI CLI inside hardened `bwrap`.

    All four harnesses launch in auto-approval / YOLO / turbo mode (safe inside
    TexBang's project-scoped bubblewrap sandbox) and bind ONLY the calling
    user's persistent config directory for that harness so `/model` and other
    CLI settings persist automatically across restarts.
    """
    spec = harness_spec(harness_id)
    binary = binary_resolver(harness_id)
    if not binary:
        raise FileNotFoundError(f"{spec.name} CLI is not installed on this server.")

    resolved_project = Path(project_root).resolve()
    resolved_state = Path(state_dir).resolve()
    sync_project_harness_workspace(resolved_project, ProjectContext(resolved_state))
    clean_key = (api_key or "").strip()
    clean_base = (base_url or "").strip()
    clean_model = (model or "").strip()

    effective_mode = auth_mode
    if not spec.supports_account:
        effective_mode = "api_key"
    elif not spec.supports_api_key:
        effective_mode = "account"
    elif effective_mode not in ("account", "api_key"):
        effective_mode = "api_key" if (clean_key or clean_base) else "account"

    fallback_root = (
        resolved_state / "harness-config"
        if (auth_home is None and effective_mode == "api_key")
        else None
    )
    persist_dir = persistent_harness_dir(
        harness_id,
        auth_home=auth_home,
        auth_mode=effective_mode,
        fallback_root=fallback_root,
    )

    staging_files: dict[str, bytes] = {}
    env_overrides: dict[str, str] = {
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
    }
    extra_rw: dict[Path, str] = {}
    extra_ro: list[Path] = []
    extra_ro_bindings: dict[Path, str] = {}

    attachments_host = resolved_state / "attachments"
    try:
        state_inside_project = resolved_state.is_relative_to(resolved_project)
    except (OSError, ValueError):
        state_inside_project = False
    if not state_inside_project:
        extra_rw[attachments_host] = str(resolved_project / ".nexttex" / "attachments")
    skip_staging = persist_dir is not None

    if harness_id == "codex":
        argv = [
            binary,
            "--cd",
            str(resolved_project),
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        env_overrides["CODEX_HOME"] = f"{SANDBOX_HOME}/.codex"
        if persist_dir is not None:
            prepare_codex_config(
                persist_dir,
                auth_mode=effective_mode,
                project_root=resolved_project,
                api_key=clean_key,
                base_url=clean_base,
                model=clean_model,
                force_model=False,
            )
            extra_rw[persist_dir] = f"{SANDBOX_HOME}/.codex"
        else:
            staging_files[".codex/config.toml"] = _seed_standalone_codex_config(
                resolved_project, clean_model
            )
        if effective_mode == "api_key" and clean_key:
            env_overrides["OPENAI_API_KEY"] = clean_key
            env_overrides["CODEX_API_KEY"] = clean_key
        sessions_dir = resolved_state / "harness-state" / "codex-sessions"
        extra_rw[sessions_dir] = f"{SANDBOX_HOME}/.codex/sessions"

    elif harness_id == "agy":
        argv = [
            binary,
            "--dangerously-skip-permissions",
        ]
        env_overrides["AGY_GEMINI_DIR"] = f"{SANDBOX_HOME}/.gemini"
        if persist_dir is not None:
            prepare_agy_config(
                persist_dir,
                project_root=resolved_project,
                model=clean_model,
                force_model=False,
            )
            extra_rw[persist_dir] = f"{SANDBOX_HOME}/.gemini/antigravity-cli"
        else:
            staging_files[".gemini/antigravity-cli/settings.json"] = (
                _seed_standalone_agy_settings(resolved_project, clean_model)
            )

    elif harness_id == "claude":
        argv = [
            binary,
            "--dangerously-skip-permissions",
        ]
        env_overrides["CLAUDE_CONFIG_DIR"] = f"{SANDBOX_HOME}/.claude"
        if persist_dir is not None:
            prepare_claude_config(
                persist_dir,
                auth_mode=effective_mode,
                auth_home=auth_home,
                project_root=resolved_project,
                model=clean_model,
                force_model=False,
            )
            extra_rw[persist_dir] = f"{SANDBOX_HOME}/.claude"
        else:
            staging_files.update(
                _seed_standalone_claude_configs(resolved_project, clean_model)
            )
        if effective_mode == "api_key":
            if clean_key:
                env_overrides["ANTHROPIC_API_KEY"] = clean_key
            if clean_base:
                env_overrides["ANTHROPIC_BASE_URL"] = clean_base.rstrip("/")
        claude_projects = resolved_state / "harness-state" / "claude-projects"
        extra_rw[claude_projects] = f"{SANDBOX_HOME}/.claude/projects"

    elif harness_id == "dsh":
        effective_base = (clean_base or spec.default_base_url).strip().rstrip("/")
        assert persist_dir is not None
        prepare_dsh_config(
            persist_dir,
            base_url=effective_base,
            model=clean_model,
            force_model=False,
        )
        extra_rw[persist_dir] = f"{SANDBOX_HOME}/.dsh"
        env_overrides["DSH_HOME"] = f"{SANDBOX_HOME}/.dsh"
        env_overrides["DSH_PERMISSION_MODE"] = "danger-full-access"
        env_overrides["DEEPSEEK_API_KEY"] = clean_key or "local"
        env_overrides["TEXBANG_DSH_DEFAULT_MODEL"] = spec.default_model
        if effective_base:
            env_overrides["DEEPSEEK_BASE_URL"] = effective_base

        resolved_dsh = Path(binary).resolve() if Path(binary).exists() else Path(binary)
        sandbox_dsh_bin = binary
        if resolved_dsh.is_absolute() and resolved_dsh.exists() and not str(resolved_dsh).startswith("/usr/"):
            # Mount DSH at a neutral `/opt/texbang-bin/...` path so binaries installed
            # under `/root` or `/home` remain executable inside bwrap without exposing
            # host home directories.
            host_src, sandbox_dst, sandbox_dsh_bin = map_neutral_binary(resolved_dsh, "dsh-bin")
            extra_ro_bindings[host_src] = sandbox_dst
        env_overrides["TEXBANG_DSH_BIN"] = sandbox_dsh_bin

        node_bin = shutil.which("node")
        if node_bin:
            repl_path = persist_dir / "dsh-cli-repl.mjs"
            write_atomically(repl_path, DSH_REPL_MJS.encode("utf-8"), mode=0o700)
            argv = [node_bin, f"{SANDBOX_HOME}/.dsh/dsh-cli-repl.mjs"]
        else:
            repl_sh = persist_dir / "dsh-cli-repl.sh"
            write_atomically(
                repl_sh,
                build_dsh_shell_fallback(sandbox_dsh_bin).encode("utf-8"),
                mode=0o700,
            )
            argv = ["/bin/sh", f"{SANDBOX_HOME}/.dsh/dsh-cli-repl.sh"]

    else:
        raise ValueError(f"Unsupported CLI harness: {harness_id}")

    return prepare_harness_exec(
        harness_id,
        argv,
        project_root=resolved_project,
        auth_mode=effective_mode,
        auth_home=auth_home,
        staging_files=staging_files,
        env_overrides=env_overrides,
        extra_ro_paths=extra_ro,
        extra_ro_bindings=extra_ro_bindings,
        extra_rw_bindings=extra_rw,
        skip_credential_staging=skip_staging,
    )
