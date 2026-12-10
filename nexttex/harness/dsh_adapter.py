"""DeepSeek Harness (`dsh`) adapter driven over ACP stdio inside hardened `bwrap`.

API-key only (no account sign-in). Generates an ephemeral `$DSH_HOME` profile
patch matching `@deepseek-ai/dsh-acp-app` and `@deepseek-ai/dsh-llm-deepseek`
(`id: llm-deepseek`, `id: agent-default-model`, `id: acp`), passes the caller's
API key via `DEEPSEEK_API_KEY` and Base URL via `DEEPSEEK_BASE_URL` + `baseURL`,
runs `dsh --profile acp` directly without Mihomo proxy routing by default, and
cleans up all staged files on disconnect.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from nexttex.harness.acp_client import AcpClient
from nexttex.harness.agy_adapter import translate_acp_update
from nexttex.harness.base import CliHarnessAgent
from nexttex.harness.registry import default_slash_commands, harness_binary, harness_spec
from nexttex.harness.sandbox_exec import SANDBOX_HOME, prepare_harness_exec


def build_dsh_patch_yaml(*, base_url: str, model: str) -> bytes:
    """Build an ephemeral `cordis.patch.yml` matching `@deepseek-ai/dsh-acp-app`."""
    spec = harness_spec("dsh")
    effective_base = (base_url or spec.default_base_url).strip().rstrip("/")
    effective_model = (model or spec.default_model).strip()
    doc = [
        "- id: llm-deepseek",
        "  config:",
        '    apiKeyEnv: "DEEPSEEK_API_KEY"',
    ]
    if effective_base:
        doc.append(f"    baseURL: {json.dumps(effective_base)}")
    doc.extend([
        "",
        "- id: agent-default-model",
        "  config:",
        '    provider: "deepseek-official"',
        f"    model: {json.dumps(effective_model)}",
        "",
        "- id: acp",
        "  config:",
        '    provider: "deepseek-official"',
        f"    model: {json.dumps(effective_model)}",
    ])
    return ("\n".join(doc) + "\n").encode("utf-8")


class DshHarnessAgent(CliHarnessAgent):
    harness_id = "dsh"

    def __init__(self, project_root: Path, state_dir: Path, **kwargs: Any) -> None:
        super().__init__(project_root, state_dir, **kwargs)
        self._client = AcpClient()
        self._needs_reconnect = False

    def slash_commands(self) -> list[dict[str, str]]:
        if self._client.available_commands:
            return list(self._client.available_commands)
        return default_slash_commands("dsh")

    def _on_credentials_changed(self) -> None:
        self._needs_reconnect = True
        self._remote_session_id = ""

    async def _ensure_client(self) -> AcpClient:
        if self._needs_reconnect:
            self._needs_reconnect = False
            await self._client.close()
        if self._client.alive and self._client.session_id:
            return self._client

        binary = harness_binary("dsh")
        if not binary:
            raise RuntimeError("DSH CLI is not installed on this server.")
        if not self._api_key and not self._base_url:
            raise RuntimeError("DSH requires an API key (or custom Base URL).")

        spec = harness_spec("dsh")
        effective_base = (self._base_url or spec.default_base_url).strip().rstrip("/")
        patch_bytes = build_dsh_patch_yaml(base_url=effective_base, model=self.model)
        # Place the patch at `$DSH_HOME/cordis.patch.yml` (home layer) rather than
        # pre-creating `$DSH_HOME/profiles/acp/`, so `dsh` auto-initializes the
        # shipped `acp` profile template cleanly before layering our override.
        staging_files = {
            ".dsh/cordis.patch.yml": patch_bytes,
        }
        env_overrides: dict[str, str] = {
            "DSH_HOME": f"{SANDBOX_HOME}/.dsh",
            "DEEPSEEK_API_KEY": self._api_key or "local",
        }
        if effective_base:
            env_overrides["DEEPSEEK_BASE_URL"] = effective_base
        prepared = prepare_harness_exec(
            "dsh",
            [binary, "--profile", "acp"],
            project_root=self.root,
            auth_mode="api_key",
            staging_files=staging_files,
            env_overrides=env_overrides,
        )
        await self._client.start(prepared, init_timeout=60.0)
        self._remote_session_id = await self._client.ensure_session(
            str(self.root),
            resume_id=self._remote_session_id,
            model=self.model,
        )
        return self._client

    async def _execute_turn(self, prompt: str, context: str) -> None:
        first_turn = not (self._client.alive and self._client.session_id)
        client = await self._ensure_client()
        full_prompt = self._compose_prompt(prompt, context=context, include_system=first_turn)
        tool_starts: dict[str, tuple[float, str]] = {}
        stream_state = {"thinking": False, "writing": False}

        async def on_update(params: dict[str, Any]) -> None:
            for ev in translate_acp_update(params, tool_starts=tool_starts, state=stream_state):
                await self._emit(ev)

        try:
            await client.prompt(full_prompt, on_update=on_update)
        finally:
            if stream_state["thinking"]:
                await self._emit({"type": "thinking_end"})
            if stream_state["writing"]:
                await self._emit({"type": "text_end"})

    async def set_model(self, model: str | None) -> None:
        prev = self.model
        await super().set_model(model)
        if self.model != prev:
            self._needs_reconnect = True

    async def _interrupt_backend(self) -> None:
        await self._client.cancel()

    async def disconnect(self) -> None:
        await super().disconnect()
        await self._client.close()
