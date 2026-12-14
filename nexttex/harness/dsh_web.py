"""Sandboxed lifecycle manager for native `dsh --profile web` instances.

Each `(user_scope, project_id)` pair runs its own `dsh --profile web` Node.js
server inside TexBang's hardened bubblewrap project sandbox (`uid=1000`,
`/root` hidden, only the active LaTeX project folder and that user/project's
private `$DSH_HOME` directory writable, `DSH_PERMISSION_MODE=danger-full-access`).

Authentication between TexBang and the loopback DSH server is handled entirely
server-side: when `dsh --profile web` announces its ephemeral port and
one-time launch token on stdout, this manager immediately exchanges that token
for a signed `dsh-auth-*` session cookie and holds it in memory. The reverse
proxy injects that cookie on every forwarded HTTP/WebSocket hop while stripping
the browser's TexBang cookie, so:
- Users never see a second login screen or token URL inside the iframe.
- Up to 16 concurrent projects per user can stay live simultaneously without
  browser cookie collisions or SQLite/workspace file conflicts.
- Idle instances are automatically reaped after 24 hours of inactivity.
"""

from __future__ import annotations

import asyncio
from collections import deque
import contextlib
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import re
import signal
import time
from typing import Any, AsyncIterator, Callable

from nexttex.context import ProjectContext

from .config_store import persistent_dsh_web_dir, prepare_dsh_web_config
from .registry import harness_binary, probe_harness
from .sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec
from .workspace_sync import sync_project_harness_workspace

log = logging.getLogger("nexttex.dsh_web")

DEFAULT_MAX_PER_USER = 16
DEFAULT_IDLE_TIMEOUT_SECONDS = 24 * 60 * 60  # 24 hours
STARTUP_TIMEOUT_SECONDS = 25.0

_READY_URL_RE = re.compile(r"dsh web:\s*(http://127\.0\.0\.1:(\d+)/\?token=([^\s]+))")


