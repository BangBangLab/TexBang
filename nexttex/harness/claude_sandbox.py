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
"""

from __future__ import annotations

from pathlib import Path
from subprocess import PIPE
from typing import Any

import anyio
from anyio.streams.text import TextReceiveStream, TextSendStream
from claude_agent_sdk._errors import CLIConnectionError, CLINotFoundError
from claude_agent_sdk._internal.task_compat import spawn_detached
from claude_agent_sdk._internal.transport.subprocess_cli import (
    _ACTIVE_CHILDREN,
    _SDK_READS_SESSION_STATE_ENV,
    SubprocessCLITransport,
)
from claude_agent_sdk._version import __version__ as _SDK_VERSION

from nexttex.harness.sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec


class SandboxedClaudeTransport(SubprocessCLITransport):
    """SubprocessCLITransport that confines `claude` inside TexBang's `bwrap` sandbox."""

    def __init__(
        self,
        prompt: Any,
        options: Any,
        *,
        project_root: Path,
        state_dir: Path,
        auth_mode: str = "account",
        api_key: str = "",
        base_url: str = "",
    ) -> None:
        super().__init__(prompt=prompt, options=options)
        self._project_root = Path(project_root).resolve()
        self._state_dir = Path(state_dir).resolve()
        self._auth_mode = auth_mode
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
        self._reject_windows_batch_cli(self._cli_path)

        cmd = self._build_command()
        env_overrides: dict[str, str] = {
            "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
            "CLAUDE_AGENT_SDK_VERSION": _SDK_VERSION,
            _SDK_READS_SESSION_STATE_ENV: "1",
            "CLAUDE_CONFIG_DIR": f"{SANDBOX_HOME}/.claude",
            **(self._options.env or {}),
        }
        if self._options.enable_file_checkpointing:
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
            stderr_dest = PIPE if self._options.stderr is not None else None
            self._process = await anyio.open_process(
                prepared.argv,
                stdin=PIPE,
                stdout=PIPE,
                stderr=stderr_dest,
                cwd=prepared.cwd,
                env=prepared.env,
            )
            _ACTIVE_CHILDREN.add(self._process)
            if self._process.stdout:
                self._stdout_stream = TextReceiveStream(self._process.stdout)
            if stderr_dest is PIPE and self._process.stderr:
                self._stderr_stream = TextReceiveStream(self._process.stderr)
                self._stderr_task = spawn_detached(self._handle_stderr())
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
