"""Per-user, per-project multi-window Coding Agent coordinator.

Tracks up to `MAX_WINDOWS_PER_PROJECT` (4) ordered agent windows per
`(user_scope, project_id)` across CLI harnesses (`codex`, `agy`, `claude`) and
native DSH WebUI (`dsh`), unifying:
- Opaque server-generated window identifiers (`w_<12 hex>`)
- Stable per-provider sequence numbers (`seq`) so duplicate harnesses stay
  distinguishable after drag-and-drop reordering
- Primary vs. isolated DSH WebUI slot assignment (`dsh_slot`)
- Combined per-user global process cap (`MAX_PROCESSES_PER_USER = 16`) across
  CLI sessions and DSH WebUI instances with LRU eviction
- Clean termination on window close, window switch, 24-hour idle reaping,
  access revocation, project deletion/relocation, and server shutdown
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import secrets
import time
from typing import Any, Callable

from fastapi import HTTPException

from nexttex.harness._locks import KeyedLockPool
from nexttex.harness.dsh_web import DshWebManager
from nexttex.harness.gui_session import ManagedGuiSession
from nexttex.harness.history import ConversationSlot, History
from nexttex.harness.pty_manager import (
    PtySessionManager,
    SAFE_WINDOW_ID_RE,
    validate_window_id,
)
from nexttex.harness.registry import CLI_HARNESSES

MAX_WINDOWS_PER_PROJECT = 4
MAX_PROCESSES_PER_USER = 16
WINDOW_ID_RE = SAFE_WINDOW_ID_RE


@dataclass
class AgentWindow:
    """Metadata for one Coding Agent tab inside a project's Chat pane."""

    id: str
    provider: str
    seq: int
    dsh_slot: str
    created_at: float
    gui_available: bool = False
    use_terminal: bool = False
    slot: ConversationSlot | None = None

    @property
    def surface(self) -> str:
        if self.provider == "dsh":
            return "web"
        return "gui" if self.gui_available and not self.use_terminal else "terminal"

    def to_dict(self, *, running: bool) -> dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "seq": self.seq,
            "dshSlot": self.dsh_slot,
            "running": running,
            "surface": self.surface,
            "guiAvailable": self.gui_available,
            "guiReason": "api_key_required" if not self.gui_available and self.provider in ("codex", "claude") else "",
            "createdAt": int(self.created_at * 1000),
        }


