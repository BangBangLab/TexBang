"""Antigravity CLI (`agy`) harness adapter driven over standard ACP stdio inside `bwrap`.

Account-login only (terminal Google OAuth via `agy acp --login`). Runs inside a
hardened bubblewrap sandbox with only minimal OAuth credentials staged and only
the active project directory mounted read-write.

Translates every ACP `session/update` variant (`agent_message_chunk`,
`agent_thought_chunk`, `plan`, `tool_call`, `tool_call_update`,
`available_commands_update`, `usage_update`) into the exact TexBang frontend
store event shapes (`text`/`text_end`, `thinking`/`thinking_end`, `TodoWrite`
for `Plan`, `tool_use` with `input` for `summariseTool`, `tool_done` with `ms`).
"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any

from nexttex.harness.acp_client import AcpClient
from nexttex.harness.base import CliHarnessAgent
from nexttex.harness.registry import default_slash_commands, harness_binary
from nexttex.harness.sandbox_exec import prepare_harness_exec


def translate_acp_update(
    params: dict[str, Any],
    *,
    tool_starts: dict[str, tuple[float, str]] | None = None,
    state: dict[str, bool] | None = None,
) -> list[dict[str, Any]]:
    """Map an ACP `session/update` payload into zero or more TexBang agent events."""
    update = params.get("update") if isinstance(params.get("update"), dict) else params
    if not isinstance(update, dict):
        return []
    kind = str(update.get("sessionUpdate") or update.get("type") or "")
    events: list[dict[str, Any]] = []

    if kind == "agent_message_chunk":
        text = _chunk_text(update)
        if text:
            if state is not None and state.get("thinking"):
                state["thinking"] = False
                events.append({"type": "thinking_end"})
            if state is not None:
                state["writing"] = True
            events.append({"type": "text", "text": text})
        return events

    if kind == "agent_thought_chunk":
        if state is not None:
            if state.get("writing"):
                state["writing"] = False
                events.append({"type": "text_end"})
            state["thinking"] = True
        events.append({"type": "thinking"})
        return events

    if kind == "plan":
        entries = update.get("entries")
        if isinstance(entries, list):
            todos = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                content = str(entry.get("content") or entry.get("title") or "").strip()
                if not content:
                    continue
                raw_st = str(entry.get("status") or "pending").lower()
                st = "completed" if raw_st in ("completed", "done") else (
                    "in_progress" if raw_st in ("in_progress", "active") else "pending"
                )
                todos.append({"content": content, "status": st})
            if todos:
                events.append({
                    "type": "tool_use",
                    "name": "TodoWrite",
                    "input": {"todos": todos},
                })
        return events

    if kind == "tool_call":
        if state is not None:
            if state.get("thinking"):
                state["thinking"] = False
                events.append({"type": "thinking_end"})
            if state.get("writing"):
                state["writing"] = False
                events.append({"type": "text_end"})
        call_id = str(update.get("toolCallId") or update.get("id") or "")
        title = str(update.get("title") or update.get("name") or "Tool")
        tool_kind = str(update.get("kind") or "")
        name, tool_input = _tool_descriptor_from_acp(update, title, tool_kind)
        if tool_starts is not None and call_id:
            tool_starts[call_id] = (time.monotonic(), name)
        events.append({
            "type": "tool_use",
            "id": call_id,
            "name": name,
            "input": tool_input,
        })
        return events

    if kind == "tool_call_update":
        status = str(update.get("status") or "").lower()
        if status in ("completed", "failed", "error", "cancelled"):
            call_id = str(update.get("toolCallId") or update.get("id") or "")
            title = str(update.get("title") or update.get("name") or "")
            started_at = time.monotonic()
            recorded_name = ""
            if tool_starts is not None and call_id in tool_starts:
                started_at, recorded_name = tool_starts.pop(call_id)
            name = recorded_name or _tool_name_from_acp(title, str(update.get("kind") or ""))
            elapsed_ms = max(0, int((time.monotonic() - started_at) * 1000))
            events.append({
                "type": "tool_done",
                "id": call_id,
                "name": name,
                "ms": elapsed_ms,
                "ok": status == "completed",
            })
        return events

    return events


def _chunk_text(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, dict):
        return str(content.get("text") or "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("text")
        )
    return str(update.get("text") or "")


def _tool_name_from_acp(title: str, kind: str) -> str:
    low = f"{kind} {title}".lower()
    if kind in ("edit", "delete", "move") or "edit" in low or "write" in low or "patch" in low:
        return "Edit"
    if kind == "read" or "read" in low or "view" in low or "open" in low:
        return "Read"
    if kind == "search" or "search" in low or "grep" in low or "find" in low:
        return "Grep"
    if kind == "fetch" or "fetch" in low or "web" in low:
        return "WebFetch"
    if kind == "execute" or "exec" in low or "bash" in low or "shell" in low or "terminal" in low or "run" in low:
        return "Bash"
    return title[:40] or "Tool"


def _tool_descriptor_from_acp(
    update: dict[str, Any],
    title: str,
    kind: str,
) -> tuple[str, dict[str, Any]]:
    name = _tool_name_from_acp(title, kind)
    raw_input = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
    locations = update.get("locations") if isinstance(update.get("locations"), list) else []
    first_path = ""
    for loc in locations:
        if isinstance(loc, dict) and loc.get("path"):
            first_path = str(loc["path"])
            break

    if name == "Bash":
        cmd = str(raw_input.get("command") or raw_input.get("CommandLine") or title).strip()
        return name, {"command": cmd[:200]}
    if name in ("Read", "Edit", "Write"):
        fpath = str(
            first_path
            or raw_input.get("file_path")
            or raw_input.get("path")
            or raw_input.get("Path")
            or title
        ).strip()
        return name, {"file_path": fpath[:200]}
    if name in ("Grep", "Glob", "WebSearch", "WebFetch"):
        pat = str(
            raw_input.get("pattern")
            or raw_input.get("query")
            or raw_input.get("url")
            or title
        ).strip()
        return name, {"pattern": pat[:200]}
    return name, {"path": first_path or title[:160]}


class AgyHarnessAgent(CliHarnessAgent):
    harness_id = "agy"

    def __init__(self, project_root: Path, state_dir: Path, **kwargs: Any) -> None:
        super().__init__(project_root, state_dir, **kwargs)
        self._client = AcpClient()

    def available_models(self) -> list[dict[str, str]]:
        if self._client.available_models:
            return [{"id": "", "name": "Default", "note": "Agy default"}, *self._client.available_models]
        return [{"id": "", "name": "Default", "note": "Agy account default"}]

    def slash_commands(self) -> list[dict[str, str]]:
        if self._client.available_commands:
            return list(self._client.available_commands)
        return default_slash_commands("agy")

    async def _ensure_client(self) -> AcpClient:
        if self._client.alive and self._client.session_id:
            return self._client
        binary = harness_binary("agy")
        if not binary:
            raise RuntimeError("Agy CLI is not installed on this server.")
        prepared = prepare_harness_exec(
            "agy",
            [binary, "acp"],
            project_root=self.root,
            auth_mode="account",
            auth_home=self._auth_home,
        )
        await self._client.start(prepared)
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
        await super().set_model(model)
        if self._client.alive and self._client.session_id and self.model:
            await self._client.set_model(self.model)

    async def _interrupt_backend(self) -> None:
        await self._client.cancel()

    async def disconnect(self) -> None:
        await super().disconnect()
        await self._client.close()
