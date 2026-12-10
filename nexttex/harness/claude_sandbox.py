"""Hardened bubblewrap transport for `claude_agent_sdk` (`ProjectAgent`).

Wraps the Claude Code CLI child process in `nexttex.harness.sandbox_exec` so:
- On Linux (and Fail-Closed under `root`), Claude Code runs as non-root
  `uid=1000` with `--cap-drop ALL` and mount-namespace access ONLY to the active
  project directory.
- Account mode stages only minimal Claude OAuth credentials into an ephemeral
  `$HOME` (never mounting `/root` or unrelated host projects) and routes traffic
  through `TEXBANG_HARNESS_PROXY` when configured.
- API Key mode injects `ANTHROPIC_API_KEY` (and optional `ANTHROPIC_BASE_URL`)
  into a clean ephemeral `CLAUDE_CONFIG_DIR` with ZERO host account credentials,
  guaranteeing direct key billing rather than host account fallback.

All `claude_agent_sdk._internal` imports are resolved lazily inside
`build_sandboxed_claude_transport()` so tests that stub `claude_agent_sdk` or
run different SDK versions never fail on private submodule layout changes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from subprocess import PIPE
from typing import Any

from nexttex.harness.sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec


def build_sandboxed_claude_transport(
    *,
    prompt: Any,
    options: Any,
    project_root: Path,
    state_dir: Path,
    auth_mode: str = "account",
    auth_home: Path | None = None,
    api_key: str = "",
    base_url: str = "",
) -> Any:
    """Instantiate a sandboxed `SubprocessCLITransport` bound to `project_root`."""
    import anyio
    from anyio.streams.text import TextReceiveStream, TextSendStream
    from claude_agent_sdk._errors import CLIConnectionError, CLINotFoundError
    from claude_agent_sdk._internal.transport import subprocess_cli as cli_mod

    sdk_version = ""
    try:
        from claude_agent_sdk._version import __version__ as sdk_version
    except Exception:
        sdk_version = ""

    active_children = getattr(cli_mod, "_ACTIVE_CHILDREN", None)
    reads_state_env = getattr(
        cli_mod, "_SDK_READS_SESSION_STATE_ENV", "CLAUDE_CODE_SDK_READS_SESSION_STATE"
    )
    BaseTransport = cli_mod.SubprocessCLITransport

    class _SandboxedClaudeTransport(BaseTransport):  # type: ignore[misc,valid-type]
        def __init__(self) -> None:
            super().__init__(prompt=prompt, options=options)
            self._project_root = Path(project_root).resolve()
            self._state_dir = Path(state_dir).resolve()
            self._auth_mode = auth_mode
            self._auth_home = Path(auth_home).resolve() if auth_home is not None else None
            self._api_key = (api_key or "").strip()
            self._base_url = (base_url or "").strip()
            self._prepared: PreparedHarnessExec | None = None

        def _claude_projects_state_dir(self) -> Path:
            path = self._state_dir / "harness-state" / "claude-projects"
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            return path

        async def connect(self) -> None:
            if self._process:
                return
            if self._cli_path is None:
                self._cli_path = await anyio.to_thread.run_sync(self._find_cli)
            reject_batch = getattr(self, "_reject_windows_batch_cli", None)
            if callable(reject_batch):
                reject_batch(self._cli_path)

            cmd = self._build_command()
            env_overrides: dict[str, str] = {
                "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
                reads_state_env: "1",
                "CLAUDE_CONFIG_DIR": f"{SANDBOX_HOME}/.claude",
                **(self._options.env or {}),
            }
            if sdk_version:
                env_overrides["CLAUDE_AGENT_SDK_VERSION"] = sdk_version
            if getattr(self._options, "enable_file_checkpointing", False):
                env_overrides["CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"] = "true"
            if self._cwd:
                env_overrides["PWD"] = str(self._cwd)

            if self._auth_mode == "api_key":
                if self._api_key:
                    env_overrides["ANTHROPIC_API_KEY"] = self._api_key
                if self._base_url:
                    env_overrides["ANTHROPIC_BASE_URL"] = self._base_url.rstrip("/")

            try:
                prepared = prepare_harness_exec(
                    "claude",
                    cmd,
                    project_root=self._project_root,
                    auth_mode=self._auth_mode,
                    auth_home=self._auth_home,
                    env_overrides=env_overrides,
                    extra_rw_bindings={
                        self._claude_projects_state_dir(): f"{SANDBOX_HOME}/.claude/projects",
                    },
                )
            except Exception as exc:
                error = CLIConnectionError(f"Failed to prepare Claude sandbox: {exc}")
                self._exit_error = error
                raise error from exc

            self._prepared = prepared
            try:
                stderr_dest = PIPE if getattr(self._options, "stderr", None) is not None else None
                self._process = await anyio.open_process(
                    prepared.argv,
                    stdin=PIPE,
                    stdout=PIPE,
                    stderr=stderr_dest,
                    cwd=prepared.cwd,
                    env=prepared.env,
                )
                if isinstance(active_children, set):
                    active_children.add(self._process)
                if self._process.stdout:
                    self._stdout_stream = TextReceiveStream(self._process.stdout)
                if stderr_dest is PIPE and self._process.stderr:
                    self._stderr_stream = TextReceiveStream(self._process.stderr)
                    handle_stderr = getattr(self, "_handle_stderr", None)
                    if callable(handle_stderr):
                        self._stderr_task = asyncio.create_task(handle_stderr())
                if self._process.stdin:
                    self._stdin_stream = TextSendStream(self._process.stdin)
                self._ready = True
            except FileNotFoundError as exc:
                prepared.cleanup()
                self._prepared = None
                error = CLINotFoundError(f"Claude Code not found at: {self._cli_path}")
                self._exit_error = error
                raise error from exc
            except Exception as exc:
                prepared.cleanup()
                self._prepared = None
                error = CLIConnectionError(f"Failed to start Claude Code: {exc}")
                self._exit_error = error
                raise error from exc

        async def close(self) -> None:
            try:
                await super().close()
            finally:
                prepared, self._prepared = self._prepared, None
                if prepared is not None:
                    prepared.cleanup()

    return _SandboxedClaudeTransport()
