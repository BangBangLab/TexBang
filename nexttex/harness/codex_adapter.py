"""CodeX CLI harness adapter (`codex exec --json` / `codex exec resume --json`).

Supports:
- Account login mode (`codex login --device-auth`, minimal `auth.json` staged in bwrap)
- Custom API Key + Base URL mode (ephemeral `config.toml` + `OPENAI_API_KEY`,
  bypassing host account credentials completely)
- Project-private Codex session persistence so multi-turn `codex exec resume`
  works without ever touching host `~/.codex/sessions`.
- Full translation of Codex `ThreadItem` events (`agent_message`, `reasoning`,
  `todo_list`/`plan`, `command_execution`, `file_change`, `web_search`,
  `image_view`, `mcp_tool_call`, `context_compaction`) into TexBang's exact
  frontend store event shapes (`input` for `summariseTool`, `TodoWrite` for
  `Plan`, `ms` for `tool_done`, `thinking`/`thinking_end`, `text_end`).
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import time
from typing import Any

from nexttex.harness.base import CliHarnessAgent
from nexttex.harness.registry import default_slash_commands, harness_binary
from nexttex.harness.sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec

log = logging.getLogger("nexttex.harness.codex")


def _toml_quote(value: str) -> str:
    return json.dumps(value)


def build_codex_api_config(*, base_url: str, model: str) -> bytes:
    """Build a minimal ephemeral `config.toml` for custom API Key / Base URL mode."""
    lines: list[str] = ['preferred_auth_method = "apikey"']
    if model:
        lines.append(f"model = {_toml_quote(model)}")
    if base_url:
        lines.extend([
            'model_provider = "texbang_custom"',
            "",
            "[model_providers.texbang_custom]",
            'name = "TexBang Custom"',
            f"base_url = {_toml_quote(base_url.rstrip('/'))}",
            'wire_api = "responses"',
            "requires_openai_auth = true",
        ])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _parse_plan_todos(item: dict[str, Any]) -> list[dict[str, str]]:
    """Convert Codex `todo_list` / `plan` item into TexBang `TodoWrite` todos."""
    items = item.get("items")
    if isinstance(items, list):
        todos: list[dict[str, str]] = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            text = str(entry.get("text") or entry.get("content") or "").strip()
            if not text:
                continue
            if entry.get("completed") is True or entry.get("status") == "completed":
                status = "completed"
            elif entry.get("status") in ("in_progress", "active"):
                status = "in_progress"
            else:
                status = "pending"
            todos.append({"content": text, "status": status})
        return todos
    # Markdown plan text fallback (Codex `plan` item).
    text = _extract_text(item)
    if text:
        todos = []
        for line in text.splitlines():
            clean = line.strip().lstrip("-*0123456789.) ").strip()
            if not clean:
                continue
            status = "pending"
            if clean.startswith("[x]") or clean.startswith("[X]"):
                status = "completed"
                clean = clean[3:].strip()
            elif clean.startswith("[ ]"):
                clean = clean[3:].strip()
            if clean:
                todos.append({"content": clean[:180], "status": status})
        return todos[:20]
    return []


class CodexHarnessAgent(CliHarnessAgent):
    harness_id = "codex"

    def __init__(self, project_root: Path, state_dir: Path, **kwargs: Any) -> None:
        super().__init__(project_root, state_dir, **kwargs)
        self._proc: asyncio.subprocess.Process | None = None
        self._prepared: PreparedHarnessExec | None = None

    def slash_commands(self) -> list[dict[str, str]]:
        return default_slash_commands("codex")

    def _on_credentials_changed(self) -> None:
        self._remote_session_id = ""

    def _sessions_dir(self) -> Path:
        path = self.state_dir / "harness-state" / "codex-sessions"
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    async def _execute_turn(self, prompt: str, context: str) -> None:
        binary = harness_binary("codex")
        if not binary:
            raise RuntimeError("CodeX CLI is not installed on this server.")

        if self._auth_mode == "api_key" and not (self._api_key or self._base_url):
            raise RuntimeError("Enter a CodeX API key or switch to account sign-in.")

        first_turn = not bool(self._remote_session_id)
        full_prompt = self._compose_prompt(prompt, context=context, include_system=first_turn)

        if self._remote_session_id:
            argv = [
                binary,
                "exec",
                "resume",
                self._remote_session_id,
                "--json",
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
            ]
            if self.model:
                argv.extend(["--model", self.model])
            argv.append("-")
        else:
            argv = [
                binary,
                "exec",
                "--json",
                "--cd",
                str(self.root),
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
            ]
            if self.model:
                argv.extend(["--model", self.model])
            argv.append("-")

        staging_files: dict[str, bytes] = {}
        env_overrides: dict[str, str] = {
            "CODEX_HOME": f"{SANDBOX_HOME}/.codex",
        }
        if self._auth_mode == "api_key":
            staging_files[".codex/config.toml"] = build_codex_api_config(
                base_url=self._base_url,
                model=self.model,
            )
            if self._api_key:
                env_overrides["OPENAI_API_KEY"] = self._api_key
                env_overrides["CODEX_API_KEY"] = self._api_key
                staging_files[".codex/auth.json"] = json.dumps(
                    {"OPENAI_API_KEY": self._api_key}
                ).encode("utf-8")

        prepared = prepare_harness_exec(
            "codex",
            argv,
            project_root=self.root,
            auth_mode=self._auth_mode,
            auth_home=self._auth_home,
            staging_files=staging_files,
            env_overrides=env_overrides,
            extra_rw_bindings={self._sessions_dir(): f"{SANDBOX_HOME}/.codex/sessions"},
        )
        self._prepared = prepared
        stderr_lines: list[str] = []
        sent_text_by_item: dict[str, str] = {}
        tool_starts: dict[str, float] = {}
        had_error = False

        try:
            proc = await asyncio.create_subprocess_exec(
                *prepared.argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=prepared.cwd,
                env=prepared.env,
                limit=16 * 1024 * 1024,
            )
            self._proc = proc
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

            proc.stdin.write(full_prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            async def drain_stderr() -> None:
                while True:
                    raw = await proc.stderr.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if line:
                        stderr_lines.append(line)
                        if len(stderr_lines) > 30:
                            del stderr_lines[:-30]

            stderr_task = asyncio.create_task(drain_stderr())
            try:
                while True:
                    raw = await proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    err_msg = await self._handle_event(event, sent_text_by_item, tool_starts)
                    if err_msg:
                        had_error = True
                        await self._emit({"type": "error", "message": err_msg})
            finally:
                await stderr_task

            code = await proc.wait()
            if code != 0 and not self._interrupted and not had_error:
                detail = " | ".join(stderr_lines[-4:]).strip()
                raise RuntimeError(detail or f"CodeX exited with code {code}.")
        finally:
            self._proc = None
            prepared.cleanup()
            self._prepared = None

    async def _handle_event(
        self,
        event: dict[str, Any],
        sent_text_by_item: dict[str, str],
        tool_starts: dict[str, float],
    ) -> str | None:
        etype = str(event.get("type") or "")
        if etype == "thread.started":
            tid = str(event.get("thread_id") or "").strip()
            if tid:
                self._remote_session_id = tid
            return None

        if etype == "turn.completed":
            usage = event.get("usage")
            if isinstance(usage, dict):
                self.usage["inputTokens"] = int(self.usage.get("inputTokens", 0)) + int(
                    usage.get("input_tokens") or 0
                )
                self.usage["outputTokens"] = int(self.usage.get("outputTokens", 0)) + int(
                    usage.get("output_tokens") or 0
                )
                self.usage["cacheReadTokens"] = int(self.usage.get("cacheReadTokens", 0)) + int(
                    usage.get("cached_input_tokens") or 0
                )
            return None

        if etype in ("turn.failed", "error"):
            err = event.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or "CodeX turn failed.")
            return str(event.get("message") or err or "CodeX turn failed.")

        if etype in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict):
                return None
            item_id = str(item.get("id") or "")
            raw_kind = str(item.get("type") or "")
            kind = _normalize_kind(raw_kind)

            if kind == "agent_message":
                text = _extract_text(item)
                prev = sent_text_by_item.get(item_id, "")
                if text and text.startswith(prev):
                    delta = text[len(prev):]
                    if delta:
                        sent_text_by_item[item_id] = text
                        await self._emit({"type": "text", "text": delta})
                elif text and text != prev:
                    sent_text_by_item[item_id] = text
                    await self._emit({"type": "text", "text": text})
                if etype == "item.completed":
                    await self._emit({"type": "text_end"})

            elif kind == "reasoning":
                if etype in ("item.started", "item.updated"):
                    await self._emit({"type": "thinking"})
                elif etype == "item.completed":
                    await self._emit({"type": "thinking_end"})

            elif kind in ("todo_list", "plan"):
                todos = _parse_plan_todos(item)
                if todos:
                    await self._emit({
                        "type": "tool_use",
                        "id": item_id,
                        "name": "TodoWrite",
                        "input": {"todos": todos},
                    })

            elif kind == "command_execution":
                cmd_text = str(item.get("command") or "").strip()
                if etype == "item.started":
                    tool_starts[item_id] = time.monotonic()
                    await self._emit({
                        "type": "tool_use",
                        "id": item_id,
                        "name": "Bash",
                        "input": {"command": cmd_text[:200]},
                    })
                elif etype == "item.completed":
                    duration_ms = item.get("duration_ms") or item.get("durationMs")
                    if duration_ms is None and item_id in tool_starts:
                        duration_ms = int((time.monotonic() - tool_starts.pop(item_id)) * 1000)
                    exit_code = item.get("exit_code")
                    if exit_code is None:
                        exit_code = item.get("exitCode")
                    await self._emit({
                        "type": "tool_done",
                        "id": item_id,
                        "name": "Bash",
                        "ms": int(duration_ms or 0),
                        "ok": exit_code in (None, 0),
                    })

            elif kind == "file_change":
                changes = item.get("changes")
                target_path = ""
                if isinstance(changes, list) and changes:
                    first = changes[0]
                    if isinstance(first, dict):
                        target_path = str(first.get("path") or "")
                if etype == "item.started":
                    tool_starts[item_id] = time.monotonic()
                    await self._emit({
                        "type": "tool_use",
                        "id": item_id,
                        "name": "Edit",
                        "input": {"file_path": target_path},
                    })
                elif etype == "item.completed":
                    elapsed = int((time.monotonic() - tool_starts.pop(item_id, time.monotonic())) * 1000)
                    await self._emit({
                        "type": "tool_done",
                        "id": item_id,
                        "name": "Edit",
                        "ms": elapsed,
                        "ok": str(item.get("status") or "completed") != "failed",
                    })

            elif kind == "web_search":
                query = str(item.get("query") or "").strip()
                if etype == "item.started":
                    tool_starts[item_id] = time.monotonic()
                    await self._emit({
                        "type": "tool_use",
                        "id": item_id,
                        "name": "WebSearch",
                        "input": {"pattern": query[:160]},
                    })
                elif etype == "item.completed":
                    elapsed = int((time.monotonic() - tool_starts.pop(item_id, time.monotonic())) * 1000)
                    await self._emit({
                        "type": "tool_done",
                        "id": item_id,
                        "name": "WebSearch",
                        "ms": elapsed,
                        "ok": True,
                    })

            elif kind == "image_view":
                img_path = str(item.get("path") or "").strip()
                if etype == "item.started":
                    tool_starts[item_id] = time.monotonic()
                    await self._emit({
                        "type": "tool_use",
                        "id": item_id,
                        "name": "Read",
                        "input": {"file_path": img_path},
                    })
                elif etype == "item.completed":
                    elapsed = int((time.monotonic() - tool_starts.pop(item_id, time.monotonic())) * 1000)
                    await self._emit({
                        "type": "tool_done",
                        "id": item_id,
                        "name": "Read",
                        "ms": elapsed,
                        "ok": True,
                    })

            elif kind in ("mcp_tool_call", "dynamic_tool_call"):
                tool_name = str(item.get("tool") or item.get("name") or "Tool")
                tool_args = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
                if etype == "item.started":
                    tool_starts[item_id] = time.monotonic()
                    await self._emit({
                        "type": "tool_use",
                        "id": item_id,
                        "name": tool_name,
                        "input": tool_args,
                    })
                elif etype == "item.completed":
                    duration_ms = item.get("duration_ms") or item.get("durationMs")
                    if duration_ms is None:
                        duration_ms = int((time.monotonic() - tool_starts.pop(item_id, time.monotonic())) * 1000)
                    ok = item.get("error") is None and item.get("success") is not False
                    await self._emit({
                        "type": "tool_done",
                        "id": item_id,
                        "name": tool_name,
                        "ms": int(duration_ms or 0),
                        "ok": bool(ok),
                    })

            elif kind == "context_compaction" and etype == "item.completed":
                await self._emit({"type": "compacted"})
        return None

    async def _interrupt_backend(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass


def _normalize_kind(raw: str) -> str:
    """Normalize both snake_case and camelCase Codex ThreadItem type names."""
    mapping = {
        "agentMessage": "agent_message",
        "commandExecution": "command_execution",
        "fileChange": "file_change",
        "webSearch": "web_search",
        "imageView": "image_view",
        "mcpToolCall": "mcp_tool_call",
        "dynamicToolCall": "dynamic_tool_call",
        "contextCompaction": "context_compaction",
        "todoList": "todo_list",
    }
    return mapping.get(raw, raw)


def _extract_text(item: dict[str, Any]) -> str:
    if isinstance(item.get("text"), str):
        return item["text"]
    content = item.get("content")
    if isinstance(content, list):
        parts = [
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("text")
        ]
        return "".join(parts)
    return ""