class DshWebError(RuntimeError):
    """Raised when a sandboxed DSH WebUI instance cannot start or authenticate."""

    def __init__(self, message: str, *, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class DshWebInstance:
    """Running sandboxed `dsh --profile web` instance for one `(user, project)`."""

    user_scope: str
    project_id: str
    project_root: Path
    dsh_dir: Path
    port: int
    cookie_header: str
    config_fingerprint: str
    process: asyncio.subprocess.Process | None
    prepared: PreparedHarnessExec | None
    created_at: float
    last_active: float
    sandboxed: bool = True
    drain_task: asyncio.Task[None] | None = None
    output_tail: deque[str] = field(default_factory=lambda: deque(maxlen=40))

    @property
    def key(self) -> tuple[str, str]:
        return (self.user_scope, self.project_id)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def alive(self) -> bool:
        if self.process is None:
            return True
        return self.process.returncode is None


def _config_fingerprint(
    *,
    api_key: str,
    base_url: str,
    model: str,
    auth_home: Path | None,
    project_root: Path,
) -> str:
    h = hashlib.sha256()
    for part in (
        api_key or "",
        (base_url or "").strip().rstrip("/"),
        (model or "").strip(),
        str(auth_home.resolve()) if auth_home is not None else "",
        str(project_root.resolve()),
    ):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


async def _read_stream_lines(
    stream: asyncio.StreamReader,
    *,
    chunk_size: int = 8192,
    max_line_bytes: int = 4096,
) -> AsyncIterator[str]:
    """Incrementally read text lines from a pipe without `readline()`'s 64 KiB limit."""
    buf = bytearray()
    discarding = False
    while True:
        chunk = await stream.read(chunk_size)
        if not chunk:
            break
        start = 0
        while start < len(chunk):
            nl = chunk.find(b"\n", start)
            if nl == -1:
                if not discarding:
                    remaining = max_line_bytes - len(buf)
                    if remaining > 0:
                        buf.extend(chunk[start : start + remaining])
                    if len(buf) >= max_line_bytes and len(chunk) - start > remaining:
                        yield buf.decode("utf-8", errors="replace").rstrip("\r") + "..."
                        buf.clear()
                        discarding = True
                break
            if discarding:
                discarding = False
                start = nl + 1
                continue
            part = chunk[start:nl]
            if len(buf) + len(part) > max_line_bytes:
                remaining = max(0, max_line_bytes - len(buf))
                buf.extend(part[:remaining])
                yield buf.decode("utf-8", errors="replace").rstrip("\r") + "..."
            else:
                buf.extend(part)
                yield buf.decode("utf-8", errors="replace").rstrip("\r")
            buf.clear()
            start = nl + 1
    if buf and not discarding:
        yield buf.decode("utf-8", errors="replace").rstrip("\r")


def _signal_process_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    if os.name != "nt" and proc.pid:
        try:
            os.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            return
        except (PermissionError, OSError):
            pass
    try:
        if sig == getattr(signal, "SIGKILL", sig):
            proc.kill()
        else:
            proc.terminate()
    except ProcessLookupError:
        pass


async def _terminate_instance(inst: DshWebInstance) -> None:
    """Stop one DSH WebUI process group, drain stdout, and release temp mounts."""
    proc = inst.process
    if proc is not None and proc.returncode is None:
        _signal_process_group(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            _signal_process_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
    if inst.drain_task is not None and not inst.drain_task.done():
        # On Python 3.10 wait() can finish before the last process closes
        # stdout. Give the reader time to observe EOF while its loop is live.
        try:
            await asyncio.wait_for(inst.drain_task, timeout=2.0)
        except (asyncio.CancelledError, Exception):
            pass
    if inst.prepared is not None:
        try:
            inst.prepared.cleanup()
        except Exception:
            log.debug("DSH WebUI sandbox cleanup warning", exc_info=True)


async def _terminate_many(victims: list[DshWebInstance]) -> None:
    if not victims:
        return
    if len(victims) == 1:
        await _terminate_instance(victims[0])
        return
    await asyncio.gather(*(_terminate_instance(v) for v in victims), return_exceptions=True)


async def _exchange_launch_token(ready_url: str) -> str:
    """Exchange DSH's one-time startup token URL for its signed `dsh-auth-*` cookie."""
    import httpx

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=10.0,
        trust_env=False,
    ) as client:
        response = await client.get(ready_url)
    raw_cookies = response.headers.get_list("set-cookie")
    for raw in raw_cookies:
        pair = raw.split(";", 1)[0].strip()
        if pair.startswith("dsh-auth-"):
            return pair
    raise DshWebError(
        f"DSH WebUI did not issue an auth cookie (status {response.status_code}).",
        status_code=502,
    )


class DshWebManager:
    """Manages per-user, per-project sandboxed `dsh --profile web` processes."""

    def __init__(
        self,
        *,
        max_per_user: int = DEFAULT_MAX_PER_USER,
        idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        startup_timeout_seconds: float = STARTUP_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_per_user = max(1, int(max_per_user))
        self.idle_timeout_seconds = max(1.0, float(idle_timeout_seconds))
        self.startup_timeout_seconds = max(1.0, float(startup_timeout_seconds))
        self._clock = clock
        self.attach_mcp = None
        self._instances: dict[tuple[str, str], DshWebInstance] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._lock_refs: dict[tuple[str, str], int] = {}
        self._user_locks: dict[str, asyncio.Lock] = {}
        self._user_lock_refs: dict[str, int] = {}
        self._registry_lock = asyncio.Lock()
        self._global_epoch = 0
        self._user_epochs: dict[str, int] = {}
        self._project_epochs: dict[str, int] = {}
        self._key_epochs: dict[tuple[str, str], int] = {}

    @contextlib.asynccontextmanager
    async def _hold_key_lock(self, key: tuple[str, str]):
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        self._lock_refs[key] = self._lock_refs.get(key, 0) + 1
        try:
            async with lock:
                yield
        finally:
            remaining = self._lock_refs.get(key, 1) - 1
            if remaining <= 0:
                self._lock_refs.pop(key, None)
                self._locks.pop(key, None)
            else:
                self._lock_refs[key] = remaining

    @contextlib.asynccontextmanager
    async def _hold_user_lock(self, user_scope: str):
        lock = self._user_locks.get(user_scope)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[user_scope] = lock
        self._user_lock_refs[user_scope] = self._user_lock_refs.get(user_scope, 0) + 1
        try:
            async with lock:
                yield
        finally:
            remaining = self._user_lock_refs.get(user_scope, 1) - 1
            if remaining <= 0:
                self._user_lock_refs.pop(user_scope, None)
                self._user_locks.pop(user_scope, None)
            else:
                self._user_lock_refs[user_scope] = remaining

    def _epoch_snapshot(self, user_scope: str, project_id: str) -> tuple[int, int, int, int]:
        return (
            self._global_epoch,
            self._user_epochs.get(user_scope, 0),
            self._project_epochs.get(project_id, 0),
            self._key_epochs.get((user_scope, project_id), 0),
        )

    def get(self, user_scope: str, project_id: str) -> DshWebInstance | None:
        inst = self._instances.get((user_scope, project_id))
        if inst is not None and inst.alive():
            return inst
        return None

    def touch(self, user_scope: str, project_id: str) -> None:
        inst = self._instances.get((user_scope, project_id))
        if inst is not None:
            inst.last_active = self._clock()

    def active_count(self, user_scope: str | None = None) -> int:
        if user_scope is None:
            return sum(1 for inst in self._instances.values() if inst.alive())
        return sum(
            1
            for inst in self._instances.values()
            if inst.user_scope == user_scope and inst.alive()
        )

    async def ensure_running(
        self,
        user_scope: str,
        project_id: str,
        *,
        project_root: Path,
        state_dir: Path,
        auth_home: Path | None,
        api_key: str,
        base_url: str = "",
        model: str = "",
    ) -> DshWebInstance:
        """Return a healthy DSH WebUI instance for `(user_scope, project_id)`, spawning if needed."""
        key = (user_scope, project_id)
        fingerprint = _config_fingerprint(
            api_key=api_key,
            base_url=base_url,
            model=model,
            auth_home=auth_home,
            project_root=project_root,
        )
        # Fast path: reuse healthy matching instance without serializing across the user's other projects.
        async with self._hold_key_lock(key):
            existing = self._instances.get(key)
            if existing is not None and existing.alive() and existing.config_fingerprint == fingerprint:
                existing.last_active = self._clock()
                return existing

        # Slow path: serialize per-user spawning and cap eviction so concurrent opens
        # can never exceed `max_per_user`, and guard insertion with an epoch snapshot
        # so concurrent stop/shutdown calls never leave an orphan instance behind.
        async with self._hold_user_lock(user_scope):
            async with self._hold_key_lock(key):
                existing = self._instances.get(key)
                if existing is not None:
                    if existing.alive() and existing.config_fingerprint == fingerprint:
                        existing.last_active = self._clock()
                        return existing
                    async with self._registry_lock:
                        self._instances.pop(key, None)
                    await _terminate_instance(existing)

                await self._evict_overflow_for_user(user_scope, keep_project_id=project_id)

                async with self._registry_lock:
                    epoch_snap = self._epoch_snapshot(user_scope, project_id)

                inst = await self._spawn(
                    user_scope=user_scope,
                    project_id=project_id,
                    project_root=project_root,
                    state_dir=state_dir,
                    auth_home=auth_home,
                    api_key=api_key,
                    base_url=base_url,
                    model=model,
                    fingerprint=fingerprint,
                )

                aborted = False
                extra_victims: list[DshWebInstance] = []
                async with self._registry_lock:
                    if self._epoch_snapshot(user_scope, project_id) != epoch_snap:
                        aborted = True
                    else:
                        extra_victims = self._pop_overflow_locked(
                            user_scope, keep_project_id=project_id
                        )
                        self._instances[key] = inst

                if extra_victims:
                    await _terminate_many(extra_victims)

                if aborted:
                    await _terminate_instance(inst)
                    raise DshWebError(
                        "DSH WebUI startup was cancelled by a concurrent stop or restart.",
                        status_code=503,
                    )
                return inst

    def _pop_overflow_locked(
        self,
        user_scope: str,
        *,
        keep_project_id: str,
    ) -> list[DshWebInstance]:
        to_stop: list[DshWebInstance] = []
        dead_keys = [
            k for k, inst in self._instances.items()
            if inst.user_scope == user_scope and not inst.alive()
        ]
        for k in dead_keys:
            to_stop.append(self._instances.pop(k))

        user_live = [
            inst for inst in self._instances.values()
            if inst.user_scope == user_scope and inst.project_id != keep_project_id
        ]
        # Reserve 1 slot for the incoming instance.
        excess = len(user_live) - (self.max_per_user - 1)
        if excess > 0:
            user_live.sort(key=lambda item: item.last_active)
            for victim in user_live[:excess]:
                popped = self._instances.pop(victim.key, None)
                if popped is not None:
                    to_stop.append(popped)
        return to_stop

    async def _evict_overflow_for_user(self, user_scope: str, *, keep_project_id: str) -> None:
        """Enforce `max_per_user` (default 16) by evicting least-recently-used instances."""
        async with self._registry_lock:
            to_stop = self._pop_overflow_locked(user_scope, keep_project_id=keep_project_id)

        for victim in to_stop:
            log.info(
                "Evicting DSH WebUI instance user=%s project=%s to respect per-user cap (%d)",
                victim.user_scope,
                victim.project_id,
                self.max_per_user,
            )
        await _terminate_many(to_stop)

    async def _spawn(
        self,
        *,
        user_scope: str,
        project_id: str,
        project_root: Path,
        state_dir: Path,
        auth_home: Path | None,
        api_key: str,
        base_url: str,
        model: str,
        fingerprint: str,
    ) -> DshWebInstance:
        probe = await asyncio.to_thread(probe_harness, "dsh", include_version=False, auth_home=auth_home)
        if not probe.installed:
            raise DshWebError("DSH CLI is not installed on this host.", status_code=503)
        clean_key = (api_key or "").strip()
        clean_base = (base_url or "").strip().rstrip("/")
        if not clean_key and not clean_base:
            raise DshWebError(
                "DSH requires a DeepSeek API key or custom base URL. Open Coding Agent settings to configure it.",
                status_code=400,
            )
        binary = harness_binary("dsh") or probe.binary_path
        if not binary:
            raise DshWebError("DSH binary could not be resolved.", status_code=503)

        await asyncio.to_thread(
            sync_project_harness_workspace,
            project_root,
            ProjectContext(state_dir),
        )

        dsh_dir = persistent_dsh_web_dir(
            auth_home=auth_home,
            project_id=project_id,
            fallback_root=state_dir,
        )
        prepare_dsh_web_config(
            dsh_dir,
            project_root=project_root,
            model=model,
            force_model=False,
        )

        env_overrides: dict[str, str] = {
            "DSH_HOME": f"{SANDBOX_HOME}/.dsh",
            "DSH_PERMISSION_MODE": "danger-full-access",
            "DEEPSEEK_API_KEY": clean_key or "local",
        }
        if clean_base:
            env_overrides["DEEPSEEK_BASE_URL"] = clean_base

        prepared = prepare_harness_exec(
            "dsh",
            argv=[
                binary,
                "--profile",
                "web",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--no-open",
            ],
            project_root=project_root,
            auth_mode="api_key",
            auth_home=auth_home,
            env_overrides=env_overrides,
            extra_rw_bindings={dsh_dir: f"{SANDBOX_HOME}/.dsh"},
            skip_credential_staging=True,
        )

        try:
            if self.attach_mcp:
                await self.attach_mcp(prepared, project_id, "dsh-web")
            proc = await asyncio.create_subprocess_exec(
                *prepared.argv,
                cwd=prepared.cwd,
                env=prepared.env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=(os.name != "nt"),
            )
        except OSError as exc:
            prepared.cleanup()
            raise DshWebError(f"Could not start DSH WebUI: {exc}", status_code=503) from exc

        tail: deque[str] = deque(maxlen=40)
        ready_url = ""
        port = 0

        async def _wait_ready() -> tuple[str, int]:
            assert proc.stdout is not None
            async for line in _read_stream_lines(proc.stdout):
                redacted = re.sub(r"token=[^\s&]+", "token=***", line)
                tail.append(redacted)
                match = _READY_URL_RE.search(line)
                if match:
                    return match.group(1), int(match.group(2))
            rc = await proc.wait()
            snippet = " | ".join(tail)[-300:]
            raise DshWebError(
                f"DSH WebUI exited before becoming ready (code {rc}): {snippet}",
                status_code=502,
            )

        try:
            ready_url, port = await asyncio.wait_for(
                _wait_ready(),
                timeout=self.startup_timeout_seconds,
            )
            cookie_header = await _exchange_launch_token(ready_url)
        except Exception as exc:
            tmp_inst = DshWebInstance(
                user_scope=user_scope,
                project_id=project_id,
                project_root=project_root,
                dsh_dir=dsh_dir,
                port=port,
                cookie_header="",
                config_fingerprint=fingerprint,
                process=proc,
                prepared=prepared,
                created_at=self._clock(),
                last_active=self._clock(),
                sandboxed=prepared.sandboxed,
                output_tail=tail,
            )
            await _terminate_instance(tmp_inst)
            if isinstance(exc, DshWebError):
                raise
            if isinstance(exc, asyncio.TimeoutError):
                snippet = " | ".join(tail)[-300:]
                raise DshWebError(
                    f"DSH WebUI timed out after {int(self.startup_timeout_seconds)}s: {snippet}",
                    status_code=504,
                ) from exc
            raise DshWebError(f"Failed to initialize DSH WebUI: {exc}", status_code=502) from exc

        async def _drain_stdout() -> None:
            assert proc.stdout is not None
            try:
                async for text in _read_stream_lines(proc.stdout):
                    tail.append(re.sub(r"token=[^\s&]+", "token=***", text))
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        now = self._clock()
        return DshWebInstance(
            user_scope=user_scope,
            project_id=project_id,
            project_root=project_root,
            dsh_dir=dsh_dir,
            port=port,
            cookie_header=cookie_header,
            config_fingerprint=fingerprint,
            process=proc,
            prepared=prepared,
            created_at=now,
            last_active=now,
            sandboxed=prepared.sandboxed,
            drain_task=asyncio.create_task(_drain_stdout()),
            output_tail=tail,
        )

    async def restart(
        self,
        user_scope: str,
        project_id: str,
        *,
        expected_instance: DshWebInstance | None = None,
    ) -> None:
        """Stop one `(user_scope, project_id)` instance so the next request spawns fresh."""
        key = (user_scope, project_id)
        async with self._hold_key_lock(key):
            async with self._registry_lock:
                current = self._instances.get(key)
                if expected_instance is not None and current is not expected_instance:
                    return
                self._key_epochs[key] = self._key_epochs.get(key, 0) + 1
                inst = self._instances.pop(key, None)
            if inst is not None:
                await _terminate_instance(inst)

    async def stop_user(self, user_scope: str) -> int:
        """Stop all DSH WebUI instances owned by `user_scope` (e.g., on config edit or logout)."""
        victims: list[DshWebInstance] = []
        async with self._registry_lock:
            self._user_epochs[user_scope] = self._user_epochs.get(user_scope, 0) + 1
            keys = [k for k, inst in self._instances.items() if inst.user_scope == user_scope]
            for k in keys:
                inst = self._instances.pop(k, None)
                if inst is not None:
                    victims.append(inst)
        await _terminate_many(victims)
        return len(victims)

    async def stop_project(self, project_id: str, *, user_scope: str | None = None) -> int:
        """Stop DSH WebUI instances bound to `project_id` (optionally scoped to one user)."""
        victims: list[DshWebInstance] = []
        async with self._registry_lock:
            if user_scope is None:
                self._project_epochs[project_id] = self._project_epochs.get(project_id, 0) + 1
            else:
                k = (user_scope, project_id)
                self._key_epochs[k] = self._key_epochs.get(k, 0) + 1
            keys = [
                k for k, inst in self._instances.items()
                if inst.project_id == project_id
                and (user_scope is None or inst.user_scope == user_scope)
            ]
            for k in keys:
                inst = self._instances.pop(k, None)
                if inst is not None:
                    victims.append(inst)
        await _terminate_many(victims)
        return len(victims)

    async def reap_idle(self) -> int:
        """Reap dead processes or instances idle for >= `idle_timeout_seconds` (default 24h)."""
        now = self._clock()
        victims: list[DshWebInstance] = []
        async with self._registry_lock:
            for key, inst in list(self._instances.items()):
                if not inst.alive() or (now - inst.last_active) >= self.idle_timeout_seconds:
                    self._instances.pop(key, None)
                    victims.append(inst)
        for inst in victims:
            log.info(
                "Reaping idle/exited DSH WebUI instance user=%s project=%s",
                inst.user_scope,
                inst.project_id,
            )
        await _terminate_many(victims)
        return len(victims)

    async def shutdown(self) -> None:
        """Terminate all running DSH WebUI instances cleanly on server exit."""
        async with self._registry_lock:
            self._global_epoch += 1
            victims = list(self._instances.values())
            self._instances.clear()
        await _terminate_many(victims)
