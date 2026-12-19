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
    seed_standalone_agy_settings,
    seed_standalone_claude_configs,
    seed_standalone_codex_config,
)
from nexttex.harness.dsh_repl import DSH_REPL_MJS, build_dsh_shell_fallback
from nexttex.harness.history import Conversation
from nexttex.harness.pty_auth import build_login_exec
from nexttex.harness.registry import (
    harness_binary,
    harness_spec,
    resolve_auth_mode,
)
from nexttex.harness.sandbox_exec import (
    SANDBOX_HOME,
    PreparedHarnessExec,
    map_neutral_binary,
    prepare_harness_exec,
)
from nexttex.harness.workspace_sync import sync_project_harness_workspace

# Compatibility alias for tests referencing the helper directly.
_seed_standalone_codex_config = seed_standalone_codex_config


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
    conversation: Conversation | None = None,
    binary_resolver: Callable[[str], str | None] = harness_binary,
) -> PreparedHarnessExec:
    """Prepare a project-scoped interactive TUI CLI inside hardened `bwrap`.

    A managed terminal resumes only its assigned conversation and carries
    over the selected approval mode. Legacy sessions default to auto.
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

    effective_mode = resolve_auth_mode(
        harness_id, auth_mode, api_key=clean_key, base_url=clean_base
    )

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
    skip_staging = persist_dir is not None and conversation is None
    preferences: dict[str, Path] = {}
    ask = conversation is not None and conversation.mode == "ask"

    if harness_id == "codex":
        argv = [
            binary,
            "--cd",
            str(resolved_project),
            *(["--ask-for-approval", "on-request", "--sandbox", "workspace-write"]
              if ask else ["--dangerously-bypass-approvals-and-sandbox"]),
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
            staging_files[".codex/config.toml"] = seed_standalone_codex_config(
                resolved_project, clean_model
            )
        if effective_mode == "api_key" and clean_key:
            env_overrides["OPENAI_API_KEY"] = clean_key
            env_overrides["CODEX_API_KEY"] = clean_key
        sessions_dir = resolved_state / "harness-state" / "codex-sessions"
        if not conversation:
            extra_rw[sessions_dir] = f"{SANDBOX_HOME}/.codex/sessions"

    elif harness_id == "agy":
        argv = [
            binary,
            *([] if ask else ["--dangerously-skip-permissions"]),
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
                seed_standalone_agy_settings(resolved_project, clean_model)
            )

    elif harness_id == "claude":
        argv = [
            binary,
            *([] if ask else ["--dangerously-skip-permissions"]),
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
                seed_standalone_claude_configs(resolved_project, clean_model)
            )
        if effective_mode == "api_key":
            if clean_key:
                env_overrides["ANTHROPIC_API_KEY"] = clean_key
            if clean_base:
                env_overrides["ANTHROPIC_BASE_URL"] = clean_base.rstrip("/")
        claude_projects = resolved_state / "harness-state" / "claude-projects"
        if not conversation:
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

    if conversation:
        if persist_dir is not None:
            rel = extra_rw.pop(persist_dir).removeprefix(SANDBOX_HOME + "/")
            names = {
                "codex": ("config.toml",), "claude": ("settings.json", ".claude.json"),
                "agy": ("settings.json",),
            }[harness_id]
            preferences = {f"{rel}/{name}": persist_dir / name for name in names}
            if harness_id == "codex" and effective_mode == "api_key" and clean_key:
                staging_files[".codex/auth.json"] = json.dumps({"OPENAI_API_KEY": clean_key}).encode()
        extra_rw.update(conversation.native.bindings(env_overrides))
        if ask and harness_id == "agy":
            argv.extend(["--settings", '{"toolPermission":"request-review"}'])
        if conversation.model:
            argv.extend(["--model", conversation.model])
        if conversation.effort:
            if harness_id == "codex":
                argv.extend(["-c", "model_reasoning_effort=" + json.dumps(conversation.effort)])
            else:
                argv.extend(["--effort", conversation.effort])
        if conversation.resume_id:
            resume = {"codex": "resume", "claude": "--resume", "agy": "--conversation"}
            argv.extend([resume[harness_id], conversation.resume_id])

    return prepare_harness_exec(
        harness_id,
        argv,
        project_root=resolved_project,
        auth_mode=effective_mode,
        auth_home=auth_home,
        staging_files=staging_files,
        preferences=preferences,
        env_overrides=env_overrides,
        extra_ro_paths=extra_ro,
        extra_ro_bindings=extra_ro_bindings,
        extra_rw_bindings=extra_rw,
        skip_credential_staging=skip_staging,
    )
