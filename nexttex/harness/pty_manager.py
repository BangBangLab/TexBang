"""Persistent background harness sessions for interactive terminals and graphical clients.

Unlike ephemeral login terminals in `terminal_pty.py`, project coding agents
(`codex`, `agy`, `claude`) stay alive in the background across browser tab
switches, page reloads, and WebSocket disconnects so long-running tasks finish
uninterrupted. Sessions remain active for up to 24 hours from their last user
input, resize, or agent output, and are reaped automatically once idle past that
threshold or terminated immediately when explicitly closed or revoked.
"""

from __future__ import annotations

import asyncio
import codecs
from collections import deque
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Awaitable, Callable

from nexttex.proctree import end_tree, terminate_tree

from ._locks import KeyedLockPool
from ._pty_core import (
    ANSI_RE,
    DEFAULT_COLS,
    DEFAULT_ROWS,
    HAVE_PTY,
    URL_RE,
    set_pty_winsize,
    spawn_pty,
    write_all_pty,
)
from .cli_exec import build_project_cli_exec
from .gui_exec import build_project_gui_exec
from .gui_session import ManagedGuiSession
from .history import Conversation, ConversationSlot
from .sandbox_exec import PreparedHarnessExec

log = logging.getLogger("nexttex.pty_manager")

DEFAULT_MAX_PER_USER = 16
DEFAULT_IDLE_TIMEOUT_SECONDS = 24 * 60 * 60  # 24 hours
DEFAULT_SCROLLBACK_BYTES = 256 * 1024  # 256 KiB per session
MAX_CLIENTS_PER_SESSION = 4
MAX_CAPTURED_URLS = 32
_CLIENT_QUEUE_MAX = 256
_REPLAY_CHUNK_BYTES = 32 * 1024

SAFE_WINDOW_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

PtyKey = tuple[str, str, str]


