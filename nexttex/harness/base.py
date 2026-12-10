"""Shared base class for sandboxed external CLI coding harnesses (`codex`, `agy`, `dsh`).

Satisfies the exact NextTex agent protocol consumed by `ProjectSession` and
`AgentRuntimeManager`, plus automatic project-folder diff capture so edits made
by any external CLI harness immediately sync into live CRDT collaborative
editors, record version history, trigger LaTeX compilation, and surface one-click
Undo cards in the chat panel.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import logging
import os
from pathlib import Path
import secrets
import time
from typing import Any

from nexttex.harness.registry import harness_spec
from nexttex.lines import first_changed_line
from nexttex.project import is_control_path

log = logging.getLogger("nexttex.harness")

MAX_SNAPSHOT_BYTES = 512 * 1024
SKIP_DIRS = frozenset({
    ".git",
    "build",
    "out",
    "node_modules",
    ".venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
})
SKIP_EXTENSIONS = frozenset({
    ".aux",
    ".bbl",
    ".bcf",
    ".blg",
    ".dvi",
    ".fdb_latexmk",
    ".fls",
    ".idx",
    ".ilg",
    ".ind",
    ".lof",
    ".log",
    ".lot",
    ".nav",
    ".out",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".snm",
    ".synctex",
    ".gz",
    ".toc",
    ".xdv",
    ".zip",
    ".tar",
})

HARNESS_GUIDANCE = (
    "You are a LaTeX writing and engineering assistant working inside a TexBang project. "
    "You are confined to this project folder. Read files before editing them, make minimal "
    "focused changes, preserve the author's voice, and avoid inventing unverified citations."
)


def _snapshot_project_text(root: Path) -> dict[str, tuple[int, int, str]]:
    """Capture `{rel_posix: (mtime_ns, size, text)}` for editable UTF-8 files in `root`."""
    out: dict[str, tuple[int, int, str]] = {}
    resolved_root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".nexttex")
        ]
        for fname in filenames:
            path = Path(dirpath) / fname
            if path.is_symlink():
                continue
            try:
                rel = path.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            if is_control_path(rel):
                continue
            if path.suffix.lower() in SKIP_EXTENSIONS:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_size > MAX_SNAPSHOT_BYTES:
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            out[rel] = (st.st_mtime_ns, st.st_size, text)
    return out


class CliHarnessAgent:
    """Common runtime loop for external CLI coding agent harnesses."""

    harness_id: str = ""
    mode: str = "auto"
    auto: bool = True

    def __init__(
        self,
        project_root: Path,
        state_dir: Path,
        *,
        api_key: str = "",
        base_url: str = "",
        model: str | None = None,
        auth_mode: str = "",
        auth_home: Path | None = None,
        context_prompt: Callable[[], str] | None = None,
        editor_state: Callable[[], dict] | None = None,
        diagnostics: Callable[[], list] | None = None,
        apply_edit: Callable[..., Any] | None = None,
        on_edit: Callable[..., Any] | None = None,
        reveal: Callable[..., Any] | None = None,
        **_unused: Any,
    ) -> None:
        spec = harness_spec(self.harness_id)
        self.root = Path(project_root).resolve()
        self.state_dir = Path(state_dir).resolve()
        self._api_key = (api_key or "").strip()
        self._base_url = (base_url or "").strip()
        self.model: str = (model or "").strip()
        self._auth_mode = self._normalize_auth_mode(auth_mode)
        self._auth_home = Path(auth_home).resolve() if auth_home is not None else None
        self._context_prompt = context_prompt
        self._editor_state = editor_state
        self._diagnostics = diagnostics
        self._apply_edit = apply_edit
        self._on_edit = on_edit
        self._reveal = reveal
        self.conversation_record: Callable[[], Path | None] | None = None

        self._events: asyncio.Queue | None = None
        self._task: asyncio.Task | None = None
        self._busy = False
        self._interrupted = False
        self._last_activity = time.monotonic()
        self._current_why = ""
        self._remote_session_id = ""
        self.usage: dict[str, Any] = {
            "turns": 0,
            "costUsd": 0.0,
            "inputTokens": 0,
            "outputTokens": 0,
            "cacheReadTokens": 0,
            "durationMs": 0,
            "model": self.model or spec.name,
        }

    def _normalize_auth_mode(self, raw_mode: str) -> str:
        spec = harness_spec(self.harness_id)
        if not spec.supports_account:
            return "api_key"
        if not spec.supports_api_key:
            return "account"
        clean = (raw_mode or "").strip().lower()
        if clean in ("account", "api_key"):
            return clean
        if self._api_key or self._base_url:
            return "api_key"
        return "account"

    def set_turn_credentials(
        self,
        *,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        auth_mode: str = "",
        auth_home: Path | None = None,
    ) -> None:
        new_key = (api_key or "").strip()
        new_base = (base_url or "").strip()
        new_model = (model or "").strip()
        old = (self._api_key, self._base_url, self.model, self._auth_mode, self._auth_home)
        self._api_key = new_key
        self._base_url = new_base
        if new_model or not self.model:
            self.model = new_model
        self._auth_mode = self._normalize_auth_mode(auth_mode)
        if auth_home is not None:
            self._auth_home = Path(auth_home).resolve()
        if (self._api_key, self._base_url, self.model, self._auth_mode, self._auth_home) != old:
            self._on_credentials_changed()

    def _on_credentials_changed(self) -> None:
        """Hook for subclasses holding long-lived processes to reconnect on credential change."""

    def _queue(self) -> asyncio.Queue:
        if self._events is None:
            self._events = asyncio.Queue()
        return self._events

    async def _emit(self, event: dict[str, Any]) -> None:
        self._last_activity = time.monotonic()
        await self._queue().put(event)

    async def events(self) -> AsyncIterator[dict]:
        queue = self._queue()
        while True:
            yield await queue.get()

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def idle_seconds(self) -> float:
        if self._busy:
            return 0.0
        return max(0.0, time.monotonic() - self._last_activity)

    def current_why(self) -> str:
        return self._current_why

    @property
    def pending_cards(self) -> list[dict]:
        return []

    def resolve_permission(self, request_id: str, decision: str) -> bool:
        return False

    async def set_model(self, model: str | None) -> None:
        self.model = (model or "").strip()
        self.usage["model"] = self.model or harness_spec(self.harness_id).name

    def conversation_state(self) -> dict[str, Any]:
        return {
            "provider": self.harness_id,
            "sessionId": self._remote_session_id,
            "model": self.model,
        }

    async def restore_conversation(self, meta: dict[str, Any]) -> None:
        if not isinstance(meta, dict):
            return
        if meta.get("provider") not in (None, "", self.harness_id):
            return
        sid = str(meta.get("sessionId") or "").strip()
        if sid:
            self._remote_session_id = sid

    def _compose_prompt(self, prompt: str, *, context: str = "", include_system: bool = True) -> str:
        sections: list[str] = []
        if include_system:
            sections.append(HARNESS_GUIDANCE)
            if callable(self._context_prompt):
                try:
                    ctx_text = (self._context_prompt() or "").strip()
                    if ctx_text:
                        sections.append(ctx_text)
                except Exception:
                    pass
        if callable(self._editor_state):
            try:
                ed = self._editor_state() or {}
                active_file = str(ed.get("file") or "").strip()
                line = ed.get("line")
                if active_file:
                    loc = f"{active_file}:{line}" if isinstance(line, int) else active_file
                    sections.append(f"Open editor file: {loc}")
            except Exception:
                pass
        if callable(self._diagnostics):
            try:
                diags = self._diagnostics() or []
                errors = [d for d in diags if isinstance(d, dict) and d.get("severity") == "error"][:8]
                if errors:
                    lines = [
                        f"- {d.get('file', '?')}:{d.get('line', '?')}: {d.get('message', '')}"
                        for d in errors
                    ]
                    sections.append("Current LaTeX errors:\n" + "\n".join(lines))
            except Exception:
                pass
        if context.strip():
            sections.append(context.strip())
        sections.append(prompt.strip())
        return "\n\n".join(s for s in sections if s)

    async def ask(self, prompt: str, *, context: str = "") -> None:
        if self._busy:
            raise RuntimeError("a turn is already running")
        self._busy = True
        self._interrupted = False
        self._current_why = prompt.strip()[:120]
        self._last_activity = time.monotonic()
        await self._emit({"type": "turn_start", "prompt": prompt})
        self._task = asyncio.create_task(self._run_turn_wrapper(prompt, context))

    async def _run_turn_wrapper(self, prompt: str, context: str) -> None:
        started = time.monotonic()
        before_snap = await asyncio.to_thread(_snapshot_project_text, self.root)
        subtype = "success"
        try:
            await self._execute_turn(prompt, context)
            if self._interrupted:
                subtype = "interrupted"
        except asyncio.CancelledError:
            subtype = "interrupted"
        except Exception as exc:
            if self._interrupted:
                subtype = "interrupted"
            else:
                subtype = "error"
                await self._emit({"type": "error", "message": str(exc) or "Harness turn failed."})
        finally:
            try:
                await self._reconcile_project_edits(before_snap)
            except Exception:
                log.debug("Failed reconciling harness edits", exc_info=True)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.usage["turns"] = int(self.usage.get("turns", 0)) + 1
            self.usage["durationMs"] = int(self.usage.get("durationMs", 0)) + elapsed_ms
            self.usage["model"] = self.model or harness_spec(self.harness_id).name
            self._busy = False
            self._current_why = ""
            self._last_activity = time.monotonic()
            await self._emit({"type": "usage", "usage": dict(self.usage)})
            await self._emit({"type": "done", "subtype": subtype})

    async def _reconcile_project_edits(self, before_snap: dict[str, tuple[int, int, str]]) -> None:
        after_snap = await asyncio.to_thread(_snapshot_project_text, self.root)
        for rel, (_mtime, _size, after_text) in sorted(after_snap.items()):
            prev = before_snap.get(rel)
            before_text = prev[2] if prev is not None else ""
            if after_text == before_text:
                continue
            abs_path = self.root / rel
            line = first_changed_line(before_text, after_text)
            edit_id = f"ed_{secrets.token_hex(6)}"
            if callable(self._apply_edit):
                try:
                    res = self._apply_edit(abs_path, after_text, why=self._current_why)
                    if asyncio.iscoroutine(res):
                        await res
                except TypeError:
                    try:
                        res = self._apply_edit(abs_path, after_text)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:
                        pass
                except Exception:
                    pass
            elif callable(self._on_edit):
                try:
                    res = self._on_edit(abs_path, before_text, after_text)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    pass
            await self._emit({
                "type": "edit",
                "id": edit_id,
                "path": rel,
                "before": before_text,
                "after": after_text,
                "line": line,
            })

    async def _execute_turn(self, prompt: str, context: str) -> None:
        raise NotImplementedError

    async def _interrupt_backend(self) -> None:
        """Override in subclasses to stop the active CLI subprocess or ACP turn."""

    async def interrupt(self) -> None:
        self._interrupted = True
        await self._interrupt_backend()
        task = self._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        elif not self._busy:
            await self._emit({"type": "done", "subtype": "interrupted"})

    async def reset(self) -> None:
        await self.disconnect()
        self._remote_session_id = ""
        self.usage = {
            "turns": 0,
            "costUsd": 0.0,
            "inputTokens": 0,
            "outputTokens": 0,
            "cacheReadTokens": 0,
            "durationMs": 0,
            "model": self.model or harness_spec(self.harness_id).name,
        }

    async def disconnect(self) -> None:
        if self._busy:
            await self.interrupt()