class AgentWindowRegistry:
    """Coordinates ordered multi-agent windows and combined per-user process caps."""

    def __init__(
        self,
        *,
        pty_sessions: PtySessionManager,
        dsh_web: DshWebManager,
        max_windows_per_project: int = MAX_WINDOWS_PER_PROJECT,
        max_processes_per_user: int = MAX_PROCESSES_PER_USER,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._pty = pty_sessions
        self._dsh = dsh_web
        self.max_windows_per_project = max(1, int(max_windows_per_project))
        self.max_processes_per_user = max(1, int(max_processes_per_user))
        self._clock = clock
        self._windows: dict[tuple[str, str], list[AgentWindow]] = {}
        self._provider_seq: dict[tuple[str, str, str], int] = {}
        self._locks: KeyedLockPool[tuple[str, str]] = KeyedLockPool()
        self._user_cap_locks: KeyedLockPool[str] = KeyedLockPool()

    def _next_seq(self, user_scope: str, project_id: str, provider: str) -> int:
        key = (user_scope, project_id, provider)
        seq = self._provider_seq.get(key, 0) + 1
        self._provider_seq[key] = seq
        return seq

    def _assign_dsh_slot(self, existing: list[AgentWindow], window_id: str, provider: str) -> str:
        if provider != "dsh":
            return ""
        primary_used = any(w.provider == "dsh" and w.dsh_slot == "" for w in existing)
        return window_id if primary_used else ""

    def _is_running(self, user_scope: str, project_id: str, win: AgentWindow) -> bool:
        if win.provider == "dsh":
            return self._dsh.get(user_scope, project_id, slot_id=win.dsh_slot) is not None
        return self._pty.get(user_scope, project_id, win.id) is not None

    def _serialize(self, user_scope: str, project_id: str, items: list[AgentWindow]) -> list[dict[str, Any]]:
        return [
            win.to_dict(running=self._is_running(user_scope, project_id, win))
            for win in items
        ]

    def _new_window_id(self) -> str:
        return f"w_{secrets.token_hex(6)}"

    def get_window(self, user_scope: str, project_id: str, window_id: str) -> AgentWindow | None:
        try:
            clean = validate_window_id(window_id)
        except ValueError:
            return None
        for win in self._windows.get((user_scope, project_id), ()):
            if win.id == clean:
                return win
        return None

    async def list_windows(
        self,
        user_scope: str,
        project_id: str,
        *,
        default_provider: str = "",
        ensure: bool = False,
        history: History | None = None,
        supports_gui: Callable[[str], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Return ordered windows for `(user_scope, project_id)`, optionally seeding the initial tab."""
        key = (user_scope, project_id)
        async with self._locks.hold(key):
            items = self._windows.get(key)
            if not items and ensure and default_provider in CLI_HARNESSES:
                wid = self._new_window_id()
                win = AgentWindow(
                    id=wid,
                    provider=default_provider,
                    seq=self._next_seq(user_scope, project_id, default_provider),
                    dsh_slot=self._assign_dsh_slot([], wid, default_provider),
                    created_at=self._clock(),
                )
                if history and default_provider != "dsh":
                    await asyncio.to_thread(history.recover, set())
                    recent = await asyncio.to_thread(history.list, provider=default_provider, limit=1)
                    if recent and (chat := await asyncio.to_thread(history.load, recent[0]["id"])):
                        win.slot = ConversationSlot(chat)
                items = [win]
                self._windows[key] = items
            if supports_gui:
                for win in items or ():
                    available = supports_gui(win.provider)
                    if available != win.gui_available:
                        await self._pty.stop_window(user_scope, project_id, win.id)
                        win.gui_available = available
                        win.use_terminal = False
            return self._serialize(user_scope, project_id, list(items or ()))

    async def history_page(
        self, user_scope: str, project_id: str, history: History, *, offset: int, search: str,
    ) -> dict[str, Any]:
        key = (user_scope, project_id)
        async with self._locks.hold(key):
            live = {win.slot.current.id: win.id for win in self._windows.get(key, ()) if win.slot}
            await asyncio.to_thread(history.recover, set(live))
            rows = await asyncio.to_thread(history.list, offset=offset, search=search, limit=41)
            return {
                "conversations": [{**row, "windowId": live.get(row["id"])} for row in rows[:40]],
                "more": len(rows) > 40,
            }

    async def create_window(
        self,
        user_scope: str,
        project_id: str,
        *,
        provider: str,
        gui_available: bool = False,
        history: History | None = None,
        conversation_id: str = "",
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Add a new agent window to `(user_scope, project_id)`, enforcing the 4-window cap."""
        clean_provider = (provider or "").strip()
        if clean_provider not in CLI_HARNESSES:
            raise HTTPException(400, f"Unsupported coding agent: {clean_provider or 'none'}")

        key = (user_scope, project_id)
        async with self._locks.hold(key):
            items = self._windows.setdefault(key, [])
            slot = None
            if conversation_id:
                for existing in items:
                    if (existing.slot and existing.slot.current.id == conversation_id
                            and existing.provider == clean_provider):
                        windows = self._serialize(user_scope, project_id, list(items))
                        return next(w for w in windows if w["id"] == existing.id), windows
                chat = await asyncio.to_thread(history.load, conversation_id) if history else None
                if not chat or chat.provider != clean_provider or not chat.title:
                    raise HTTPException(404, "Conversation not found.")
                slot = ConversationSlot(chat)
            if len(items) >= self.max_windows_per_project:
                raise HTTPException(
                    409,
                    f"At most {self.max_windows_per_project} coding agents can run per project.",
                )
            wid = self._new_window_id()
            win = AgentWindow(
                id=wid,
                provider=clean_provider,
                slot=slot,
                gui_available=gui_available,
                seq=self._next_seq(user_scope, project_id, clean_provider),
                dsh_slot=self._assign_dsh_slot(items, wid, clean_provider),
                created_at=self._clock(),
            )
            items.append(win)
            serialized = self._serialize(user_scope, project_id, list(items))
            created = next(item for item in serialized if item["id"] == wid)
            return created, serialized

    async def replace_window(
        self,
        user_scope: str,
        project_id: str,
        window_id: str,
        *,
        provider: str,
        gui_available: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Switch one window's provider in place, terminating only that window's prior process."""
        try:
            clean_wid = validate_window_id(window_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        clean_provider = (provider or "").strip()
        if clean_provider not in CLI_HARNESSES:
            raise HTTPException(400, f"Unsupported coding agent: {clean_provider or 'none'}")

        key = (user_scope, project_id)
        async with self._locks.hold(key):
            items = self._windows.get(key)
            if not items:
                raise HTTPException(404, "Agent window not found.")
            target = next((w for w in items if w.id == clean_wid), None)
            if target is None:
                raise HTTPException(404, "Agent window not found.")

            old_provider = target.provider
            if old_provider != clean_provider or gui_available != target.gui_available:
                target.use_terminal = False
            target.gui_available = gui_available
            old_slot = target.dsh_slot

            if old_provider == "dsh":
                await self._dsh.stop_slot(user_scope, project_id, slot_id=old_slot)
            else:
                await self._pty.stop_window(user_scope, project_id, clean_wid)

            others = [w for w in items if w.id != clean_wid]
            if clean_provider != old_provider:
                target.slot = None
                target.provider = clean_provider
                target.seq = self._next_seq(user_scope, project_id, clean_provider)
                target.dsh_slot = self._assign_dsh_slot(others, clean_wid, clean_provider)
            else:
                target.dsh_slot = (
                    old_slot
                    if clean_provider == "dsh"
                    else ""
                )
            target.created_at = self._clock()
            serialized = self._serialize(user_scope, project_id, list(items))
            updated = next(item for item in serialized if item["id"] == clean_wid)
            return updated, serialized

    async def set_surface(
        self, user_scope: str, project_id: str, window_id: str, surface: str,
        *, supports_gui: Callable[[str], bool],
    ) -> dict[str, Any]:
        """An explicit switch retires only this window, including its other clients."""
        async with self._locks.hold((user_scope, project_id)):
            win = self.get_window(user_scope, project_id, window_id)
            if win is None:
                raise HTTPException(404, "Agent window not found.")
            available = supports_gui(win.provider)
            if surface not in ("gui", "terminal") or win.provider == "dsh":
                raise HTTPException(400, "Unsupported agent interface.")
            if surface == "gui" and not available:
                raise HTTPException(409, "Select API key authentication to use graphical chat.")
            if surface != win.surface:
                agent = self._pty.get(user_scope, project_id, win.id)
                if isinstance(agent, ManagedGuiSession) and (
                    agent.protocol.busy or agent.protocol.switching or agent.transcript.pending
                ):
                    raise HTTPException(409, "Finish or stop the current turn before switching views.")
                await self._pty.stop_window(user_scope, project_id, win.id)
            win.gui_available = available
            win.use_terminal = surface == "terminal"
            return win.to_dict(running=self._is_running(user_scope, project_id, win))

    async def reorder_windows(
        self,
        user_scope: str,
        project_id: str,
        order: list[str],
    ) -> list[dict[str, Any]]:
        """Persist a drag-and-drop permutation of the project's agent windows."""
        if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
            raise HTTPException(400, "Order must be a list of window ids.")
        try:
            cleaned = [validate_window_id(wid) for wid in order]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        key = (user_scope, project_id)
        async with self._locks.hold(key):
            items = self._windows.get(key) or []
            by_id = {w.id: w for w in items}
            if len(cleaned) != len(items) or set(cleaned) != set(by_id):
                raise HTTPException(400, "Order must match the currently open agent windows.")
            reordered = [by_id[wid] for wid in cleaned]
            self._windows[key] = reordered
            return self._serialize(user_scope, project_id, list(reordered))

    async def restart_window(
        self,
        user_scope: str,
        project_id: str,
        window_id: str,
    ) -> dict[str, Any]:
        """Terminate one window's backend process so its next attach/load spawns fresh."""
        try:
            clean_wid = validate_window_id(window_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        key = (user_scope, project_id)
        async with self._locks.hold(key):
            items = self._windows.get(key) or []
            target = next((w for w in items if w.id == clean_wid), None)
            if target is None:
                raise HTTPException(404, "Agent window not found.")
            if target.provider == "dsh":
                await self._dsh.restart(user_scope, project_id, slot_id=target.dsh_slot)
            else:
                await self._pty.restart(user_scope, project_id, clean_wid)
            return target.to_dict(running=False)

    async def close_window(
        self,
        user_scope: str,
        project_id: str,
        window_id: str,
    ) -> list[dict[str, Any]]:
        """Close one window (only when >1 exist) and immediately kill its backend process tree."""
        try:
            clean_wid = validate_window_id(window_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        key = (user_scope, project_id)
        async with self._locks.hold(key):
            items = self._windows.get(key) or []
            target = next((w for w in items if w.id == clean_wid), None)
            if target is None:
                raise HTTPException(404, "Agent window not found.")
            if len(items) <= 1:
                raise HTTPException(400, "Cannot close the only remaining coding agent window.")

            if target.provider == "dsh":
                await self._dsh.stop_slot(user_scope, project_id, slot_id=target.dsh_slot)
            else:
                await self._pty.stop_window(user_scope, project_id, clean_wid)

            remaining = [w for w in items if w.id != clean_wid]
            self._windows[key] = remaining
            return self._serialize(user_scope, project_id, list(remaining))

    @asynccontextmanager
    async def process_slot(
        self,
        user_scope: str,
        *,
        incoming_project_id: str,
        incoming_window_id: str = "",
        incoming_dsh_slot: str | None = None,
    ):
        """Ensure total active CLI + DSH processes for `user_scope` stay within `max_processes_per_user`.

        Evicts the least-recently-active process across both managers (preferring
        other projects first) before a new process spawns.
        """
        async with self._user_cap_locks.hold(user_scope):
            # Reattaching does not need an extra slot. Reserve a new slot
            # through spawn so simultaneous GUI, terminal and DSH opens cannot
            # all observe the same remaining capacity.
            existing = (
                self._dsh.get(user_scope, incoming_project_id, slot_id=incoming_dsh_slot)
                if incoming_dsh_slot is not None
                else self._pty.get(user_scope, incoming_project_id, incoming_window_id)
            )
            while not existing and (
                self._pty.active_count(user_scope) + self._dsh.active_count(user_scope)
                >= self.max_processes_per_user
            ):
                exclude_pty = (
                    {(user_scope, incoming_project_id, incoming_window_id)}
                    if incoming_window_id
                    else set()
                )
                exclude_dsh = set()
                if incoming_dsh_slot is not None:
                    dsh_key = (
                        (user_scope, incoming_project_id, incoming_dsh_slot)
                        if incoming_dsh_slot
                        else (user_scope, incoming_project_id)
                    )
                    exclude_dsh.add(dsh_key)

                # Prefer evicting idle processes from other projects first.
                pty_cand = self._pty.oldest_idle_for_user(
                    user_scope, exclude_project_id=incoming_project_id, exclude_keys=exclude_pty
                )
                dsh_cand = self._dsh.oldest_idle_for_user(
                    user_scope, exclude_project_id=incoming_project_id, exclude_keys=exclude_dsh
                )
                if pty_cand is None and dsh_cand is None:
                    pty_cand = self._pty.oldest_idle_for_user(
                        user_scope, exclude_keys=exclude_pty
                    )
                    dsh_cand = self._dsh.oldest_idle_for_user(
                        user_scope, exclude_keys=exclude_dsh
                    )
                if pty_cand is None and dsh_cand is None:
                    break

                if pty_cand is not None and (
                    dsh_cand is None or pty_cand.last_active <= dsh_cand.last_active
                ):
                    await self._pty.stop_window(
                        pty_cand.user_scope, pty_cand.project_id, pty_cand.window_id
                    )
                elif dsh_cand is not None:
                    await self._dsh.stop_slot(
                        dsh_cand.user_scope, dsh_cand.project_id, slot_id=dsh_cand.slot_id
                    )

            yield

    async def enforce_user_process_cap(self, user_scope: str, **incoming: Any) -> None:
        """Evict without spawning for callers that only reserve space."""
        async with self.process_slot(user_scope, **incoming):
            pass

    @asynccontextmanager
    async def retire_provider(
        self, user_scope: str, provider: str, *, gui_available: bool | None = None,
    ):
        """Prevent a new spawn while rotating one provider's credentials."""
        async with self._user_cap_locks.hold(user_scope):
            if provider == "dsh":
                await self._dsh.stop_user(user_scope)
            else:
                for owner, project_id in list(self._windows):
                    if owner != user_scope:
                        continue
                    async with self._locks.hold((owner, project_id)):
                        for win in self._windows.get((owner, project_id), ()):
                            if win.provider == provider:
                                await self._pty.stop_window(owner, project_id, win.id)
                                if gui_available is not None and gui_available != win.gui_available:
                                    win.gui_available = gui_available
                                    win.use_terminal = False
            yield

    async def stop_project(self, project_id: str, *, user_scope: str | None = None) -> int:
        """Stop all CLI sessions and DSH slots for `project_id` and clear matching window entries."""
        pty_stopped = await self._pty.stop_project(project_id, user_scope=user_scope)
        dsh_stopped = await self._dsh.stop_project(project_id, user_scope=user_scope)
        keys = [
            k for k in list(self._windows)
            if k[1] == project_id and (user_scope is None or k[0] == user_scope)
        ]
        for k in keys:
            self._windows.pop(k, None)
        seq_keys = [
            k for k in list(self._provider_seq)
            if k[1] == project_id and (user_scope is None or k[0] == user_scope)
        ]
        for k in seq_keys:
            self._provider_seq.pop(k, None)
        return pty_stopped + dsh_stopped

    async def stop_user(self, user_scope: str) -> int:
        """Stop all CLI sessions and DSH slots for `user_scope` and clear all their window entries."""
        pty_stopped = await self._pty.stop_user(user_scope)
        dsh_stopped = await self._dsh.stop_user(user_scope)
        for k in [k for k in list(self._windows) if k[0] == user_scope]:
            self._windows.pop(k, None)
        for k in [k for k in list(self._provider_seq) if k[0] == user_scope]:
            self._provider_seq.pop(k, None)
        return pty_stopped + dsh_stopped

    async def reap_idle(self) -> int:
        """Reap idle CLI and DSH WebUI processes (>= 24h) and prune idle-expired windows."""
        expired_pty = await self._pty.reap_idle()
        expired_dsh, total_dsh = await self._dsh.reap_idle_keys()

        # Prune windows whose processes hit the 24-hour idle limit so reloading
        # later does not silently respawn expired background agents.
        for user_scope, project_id, window_id in expired_pty:
            key = (user_scope, project_id)
            async with self._locks.hold(key):
                items = self._windows.get(key)
                if items:
                    remaining = [w for w in items if w.id != window_id]
                    if remaining:
                        self._windows[key] = remaining
                    else:
                        self._windows.pop(key, None)

        for dsh_key in expired_dsh:
            user_scope = dsh_key[0]
            project_id = dsh_key[1]
            slot_id = dsh_key[2] if len(dsh_key) == 3 else ""
            key = (user_scope, project_id)
            async with self._locks.hold(key):
                items = self._windows.get(key)
                if items:
                    remaining = [
                        w
                        for w in items
                        if not (w.provider == "dsh" and w.dsh_slot == slot_id)
                    ]
                    if remaining:
                        self._windows[key] = remaining
                    else:
                        self._windows.pop(key, None)

        return len(expired_pty) + total_dsh

    async def shutdown(self) -> None:
        """Terminate all managed CLI and DSH processes and clear registry on server exit."""
        await asyncio.gather(
            self._pty.shutdown(),
            self._dsh.shutdown(),
            return_exceptions=True,
        )
        self._windows.clear()
        self._provider_seq.clear()
