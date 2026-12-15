"""Central revocation hub for active streams, WebSockets, and per-user harness processes.

When a user is removed from a project, downgraded to `viewer`, disabled by an
administrator, signs out / rotates passwords, or when an agent token is revoked,
callers invoke `await revoke_principal(...)`. That immediately tears down or
downgrades live connections without waiting for the next HTTP request:

- CRDT SyncHub WebSockets (`session.sync.disconnect_actor` / `update_actor_readonly`)
- EventSource SSE streams registered by `/events` and `/web-preview/events`
- Interactive CLI PTY WebSockets and harness login WebSockets
- DSH WebUI reverse-proxy WebSockets
- Sandboxed DSH WebUI background processes via `rt.DSH_WEB`
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterator, Literal

from server import runtime as rt
from server.events import force_push_sentinel

CloseCallback = Callable[[], Any | Awaitable[Any]]
StopDshPolicy = bool | Literal["auto", "always", "never"]


@dataclass(eq=False)
class _Handle:
    actor_id: str
    project_id: str | None
    session_id: str | None
    write_only: bool
    close_cb: CloseCallback


_HANDLES: set[_Handle] = set()


def register_handle(
    actor_id: str,
    *,
    project_id: str | None,
    session_id: str | None = None,
    write_only: bool = False,
    close_cb: CloseCallback,
) -> Callable[[], None]:
    """Register an active stream/socket handle and return an idempotent unregister callback."""
    handle = _Handle(
        actor_id=str(actor_id),
        project_id=project_id,
        session_id=session_id,
        write_only=write_only,
        close_cb=close_cb,
    )
    _HANDLES.add(handle)

    def _unregister() -> None:
        _HANDLES.discard(handle)

    return _unregister


@contextmanager
def registered_revocation(
    principal: Any,
    *,
    project_id: str | None,
    close_cb: CloseCallback,
    write_only: bool = False,
) -> Iterator[None]:
    """Context manager registering `close_cb` for `principal` and unregistering on exit."""
    if principal is None:
        yield
        return
    unregister = register_handle(
        principal.id,
        project_id=project_id,
        session_id=getattr(principal, "session_id", None),
        write_only=write_only,
        close_cb=close_cb,
    )
    try:
        yield
    finally:
        unregister()


def close_ws_on_revoke(websocket: Any, *tasks: asyncio.Task) -> CloseCallback:
    """Build a revocation callback that cancels `tasks` and closes `websocket` with 1008."""
    async def _revoke() -> None:
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            await websocket.close(code=1008)
        except Exception:
            pass

    return _revoke


def _matches_session(
    handle_session_id: str | None,
    *,
    only_session_id: str | None,
    keep_session_id: str | None,
) -> bool:
    if only_session_id is not None:
        return handle_session_id == only_session_id
    if keep_session_id is not None:
        return handle_session_id != keep_session_id
    return True


async def _invoke_close(cb: CloseCallback) -> None:
    try:
        res = cb()
        if inspect.isawaitable(res):
            await res
    except Exception:
        pass


async def revoke_principal(
    actor_id: str,
    *,
    project_id: str | None = None,
    downgrade_to_readonly: bool = False,
    only_session_id: str | None = None,
    keep_session_id: str | None = None,
    stop_dsh: StopDshPolicy = "auto",
) -> int:
    """Disconnect or downgrade all live connections and harness processes for `actor_id`.

    - `project_id=None` applies across every project and global login streams.
    - `downgrade_to_readonly=True` keeps read-only SyncHub and SSE streams open
      (flipping SyncHub connections to `read_only=True`), while closing all
      write-capable handles (CLI PTY WS, DSH WebUI WS) and stopping DSH WebUI.
    - `only_session_id` targets only handles belonging to that specific session.
    - `keep_session_id` preserves handles belonging to that specific session.
    - `stop_dsh`: `"auto"` (or `True`) stops DSH for `project_id`, or for the
      whole user when not session-scoped; `"always"` stops DSH even when
      session-scoped; `"never"` (or `False`) skips DSH process teardown.
    """
    target_actor = str(actor_id or "")
    if not target_actor:
        return 0

    affected = 0

    # 1. CRDT SyncHub WebSockets.
    sessions = (
        [rt.SESSIONS[project_id]]
        if project_id is not None and project_id in rt.SESSIONS
        else ([] if project_id is not None else list(rt.SESSIONS.values()))
    )
    for session in sessions:
        if downgrade_to_readonly:
            affected += session.sync.update_actor_readonly(target_actor, True)
        else:
            affected += session.sync.disconnect_actor(
                target_actor,
                only_session_id=only_session_id,
                keep_session_id=keep_session_id,
            )

    # 2. Registered SSE, PTY, and DSH WebUI WebSocket handles.
    matching: list[_Handle] = []
    for handle in list(_HANDLES):
        if handle.actor_id != target_actor:
            continue
        if project_id is not None and handle.project_id != project_id:
            continue
        if downgrade_to_readonly and not handle.write_only:
            continue
        if not _matches_session(
            handle.session_id,
            only_session_id=only_session_id,
            keep_session_id=keep_session_id,
        ):
            continue
        matching.append(handle)

    if matching:
        for handle in matching:
            _HANDLES.discard(handle)
        await asyncio.gather(
            *(_invoke_close(handle.close_cb) for handle in matching),
            return_exceptions=True,
        )
        affected += len(matching)

    # 3. Sandboxed background coding agent processes (CLI PTY + DSH WebUI) owned by this user.
    policy = "never" if stop_dsh is False else ("auto" if stop_dsh is True else stop_dsh)
    if policy != "never" and not target_actor.startswith("agt:"):
        if project_id is not None:
            affected += await rt.AGENT_WINDOWS.stop_project(project_id, user_scope=target_actor)
        elif policy == "always" or (keep_session_id is None and only_session_id is None):
            affected += await rt.AGENT_WINDOWS.stop_user(target_actor)

    return affected


def active_handle_count(actor_id: str | None = None) -> int:
    """Count registered active handles (useful for diagnostics and tests)."""
    if actor_id is None:
        return len(_HANDLES)
    return sum(1 for h in _HANDLES if h.actor_id == actor_id)