class PtySessionError(RuntimeError):
    """Raised when a persistent CLI PTY session cannot start or attach."""

    def __init__(self, message: str, *, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = status_code


def validate_window_id(window_id: str) -> str:
    """Validate an opaque agent window identifier against the strict allowlist."""
    clean = (window_id or "").strip()
    if not SAFE_WINDOW_ID_RE.match(clean):
        raise ValueError(f"Invalid agent window id: {window_id!r}")
    return clean


def _strip_leading_utf8_continuations(data: bytes) -> bytes:
    idx = 0
    limit = min(len(data), 4)
    while idx < limit and (data[idx] & 0xC0) == 0x80:
        idx += 1
    return data[idx:] if idx else data


def _config_fingerprint(
    *,
    harness_id: str,
    auth_mode: str,
    api_key: str,
    base_url: str,
    model: str,
    auth_home: Path | None,
    project_root: Path,
) -> str:
    h = hashlib.sha256()
    for part in (
        harness_id or "",
        auth_mode or "",
        api_key or "",
        (base_url or "").strip().rstrip("/"),
        (model or "").strip(),
        str(auth_home.resolve()) if auth_home is not None else "",
        str(project_root.resolve()),
    ):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


class ManagedPtySession:
    """One running sandboxed CLI PTY subprocess with ring-buffer replay and WS fan-out."""

    def __init__(
        self,
        *,
        user_scope: str,
        project_id: str,
        window_id: str,
        harness_id: str,
        config_fingerprint: str,
        master_fd: int,
        process: subprocess.Popen,
        prepared: PreparedHarnessExec,
        cols: int,
        rows: int,
        loop: asyncio.AbstractEventLoop,
        clock: Callable[[], float] = time.monotonic,
        max_scrollback_bytes: int = DEFAULT_SCROLLBACK_BYTES,
        conversation: Conversation | None = None,
    ) -> None:
        self.user_scope = user_scope
        self.project_id = project_id
        self.window_id = window_id
        self.harness_id = harness_id
        self.config_fingerprint = config_fingerprint
        self._master_fd = master_fd
        self.process = process
        self.prepared = prepared
        self.conversation = conversation
        self.cols = cols
        self.rows = rows
        self._loop = loop
        self._clock = clock
        self._max_scrollback_bytes = max(4096, int(max_scrollback_bytes))

        now = clock()
        self.created_at = now
        self.last_active = now

        self._scrollback: deque[bytes] = deque()
        self._scrollback_bytes = 0
        self._seen_urls: list[str] = []
        self._seen_url_set: set[str] = set()
        self._url_tail = ""
        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._clients: list[asyncio.Queue[tuple[str, Any] | None]] = []
        self._write_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._reader_active = False
        self._eof_reached = False
        self._closed = False
        self._exit_code: int | None = None
        self._eof_task: asyncio.Task[None] | None = None

        self._start_reader()

    @property
    def key(self) -> PtyKey:
        return (self.user_scope, self.project_id, self.window_id)

    @property
    def exit_code(self) -> int | None:
        if self._exit_code is not None:
            return self._exit_code
        return self.process.poll()

    def alive(self) -> bool:
        return not self._closed and not self._eof_reached and self.process.poll() is None

    def client_count(self) -> int:
        return len(self._clients)

    def touch(self) -> None:
        self.last_active = self._clock()

    def _start_reader(self) -> None:
        if self._reader_active or self._eof_reached or self._closed or self._master_fd < 0:
            return
        self._reader_active = True
        self._loop.add_reader(self._master_fd, self._on_readable)

    def _stop_reader(self) -> None:
        if not self._reader_active:
            return
        self._reader_active = False
        if self._master_fd >= 0:
            try:
                self._loop.remove_reader(self._master_fd)
            except (OSError, ValueError):
                pass

    def _append_scrollback(self, chunk: bytes) -> None:
        if not chunk:
            return
        if len(chunk) >= self._max_scrollback_bytes:
            trimmed = _strip_leading_utf8_continuations(chunk[-self._max_scrollback_bytes:])
            self._scrollback.clear()
            self._scrollback.append(trimmed)
            self._scrollback_bytes = len(trimmed)
            return

        self._scrollback.append(chunk)
        self._scrollback_bytes += len(chunk)
        dropped = False
        while self._scrollback_bytes > self._max_scrollback_bytes and self._scrollback:
            old = self._scrollback.popleft()
            self._scrollback_bytes -= len(old)
            dropped = True
        if dropped and self._scrollback:
            front = self._scrollback[0]
            clean_front = _strip_leading_utf8_continuations(front)
            if len(clean_front) != len(front):
                self._scrollback[0] = clean_front
                self._scrollback_bytes -= len(front) - len(clean_front)

    def snapshot_scrollback(self) -> bytes:
        if not self._scrollback:
            return b""
        return b"".join(self._scrollback)

    def _broadcast(self, item: tuple[str, Any] | None) -> None:
        for queue in list(self._clients):
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                # Never pause master_fd reads for a stalled browser tab: evict the slow client.
                if queue in self._clients:
                    self._clients.remove(queue)
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass

    def _on_readable(self) -> None:
        if self._closed or self._master_fd < 0:
            self._stop_reader()
            return
        try:
            chunk = os.read(self._master_fd, 8192)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""

        if not chunk:
            self._eof_reached = True
            self._stop_reader()
            if self._eof_task is None or self._eof_task.done():
                self._eof_task = self._loop.create_task(self._finish_on_eof())
            return

        self.last_active = self._clock()
        self._append_scrollback(chunk)
        self._broadcast(("bytes", chunk))

        decoded = self._utf8_decoder.decode(chunk, final=False)
        plain = ANSI_RE.sub("", decoded)
        if plain:
            self._url_tail = (self._url_tail + plain)[-2048:]
            for match in URL_RE.finditer(self._url_tail):
                clean = match.group(0).strip().rstrip(".,)")
                if clean and clean not in self._seen_url_set and len(self._seen_urls) < MAX_CAPTURED_URLS:
                    self._seen_url_set.add(clean)
                    self._seen_urls.append(clean)
                    self._broadcast(("url", clean))
            if self._seen_urls:
                self._url_tail = self._url_tail[-256:]

    async def _cleanup(self) -> None:
        try:
            if self.conversation:
                await asyncio.to_thread(self.conversation.finish_terminal)
        except Exception:
            log.exception("Failed to index terminal history. Will retry on next open.")
        finally:
            self.prepared.cleanup()

    async def _finish_on_eof(self) -> None:
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_reader()
            fd = self._master_fd
            self._master_fd = -1
            if fd >= 0:
                try:
                    self._loop.remove_writer(fd)
                except (OSError, ValueError):
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
            if self.process.poll() is None:
                code = await terminate_tree(self.process, graceful_timeout=1.5, hard_timeout=1.0)
                self._exit_code = -9 if code is None else code
            else:
                self._exit_code = self.process.returncode
            try:
                await self._cleanup()
            except Exception:
                log.debug("CLI PTY sandbox cleanup warning", exc_info=True)
            self._broadcast(("exit", self._exit_code))
            self._broadcast(None)

    async def write_stdin(self, payload: bytes) -> None:
        if not payload:
            return
        self.last_active = self._clock()
        async with self._write_lock:
            fd = self._master_fd
            if self._closed or fd < 0:
                raise OSError("PTY session is closed")
            await write_all_pty(self._loop, fd, payload)

    def resize(self, cols: int, rows: int) -> None:
        fd = self._master_fd
        if self._closed or fd < 0:
            return
        safe_cols = max(20, min(400, int(cols)))
        safe_rows = max(6, min(160, int(rows)))
        self.last_active = self._clock()
        self.cols = safe_cols
        self.rows = safe_rows
        set_pty_winsize(
            fd,
            safe_cols,
            safe_rows,
            notify_pid=self.process.pid if self.process.poll() is None else None,
        )

    async def attach_websocket(
        self,
        websocket: Any,
        *,
        cols: int = DEFAULT_COLS,
        rows: int = DEFAULT_ROWS,
    ) -> None:
        """Attach an authorized browser WebSocket without owning the child lifetime."""
        await websocket.accept()

        if not self.alive():
            replay = self.snapshot_scrollback()
            if replay:
                for offset in range(0, len(replay), _REPLAY_CHUNK_BYTES):
                    await websocket.send_bytes(replay[offset : offset + _REPLAY_CHUNK_BYTES])
            for url in list(self._seen_urls):
                await websocket.send_text(json.dumps({"type": "url", "url": url}))
            await websocket.send_text(json.dumps({"type": "exit", "code": self.exit_code}))
            try:
                await websocket.close()
            except Exception:
                pass
            return

        # Subscribe and snapshot synchronously in the same event-loop turn so no
        # bytes can slip between scrollback replay and live fan-out.
        while len(self._clients) >= MAX_CLIENTS_PER_SESSION:
            oldest = self._clients.pop(0)
            try:
                oldest.put_nowait(None)
            except asyncio.QueueFull:
                pass
        queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue(maxsize=_CLIENT_QUEUE_MAX)
        self._clients.append(queue)
        replay = self.snapshot_scrollback()
        replay_urls = list(self._seen_urls)
        self.touch()

        try:
            if replay:
                for offset in range(0, len(replay), _REPLAY_CHUNK_BYTES):
                    await websocket.send_bytes(replay[offset : offset + _REPLAY_CHUNK_BYTES])
            for url in replay_urls:
                await websocket.send_text(json.dumps({"type": "url", "url": url}))
            if (cols, rows) != (self.cols, self.rows):
                self.resize(cols, rows)

            async def _out_loop() -> None:
                while True:
                    item = await queue.get()
                    if item is None:
                        return
                    kind, payload = item
                    if kind == "bytes":
                        await websocket.send_bytes(payload)
                    elif kind == "url":
                        await websocket.send_text(json.dumps({"type": "url", "url": payload}))
                    elif kind == "exit":
                        await websocket.send_text(json.dumps({"type": "exit", "code": payload}))
                        return

            async def _in_loop() -> None:
                while True:
                    msg = await websocket.receive()
                    msg_type = msg.get("type")
                    if msg_type == "websocket.disconnect":
                        return
                    raw_bytes = msg.get("bytes")
                    if raw_bytes:
                        try:
                            await self.write_stdin(raw_bytes)
                        except OSError:
                            return
                        continue
                    text = msg.get("text")
                    if not text:
                        continue
                    if text.startswith("{"):
                        parsed: Any = None
                        try:
                            parsed = json.loads(text)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, dict) and parsed.get("type") == "resize":
                            try:
                                self.resize(
                                    int(parsed.get("cols") or DEFAULT_COLS),
                                    int(parsed.get("rows") or DEFAULT_ROWS),
                                )
                            except (ValueError, TypeError):
                                pass
                            continue
                        if isinstance(parsed, dict) and parsed.get("type") == "input":
                            data = str(parsed.get("data") or "")
                            if data:
                                try:
                                    await self.write_stdin(data.encode("utf-8"))
                                except OSError:
                                    return
                            continue
                    try:
                        await self.write_stdin(text.encode("utf-8"))
                    except OSError:
                        return

            out_task = asyncio.create_task(_out_loop())
            in_task = asyncio.create_task(_in_loop())
            try:
                _done, pending = await asyncio.wait(
                    {out_task, in_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                for task in (out_task, in_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(out_task, in_task, return_exceptions=True)
        except Exception:
            pass
        finally:
            if queue in self._clients:
                self._clients.remove(queue)

    async def close(self) -> None:
        """Terminate this PTY process tree, close master fd, notify clients, and clean staging."""
        eof_task = self._eof_task
        if eof_task is not None and not eof_task.done() and eof_task is not asyncio.current_task():
            try:
                await eof_task
            except (asyncio.CancelledError, Exception):
                pass
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_reader()
            fd = self._master_fd
            self._master_fd = -1
            try:
                if fd >= 0:
                    try:
                        self._loop.remove_writer(fd)
                    except (OSError, ValueError):
                        pass
                if self.process.poll() is None:
                    code = await terminate_tree(
                        self.process, graceful_timeout=3.0, hard_timeout=2.0
                    )
                    self._exit_code = -9 if code is None else code
                else:
                    self._exit_code = self.process.returncode
            finally:
                self._stop_reader()
                if self.process.poll() is None:
                    end_tree(self.process.pid, hard=True)
                    try:
                        self.process.wait(timeout=1.0)
                    except (subprocess.TimeoutExpired, OSError):
                        pass
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                try:
                    await self._cleanup()
                except Exception:
                    log.debug("CLI PTY sandbox cleanup warning", exc_info=True)
                self._broadcast(("exit", self._exit_code))
                self._broadcast(None)


ManagedSession = ManagedPtySession | ManagedGuiSession


async def _close_many(victims: list[ManagedSession]) -> None:
    if not victims:
        return
    if len(victims) == 1:
        await victims[0].close()
        return
    await asyncio.gather(*(v.close() for v in victims), return_exceptions=True)


class HarnessSessionManager:
    """Manages both CLI transports, with a single process per `(user_scope, project_id, window_id)`."""

    def __init__(
        self,
        *,
        max_per_user: int = DEFAULT_MAX_PER_USER,
        idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        max_scrollback_bytes: int = DEFAULT_SCROLLBACK_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_per_user = max(1, int(max_per_user))
        self.idle_timeout_seconds = max(1.0, float(idle_timeout_seconds))
        self.max_scrollback_bytes = max(4096, int(max_scrollback_bytes))
        self._clock = clock
        self.attach_mcp: Callable[[PreparedHarnessExec, str, str], Awaitable[None]] | None = None
        self._sessions: dict[PtyKey, ManagedSession] = {}
        self._key_locks: KeyedLockPool[PtyKey] = KeyedLockPool()
        self._user_locks_pool: KeyedLockPool[str] = KeyedLockPool()
        self._registry_lock = asyncio.Lock()
        self._global_epoch = 0
        self._user_epochs: dict[str, int] = {}
        self._project_epochs: dict[str, int] = {}
        self._user_project_epochs: dict[tuple[str, str], int] = {}
        self._key_epochs: dict[PtyKey, int] = {}

    def _epoch_snapshot(
        self, user_scope: str, project_id: str, window_id: str
    ) -> tuple[int, int, int, int, int]:
        return (
            self._global_epoch,
            self._user_epochs.get(user_scope, 0),
            self._project_epochs.get(project_id, 0),
            self._user_project_epochs.get((user_scope, project_id), 0),
            self._key_epochs.get((user_scope, project_id, window_id), 0),
        )

    def get(self, user_scope: str, project_id: str, window_id: str) -> ManagedSession | None:
        sess = self._sessions.get((user_scope, project_id, window_id))
        if sess is not None and sess.alive():
            return sess
        return None

    def active_count(self, user_scope: str | None = None) -> int:
        if user_scope is None:
            return sum(1 for sess in self._sessions.values() if sess.alive())
        return sum(
            1
            for sess in self._sessions.values()
            if sess.user_scope == user_scope and sess.alive()
        )

    def oldest_idle_for_user(
        self,
        user_scope: str,
        *,
        exclude_project_id: str | None = None,
        exclude_keys: set[PtyKey] | None = None,
    ) -> ManagedSession | None:
        excluded = exclude_keys or set()
        candidates = [
            sess
            for k, sess in self._sessions.items()
            if sess.user_scope == user_scope
            and sess.alive()
            and k not in excluded
            and (exclude_project_id is None or sess.project_id != exclude_project_id)
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda item: item.last_active)

    def _pop_overflow_locked(
        self,
        user_scope: str,
        *,
        keep_key: PtyKey,
    ) -> list[ManagedSession]:
        to_stop: list[ManagedSession] = []
        dead_keys = [
            k for k, sess in self._sessions.items()
            if sess.user_scope == user_scope and not sess.alive()
        ]
        for k in dead_keys:
            to_stop.append(self._sessions.pop(k))

        user_live = [
            sess for k, sess in self._sessions.items()
            if sess.user_scope == user_scope and k != keep_key
        ]
        excess = len(user_live) - (self.max_per_user - 1)
        if excess > 0:
            user_live.sort(key=lambda item: item.last_active)
            for victim in user_live[:excess]:
                popped = self._sessions.pop(victim.key, None)
                if popped is not None:
                    to_stop.append(popped)
        return to_stop

    async def ensure_running(
        self,
        user_scope: str,
        project_id: str,
        window_id: str,
        *,
        harness_id: str,
        project_root: Path,
        state_dir: Path,
        auth_mode: str,
        auth_home: Path | None,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        cols: int = DEFAULT_COLS,
        rows: int = DEFAULT_ROWS,
        gui: bool = False,
        slot: ConversationSlot | None = None,
    ) -> ManagedSession:
        """Return a healthy persistent harness session for `(user, project, window)`, spawning if needed."""
        clean_wid = validate_window_id(window_id)
        if not gui and not HAVE_PTY:
            raise PtySessionError(
                "Interactive CLI terminal requires POSIX PTY support (Linux/macOS).",
                status_code=503,
            )
        key: PtyKey = (user_scope, project_id, clean_wid)
        fingerprint = _config_fingerprint(
            harness_id=("gui:" if gui else "pty:") + harness_id,
            auth_mode=auth_mode,
            api_key=api_key,
            base_url=base_url,
            model=model,
            auth_home=auth_home,
            project_root=project_root,
        )

        # Fast path: reuse healthy matching session without serializing across the user's other windows.
        async with self._key_locks.hold(key):
            existing = self._sessions.get(key)
            if (
                existing is not None
                and existing.alive()
                and existing.harness_id == harness_id
                and existing.config_fingerprint == fingerprint
            ):
                existing.touch()
                return existing

        async with self._user_locks_pool.hold(user_scope):
            async with self._key_locks.hold(key):
                existing = self._sessions.get(key)
                if existing is not None:
                    if (
                        existing.alive()
                        and existing.harness_id == harness_id
                        and existing.config_fingerprint == fingerprint
                    ):
                        existing.touch()
                        return existing
                    async with self._registry_lock:
                        self._sessions.pop(key, None)
                    await existing.close()

                async with self._registry_lock:
                    overflow = self._pop_overflow_locked(user_scope, keep_key=key)
                if overflow:
                    await _close_many(overflow)

                async with self._registry_lock:
                    epoch_snap = self._epoch_snapshot(user_scope, project_id, clean_wid)

                sess = await self._spawn(
                    user_scope=user_scope,
                    project_id=project_id,
                    window_id=clean_wid,
                    harness_id=harness_id,
                    project_root=project_root,
                    state_dir=state_dir,
                    auth_mode=auth_mode,
                    auth_home=auth_home,
                    api_key=api_key,
                    base_url=base_url,
                    model=model,
                    cols=cols,
                    rows=rows,
                    fingerprint=fingerprint,
                    gui=gui, slot=slot,
                )

                aborted = False
                extra_victims: list[ManagedSession] = []
                async with self._registry_lock:
                    if self._epoch_snapshot(user_scope, project_id, clean_wid) != epoch_snap:
                        aborted = True
                    else:
                        extra_victims = self._pop_overflow_locked(user_scope, keep_key=key)
                        self._sessions[key] = sess

                if extra_victims:
                    await _close_many(extra_victims)

                if aborted:
                    await sess.close()
                    raise PtySessionError(
                        "Agent startup was cancelled by a concurrent stop or restart.",
                        status_code=503,
                    )
                return sess

    async def _spawn(
        self,
        *,
        user_scope: str,
        project_id: str,
        window_id: str,
        harness_id: str,
        project_root: Path,
        state_dir: Path,
        auth_mode: str,
        auth_home: Path | None,
        api_key: str,
        base_url: str,
        model: str,
        cols: int,
        rows: int,
        fingerprint: str,
        gui: bool = False,
        slot: ConversationSlot | None = None,
    ) -> ManagedSession:
        builder = build_project_gui_exec if gui else build_project_cli_exec

        async def prepare(conversation: Conversation | None) -> PreparedHarnessExec:
            if conversation:
                await asyncio.to_thread(conversation.prepare, gui)
            prepared = await asyncio.to_thread(
                builder, harness_id, project_root=project_root, state_dir=state_dir,
                auth_mode=auth_mode, auth_home=auth_home, api_key=api_key,
                base_url=base_url, model=model,
                **({"conversation": conversation} if conversation else {}),
            )
            try:
                if self.attach_mcp is not None:
                    await self.attach_mcp(prepared, project_id, harness_id)
                return prepared
            except BaseException:
                prepared.cleanup()
                raise

        prepared = None
        try:
            prepared = await prepare(slot.current if slot else None)
            if gui:
                session = ManagedGuiSession(
                    user_scope=user_scope, project_id=project_id, window_id=window_id,
                    harness_id=harness_id, config_fingerprint=fingerprint, prepared=prepared,
                    state_dir=state_dir, model=model, clock=self._clock,
                    slot=slot, prepare=prepare,
                )
                try:
                    await session.start()
                except BaseException:
                    await session.close()
                    raise
                return session
        except BaseException as exc:
            if prepared is not None:
                prepared.cleanup()
            if not isinstance(exc, Exception):
                raise
            raise PtySessionError(str(exc), status_code=503) from exc

        try:
            master, proc = spawn_pty(
                prepared.argv,
                cwd=prepared.cwd,
                env=prepared.env,
                cols=cols,
                rows=rows,
            )
        except BaseException as exc:
            prepared.cleanup()
            if isinstance(exc, asyncio.CancelledError) or not isinstance(exc, Exception):
                raise
            raise PtySessionError(str(exc), status_code=503) from exc

        return ManagedPtySession(
            user_scope=user_scope,
            project_id=project_id,
            window_id=window_id,
            harness_id=harness_id,
            config_fingerprint=fingerprint,
            master_fd=master,
            process=proc,
            prepared=prepared,
            cols=cols,
            rows=rows,
            loop=asyncio.get_running_loop(),
            clock=self._clock,
            max_scrollback_bytes=self.max_scrollback_bytes,
            conversation=slot.current if slot else None,
        )

    async def stop_window(self, user_scope: str, project_id: str, window_id: str) -> bool:
        """Stop and remove one `(user_scope, project_id, window_id)` session."""
        clean_wid = validate_window_id(window_id)
        key: PtyKey = (user_scope, project_id, clean_wid)
        async with self._key_locks.hold(key):
            async with self._registry_lock:
                self._key_epochs[key] = self._key_epochs.get(key, 0) + 1
                sess = self._sessions.pop(key, None)
            if sess is not None:
                await sess.close()
                return True
        return False

    async def restart(self, user_scope: str, project_id: str, window_id: str) -> bool:
        """Terminate one harness session so the next attach spawns a fresh process."""
        return await self.stop_window(user_scope, project_id, window_id)

    async def stop_project(self, project_id: str, *, user_scope: str | None = None) -> int:
        """Stop all harness sessions bound to `project_id` (optionally scoped to one user)."""
        victims: list[ManagedSession] = []
        async with self._registry_lock:
            if user_scope is None:
                self._project_epochs[project_id] = self._project_epochs.get(project_id, 0) + 1
            else:
                up = (user_scope, project_id)
                self._user_project_epochs[up] = self._user_project_epochs.get(up, 0) + 1
            keys = [
                k for k, sess in self._sessions.items()
                if sess.project_id == project_id
                and (user_scope is None or sess.user_scope == user_scope)
            ]
            for k in keys:
                self._key_epochs[k] = self._key_epochs.get(k, 0) + 1
                sess = self._sessions.pop(k, None)
                if sess is not None:
                    victims.append(sess)
        await _close_many(victims)
        return len(victims)

    async def stop_user(self, user_scope: str) -> int:
        """Stop all managed harness sessions owned by `user_scope`."""
        victims: list[ManagedSession] = []
        async with self._registry_lock:
            self._user_epochs[user_scope] = self._user_epochs.get(user_scope, 0) + 1
            keys = [k for k, sess in self._sessions.items() if sess.user_scope == user_scope]
            for k in keys:
                self._key_epochs[k] = self._key_epochs.get(k, 0) + 1
                sess = self._sessions.pop(k, None)
                if sess is not None:
                    victims.append(sess)
        await _close_many(victims)
        return len(victims)

    async def reap_idle(self) -> list[PtyKey]:
        """Reap exited or >=24h-idle sessions; return keys evicted due to 24h idle timeout."""
        now = self._clock()
        victims: list[ManagedSession] = []
        expired_keys: list[PtyKey] = []
        async with self._registry_lock:
            for key, sess in list(self._sessions.items()):
                idle_expired = (now - sess.last_active) >= self.idle_timeout_seconds
                if idle_expired or not sess.alive():
                    self._sessions.pop(key, None)
                    victims.append(sess)
                    if idle_expired:
                        expired_keys.append(key)
        for sess in victims:
            log.info(
                "Reaping idle/exited harness session user=%s project=%s window=%s harness=%s",
                sess.user_scope,
                sess.project_id,
                sess.window_id,
                sess.harness_id,
            )
        await _close_many(victims)
        return expired_keys

    async def shutdown(self) -> None:
        """Terminate all running harness sessions cleanly on server exit."""
        async with self._registry_lock:
            self._global_epoch += 1
            victims = list(self._sessions.values())
            self._sessions.clear()
        await _close_many(victims)


# Compatibility with the original terminal-only manager and its test doubles.
PtySessionManager = HarnessSessionManager
