"""Reusable Agent Client Protocol (ACP) JSON-RPC 2.0 stdio client.

Shared by ACP-native CLI harnesses (`agy acp` and `dsh --profile acp`). Speaks
NDJSON JSON-RPC 2.0 over stdin/stdout of a sandboxed subprocess, handles live
`session/update` notifications, auto-approves sandbox-confined permission
requests, and supports graceful `session/cancel` interruption.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
from typing import Any

from nexttex.harness.sandbox_exec import PreparedHarnessExec

log = logging.getLogger("nexttex.harness.acp")

PROTOCOL_VERSION = 1


class AcpError(RuntimeError):
    """Protocol or subprocess error from an ACP harness."""


class AcpClient:
    """Async NDJSON JSON-RPC 2.0 client for a sandboxed ACP stdio process."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._prepared: PreparedHarnessExec | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._stderr_lines: list[str] = []
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._on_update: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._write_lock = asyncio.Lock()
        self.session_id: str = ""
        self.capabilities: dict[str, Any] = {}
        self.available_models: list[dict[str, str]] = []
        self.available_commands: list[dict[str, str]] = []
        self.context_usage: dict[str, Any] = {}

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self, prepared: PreparedHarnessExec, *, init_timeout: float = 45.0) -> dict[str, Any]:
        """Launch the sandboxed ACP subprocess and perform `initialize`."""
        if self.alive:
            return self.capabilities
        self._prepared = prepared
        self._stderr_lines.clear()
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *prepared.argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=prepared.cwd,
                env=prepared.env,
                limit=16 * 1024 * 1024,
            )
        except Exception as exc:
            prepared.cleanup()
            self._prepared = None
            raise AcpError(f"Failed to start ACP process: {exc}") from exc

        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

        try:
            res = await self.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                    "clientInfo": {"name": "TexBang", "version": "1.0"},
                },
                timeout=init_timeout,
            )
        except Exception:
            await self.close()
            raise

        self.capabilities = res if isinstance(res, dict) else {}
        return self.capabilities

    async def ensure_session(
        self,
        cwd: str,
        *,
        resume_id: str = "",
        model: str = "",
        timeout: float = 45.0,
    ) -> str:
        """Create or resume an ACP session bound to `cwd`."""
        if self.session_id:
            return self.session_id

        if resume_id:
            caps = self.capabilities.get("agentCapabilities") or {}
            sess_caps = caps.get("sessionCapabilities") or caps.get("session_capabilities") or {}
            for method in ("session/resume", "session/load"):
                key = method.split("/", 1)[1]
                if key in sess_caps or caps.get("loadSession"):
                    try:
                        res = await self.request(
                            method,
                            {"sessionId": resume_id, "cwd": cwd, "mcpServers": []},
                            timeout=timeout,
                        )
                        sid = str((res or {}).get("sessionId") or resume_id)
                        if sid:
                            self.session_id = sid
                            break
                    except AcpError:
                        continue

        if not self.session_id:
            res = await self.request(
                "session/new",
                {"cwd": cwd, "mcpServers": []},
                timeout=timeout,
            )
            sid = str((res or {}).get("sessionId") or "")
            if not sid:
                raise AcpError("ACP server returned no sessionId from session/new.")
            self.session_id = sid
            self._capture_models(res)

        if model:
            await self.set_model(model)
        return self.session_id

    def _capture_models(self, res: dict[str, Any] | None) -> None:
        if not isinstance(res, dict):
            return
        models_block = res.get("models")
        if not isinstance(models_block, dict):
            return
        raw = models_block.get("availableModels")
        if not isinstance(raw, list):
            return
        parsed: list[dict[str, str]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("modelId") or entry.get("id") or "").strip()
            if not mid:
                continue
            name = str(entry.get("name") or mid).strip()
            note = str(entry.get("description") or "").strip()
            parsed.append({"id": mid, "name": name, "note": note})
        if parsed:
            self.available_models = parsed

    async def set_model(self, model: str) -> None:
        if not self.alive or not self.session_id or not model:
            return
        try:
            await self.request(
                "session/set_model",
                {"sessionId": self.session_id, "modelId": model},
                timeout=15.0,
            )
        except AcpError:
            # Optional capability: ignore when the ACP server uses config-defined models.
            pass

    async def prompt(
        self,
        text: str,
        *,
        on_update: Callable[[dict[str, Any]], Awaitable[None]],
        timeout: float = 900.0,
    ) -> dict[str, Any]:
        """Run one ACP turn via `session/prompt`, streaming `session/update` callbacks."""
        if not self.alive or not self.session_id:
            raise AcpError("ACP session is not active.")
        self._on_update = on_update
        try:
            return await self.request(
                "session/prompt",
                {
                    "sessionId": self.session_id,
                    "prompt": [{"type": "text", "text": text}],
                },
                timeout=timeout,
            )
        finally:
            self._on_update = None

    async def cancel(self) -> None:
        """Send `session/cancel` notification for the active session."""
        if not self.alive or not self.session_id:
            return
        try:
            await self._send_raw({
                "jsonrpc": "2.0",
                "method": "session/cancel",
                "params": {"sessionId": self.session_id},
            })
        except Exception:
            pass

    async def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        if not self.alive or self._proc is None or self._proc.stdin is None:
            raise AcpError(self._exit_detail("ACP process is not running."))
        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send_raw({
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params,
            })
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            raise AcpError(f"ACP request '{method}' timed out after {int(timeout)}s.") from exc
        except BaseException:
            self._pending.pop(req_id, None)
            raise

    async def _send_raw(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise AcpError("ACP stdin is closed.")
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                raw = await self._proc.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                await self._dispatch(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("ACP stdout reader error: %s", exc)
        finally:
            detail = self._exit_detail("ACP process closed unexpectedly.")
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(AcpError(detail))
            self._pending.clear()

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            while True:
                raw = await self._proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line:
                    self._stderr_lines.append(line)
                    if len(self._stderr_lines) > 40:
                        self._stderr_lines = self._stderr_lines[-40:]
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        # 1. Response to a client request
        if "id" in msg and "method" not in msg:
            req_id = msg.get("id")
            fut = self._pending.pop(req_id, None)  # type: ignore[arg-type]
            if fut is None or fut.done():
                return
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                message = err.get("message") if isinstance(err, dict) else str(err)
                fut.set_exception(AcpError(str(message or "ACP error")))
            else:
                result = msg.get("result")
                fut.set_result(result if isinstance(result, dict) else {})
            return

        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # 2. Server-to-client request (permission confirmation inside bwrap sandbox)
        if "id" in msg and method:
            req_id = msg["id"]
            if method == "session/request_permission":
                option_id = _pick_allow_option(params.get("options"))
                outcome: dict[str, Any]
                if option_id:
                    outcome = {"outcome": "selected", "optionId": option_id}
                else:
                    outcome = {"outcome": "cancelled"}
                await self._send_raw({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"outcome": outcome},
                })
            else:
                await self._send_raw({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not supported: {method}"},
                })
            return

        # 3. Server notification (`session/update`)
        if method == "session/update":
            self._capture_session_metadata(params)
            if self._on_update is not None:
                try:
                    await self._on_update(params)
                except Exception as exc:
                    log.debug("ACP update callback error: %s", exc)

    def _capture_session_metadata(self, params: dict[str, Any]) -> None:
        update = params.get("update") if isinstance(params.get("update"), dict) else params
        if not isinstance(update, dict):
            return
        kind = str(update.get("sessionUpdate") or update.get("type") or "")
        if kind == "available_commands_update":
            raw_cmds = update.get("availableCommands")
            if isinstance(raw_cmds, list):
                parsed: list[dict[str, str]] = []
                for entry in raw_cmds:
                    if not isinstance(entry, dict):
                        continue
                    cname = str(entry.get("name") or "").strip().lstrip("/")
                    if not cname:
                        continue
                    desc = str(entry.get("description") or "").strip()
                    if len(desc) > 140:
                        desc = desc[:137].rsplit(" ", 1)[0] + "\u2026"
                    parsed.append({
                        "name": f"harness:{cname}",
                        "said": cname,
                        "source": "harness",
                        "hint": desc,
                        "text": "",
                    })
                if parsed:
                    self.available_commands = parsed
        elif kind == "usage_update":
            used = update.get("used")
            size = update.get("size")
            if isinstance(used, (int, float)) and isinstance(size, (int, float)) and size > 0:
                self.context_usage = {
                    "used": int(used),
                    "size": int(size),
                    "percentage": round(min(100.0, max(0.0, (used / size) * 100.0)), 1),
                }

    def _exit_detail(self, fallback: str) -> str:
        tail = " | ".join(self._stderr_lines[-4:]).strip()
        if tail:
            return f"{fallback} ({tail[:320]})"
        return fallback

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        self.session_id = ""
        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
        self._reader_task = None
        self._stderr_task = None
        if proc is not None:
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (asyncio.TimeoutError, ProcessLookupError, OSError):
                    try:
                        proc.kill()
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
        prepared, self._prepared = self._prepared, None
        if prepared is not None:
            prepared.cleanup()


def _pick_allow_option(options: Any) -> str:
    if not isinstance(options, list):
        return ""
    preferred_kinds = ("allow_always", "allow_once", "allow")
    for want in preferred_kinds:
        for opt in options:
            if isinstance(opt, dict) and str(opt.get("kind") or "").lower() == want:
                oid = str(opt.get("optionId") or opt.get("id") or "")
                if oid:
                    return oid
    for opt in options:
        if isinstance(opt, dict):
            name = str(opt.get("name") or "").lower()
            if "allow" in name or "approve" in name:
                oid = str(opt.get("optionId") or opt.get("id") or "")
                if oid:
                    return oid
    return ""
