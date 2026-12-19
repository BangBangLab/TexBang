"""Project-scoped protocol clients with no shared transcript directory."""

from __future__ import annotations

import json
from pathlib import Path

from nexttex.context import ProjectContext
from .config_store import build_codex_api_config, seed_standalone_codex_config
from .history import Conversation
from .registry import harness_binary, harness_spec
from .sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec
from .workspace_sync import sync_project_harness_workspace


def supports_gui(provider: str, auth_mode: str, *, hosted: bool) -> bool:
    """Support personal Agy ACP and keyed integrations in hosted workspaces.

    App-server account auth is for local clients. Subscription users of
    Claude Code can still use the unmodified interactive terminal.
    """
    if provider == "agy":
        return auth_mode == "account"
    if provider == "codex" and not hosted:
        return True
    return provider in ("codex", "claude") and auth_mode == "api_key"


def build_project_gui_exec(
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
) -> PreparedHarnessExec:
    """Launch only a supported stdio protocol inside a fresh private HOME.

    No GUI client shares its vendor session database with another window,
    even under the same account. Staged settings do not replace TUI settings
    when a process exits. Account credentials follow the usual refresh path.
    """
    if not supports_gui(harness_id, auth_mode, hosted=auth_home is not None):
        raise ValueError("This account requires the interactive terminal.")
    binary = harness_binary(harness_id)
    if not binary:
        raise FileNotFoundError(f"{harness_spec(harness_id).name} CLI is not installed.")
    if conversation:
        model = conversation.model or model
    root = project_root.resolve()
    state = state_dir.resolve()
    sync_project_harness_workspace(root, ProjectContext(state))
    files: dict[str, bytes] = {}
    env: dict[str, str] = {}
    if harness_id == "codex":
        args = [binary, "app-server", "--listen", "stdio://"]
        env["CODEX_HOME"] = f"{SANDBOX_HOME}/.codex"
        if auth_mode == "api_key":
            files[".codex/config.toml"] = build_codex_api_config(base_url=base_url, model=model)
            if api_key:
                files[".codex/auth.json"] = json.dumps({"OPENAI_API_KEY": api_key}).encode()
                env.update(OPENAI_API_KEY=api_key, CODEX_API_KEY=api_key)
        else:
            files[".codex/config.toml"] = seed_standalone_codex_config(root, model)
    elif harness_id == "claude":
        args = [
            binary, "-p", "--verbose", "--input-format", "stream-json",
            "--output-format", "stream-json", "--include-partial-messages",
            "--permission-prompt-tool", "stdio", "--strict-mcp-config",
            "--setting-sources", "user",
        ]
        if model:
            args.extend(["--model", model])
        if conversation and conversation.resume_id:
            args.extend(["--resume", conversation.resume_id])
        if conversation and conversation.effort:
            args.extend(["--effort", conversation.effort])
        env["CLAUDE_CONFIG_DIR"] = f"{SANDBOX_HOME}/.claude"
        if api_key:
            env["ANTHROPIC_API_KEY"] = api_key
        if base_url:
            env["ANTHROPIC_BASE_URL"] = base_url.rstrip("/")
    else:
        args = [binary, "acp", "--stdio"]
        env["AGY_GEMINI_DIR"] = f"{SANDBOX_HOME}/.gemini"
        settings = {"trustedWorkspaces": [str(root)], **({"model": model} if model else {})}
        files[".gemini/antigravity-cli/settings.json"] = json.dumps(settings).encode()

    # Mount even an empty upload directory. A first attachment can arrive
    # hours after the CLI started and .nexttex itself is masked.
    bindings = {state / "attachments": str(root / ".nexttex" / "attachments")}
    if conversation:
        bindings.update(conversation.native.bindings(env))
    return prepare_harness_exec(
        harness_id, args, project_root=root, auth_mode=auth_mode, auth_home=auth_home,
        staging_files=files, env_overrides=env, extra_rw_bindings=bindings,
        isolate_project_config=True,
    )
