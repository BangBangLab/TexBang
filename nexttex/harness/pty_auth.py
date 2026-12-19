"""Per-user isolated PTY terminal login manager for account-based CLI harnesses.

Supports concurrent logins across multiple users by scoping every active login
to `(scope_key, harness_id)` and binding each user strictly to their own
isolated `auth_home` inside a hardened bubblewrap sandbox (zero access to
host `/root`, projects, `texbang.db`, `.env`, or other users' credentials).
"""

from __future__ import annotations

import asyncio
import codecs
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import AsyncIterator, Callable

from nexttex.harness._pty_core import (
    ANSI_RE as ANSI,
    HAVE_PTY,
    URL_RE,
    EventBroadcast,
    spawn_pty,
)
from nexttex.harness.registry import (
    agy_token_path,
    claude_config_dir,
    codex_home_dir,
    harness_binary,
    harness_spec,
    host_cli_env,
    probe_harness,
    resolve_real_binary,
)
from nexttex.harness.sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_login_exec
from nexttex.proctree import terminate_tree

TERM_ROWS, TERM_COLS = 40, 200
# Leave time for the browser's 15-minute approval window even if the tab
# disappears before it can send its cancellation request.
_GUIDED_LIFETIME_SECONDS = 16 * 60
_DEVICE_CODE = re.compile(r"(?<!\S)[A-Z0-9]{4}-[A-Z0-9]{4,5}(?!\S)")

ALREADY_SIGNING_IN = (
    "Another tab is already signing in. Finish there, or restart here."
)


class _PtyLogin(EventBroadcast):
    def __init__(
        self,
        scope_key: str,
        harness_id: str,
        auth_home: Path | None,
        *,
        status_resolver: Callable[[], dict] | None = None,
    ) -> None:
        super().__init__()
        self.scope_key = scope_key
        self.harness_id = harness_id
        self.auth_home = auth_home
        self.status_resolver = status_resolver
        self.pid: int | None = None
        self.fd: int | None = None
        self.proc: subprocess.Popen | None = None
        self.finished_at: float | None = None
        self.pump_task: asyncio.Task | None = None
        self.temp_dir: Path | None = None
        self.url_capture_file: Path | None = None
        self.prepared: PreparedHarnessExec | None = None
        self.cancelled: bool = False
        self.attempt: str | None = None
        self.device_code = ""
        self.submitted = False
        self.result: dict | None = None
        self.expiry: asyncio.TimerHandle | None = None

    def record_prompt(self, text: str) -> None:
        """Extract sign-in prompts without retaining terminal echoes in guided mode."""
        if self.submitted:
            return
        for match in URL_RE.finditer(text):
            self.record_url(match.group(0))
        if self.attempt and self.harness_id == "codex" and not self.device_code:
            code = _DEVICE_CODE.search(text)
            if code:
                self.device_code = code.group(0)
                self.publish({"type": "deviceCode", "code": self.device_code})

    def cleanup_temp(self) -> None:
        if self.expiry is not None:
            self.expiry.cancel()
            self.expiry = None
        if self.prepared is not None:
            self.prepared.cleanup()
            self.prepared = None
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None
            self.url_capture_file = None


_ACTIVE: dict[tuple[str, str], _PtyLogin] = {}
_KEY_LOCKS: dict[tuple[int, str, str], asyncio.Lock] = {}
_FINISHED_TTL_SECONDS = 600.0


def _lock_for(scope_key: str, harness_id: str) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, scope_key, harness_id)
    lock = _KEY_LOCKS.get(key)
    if lock is None:
        if len(_KEY_LOCKS) > 512:
            # Drop stale locks from previous event loops or idle scopes.
            for old in [k for k, v in list(_KEY_LOCKS.items()) if k[0] != loop_id and not v.locked()]:
                _KEY_LOCKS.pop(old, None)
        lock = _KEY_LOCKS[key] = asyncio.Lock()
    return lock


def _prune_stale_active() -> None:
    now = time.monotonic()
    stale = [
        k
        for k, entry in list(_ACTIVE.items())
        if entry.finished
        and entry.finished_at is not None
        and (now - entry.finished_at) >= _FINISHED_TTL_SECONDS
        and not entry.subscribers
    ]
    for k in stale:
        _ACTIVE.pop(k, None)


def _status_payload(
    harness_id: str,
    auth_home: Path | None,
    status_resolver: Callable[[], dict] | None = None,
) -> dict:
    if status_resolver is not None:
        return status_resolver()
    st = probe_harness(harness_id, include_version=False, auth_home=auth_home)
    return {
        "installed": st.installed,
        "loggedIn": st.account_logged_in,
        "accountLabel": st.account_label,
        "email": st.account_label,
    }


def build_agy_browser_capture(auth_home: Path | None) -> tuple[Path, Path, str]:
    """Create a private `BROWSER` helper script that captures OAuth URLs.

    When `auth_home` is set, the helper directory lives directly under
    `auth_home` so both the sandboxed process (`/opt/texbang-home/...`) and
    the host reader see the exact same `oauth.url` file.
    """
    if auth_home is not None:
        base = Path(auth_home).resolve()
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = f".texbang-login-{secrets.token_hex(6)}"
        temp_dir = base / name
        temp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        browser_env = f"{SANDBOX_HOME}/{name}/capture-browser.sh"
    else:
        temp_dir = Path(tempfile.mkdtemp(prefix="texbang-agy-login-"))
        os.chmod(temp_dir, 0o700)
        browser_env = str(temp_dir / "capture-browser.sh")

    url_file = temp_dir / "oauth.url"
    helper = temp_dir / "capture-browser.sh"
    helper.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        'DIR="$(dirname "$0")"\n'
        'printf "%s\\n" "$1" > "$DIR/oauth.url.tmp"\n'
        'mv -f "$DIR/oauth.url.tmp" "$DIR/oauth.url"\n'
        "exit 1\n",
        encoding="utf-8",
    )
    os.chmod(helper, 0o700)
    return temp_dir, url_file, browser_env


def build_login_exec(
    harness_id: str,
    binary: str,
    *,
    console: bool = False,
    guided: bool = False,
    auth_home: Path | None = None,
) -> tuple[PreparedHarnessExec, Path | None, Path | None]:
    """Prepare the sandboxed login command, optional temp dir, and URL capture file."""
    temp_dir: Path | None = None
    url_file: Path | None = None
    env_overrides: dict[str, str] = {"TERM": "xterm-256color"}

    if harness_id == "claude":
        argv = [binary, "auth", "login", "--console" if console else "--claudeai"]
    elif harness_id == "codex":
        argv = [binary, "login", "--device-auth"]
    elif harness_id == "agy":
        real_bin = resolve_real_binary("agy", binary) or binary
        if guided:
            argv = [real_bin, "login", "--no-browser"]
        else:
            temp_dir, url_file, browser_env = build_agy_browser_capture(auth_home)
            env_overrides["BROWSER"] = browser_env
            argv = [real_bin, "acp", "--login"]
    else:
        raise ValueError(f"Harness '{harness_id}' does not support account login.")

    try:
        prepared = prepare_harness_login_exec(
            harness_id,
            argv,
            auth_home=auth_home,
            env_overrides=env_overrides,
        )
    except BaseException:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return prepared, temp_dir, url_file


def _check_captured_url(login: _PtyLogin) -> None:
    if login.url_capture_file is None or not login.url_capture_file.is_file():
        return
    try:
        captured = login.url_capture_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return
    if captured.startswith("https://"):
        login.record_url(captured)


async def start_login(
    harness_id: str,
    *,
    console: bool = False,
    restart: bool = False,
    guided: bool = False,
    scope_key: str = "host",
    auth_home: Path | None = None,
    binary_resolver: Callable[[str], str | None] = harness_binary,
    busy_error: str = ALREADY_SIGNING_IN,
    status_resolver: Callable[[], dict] | None = None,
) -> dict:
    """Start an interactive PTY terminal login for `codex`, `agy`, or `claude`."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        return {"ok": False, "error": f"{spec.name} uses API key authentication only."}

    async with _lock_for(scope_key, harness_id):
        _prune_stale_active()
        key = (scope_key, harness_id)
        running = _ACTIVE.get(key)
        if running is not None and not running.finished and not restart:
            return {"ok": False, "busy": True, "error": busy_error}

        if not HAVE_PTY:
            return {
                "ok": False,
                "error": (
                    f"Browser-driven login for {spec.name} requires a POSIX pseudo-terminal. "
                    "Run the CLI login command in a terminal on the host machine."
                ),
            }

        binary = binary_resolver(harness_id)
        if not binary:
            return {"ok": False, "error": f"{spec.name} CLI is not installed."}

        if running and not running.finished:
            running.publish({"type": "replaced"})
        await _cancel_login_unlocked(harness_id, scope_key=scope_key)

        prepared, temp_dir, url_file = build_login_exec(
            harness_id,
            binary,
            console=console,
            guided=guided,
            auth_home=auth_home,
        )
        try:
            master, proc = spawn_pty(
                prepared.argv,
                cwd=prepared.cwd,
                env=prepared.env,
                cols=4096 if guided else TERM_COLS,
                rows=TERM_ROWS,
            )
        except BaseException:
            prepared.cleanup()
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise

        login = _PtyLogin(scope_key, harness_id, auth_home, status_resolver=status_resolver)
        if guided:
            login.attempt = secrets.token_hex(16)
            login.expiry = asyncio.get_running_loop().call_later(
                _GUIDED_LIFETIME_SECONDS,
                lambda: asyncio.create_task(cancel_login(
                    harness_id, scope_key=scope_key, attempt=login.attempt,
                )),
            )
        login.pid = proc.pid
        login.fd = master
        login.proc = proc
        login.temp_dir = temp_dir
        login.url_capture_file = url_file
        login.prepared = prepared
        _ACTIVE[key] = login
        login.pump_task = asyncio.create_task(_pump(login))
        return {"ok": True, "attempt": login.attempt} if guided else {"ok": True}


async def _pump(login: _PtyLogin) -> None:
    loop = asyncio.get_running_loop()
    reader: asyncio.Queue[bytes | None] = asyncio.Queue()
    fd = login.fd
    assert fd is not None
    utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def on_readable() -> None:
        try:
            chunk = os.read(fd, 8192)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:
            try:
                loop.remove_reader(fd)
            except (OSError, ValueError):
                pass
            reader.put_nowait(None)
            return
        reader.put_nowait(chunk)

    loop.add_reader(fd, on_readable)
    pending = ""
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(reader.get(), timeout=0.4)
            except asyncio.TimeoutError:
                _check_captured_url(login)
                if pending:
                    login.record_prompt(pending)
                    pending = ""
                if login.proc is not None and login.proc.poll() is not None:
                    break
                continue
            if chunk is None:
                break
            _check_captured_url(login)
            text = ANSI.sub("", utf8_decoder.decode(chunk, final=False))
            if not text:
                continue
            if not login.attempt:
                login.emit(text)
            if not login.submitted:
                # A PTY read may end halfway through a URL or a device code.
                # Wait for its line ending or a prompt with no more output.
                pending = (pending + text)[-32768:]
                end = max(pending.rfind("\n"), pending.rfind("\r")) + 1
                if end:
                    login.record_prompt(pending[:end])
                    pending = pending[end:]
    finally:
        if login.fd == fd:
            try:
                loop.remove_reader(fd)
            except (OSError, ValueError):
                pass
        if not login.cancelled:
            login.record_prompt(pending)
            _check_captured_url(login)
            code = None
            if login.proc is not None:
                try:
                    code = await asyncio.to_thread(login.proc.wait)
                except OSError:
                    pass
            elif login.pid:
                try:
                    _, raw = os.waitpid(login.pid, 0)
                    code = os.WEXITSTATUS(raw)
                except (ChildProcessError, OSError):
                    pass
            if login.fd is not None:
                close_fd, login.fd = login.fd, None
                try:
                    os.close(close_fd)
                except OSError:
                    pass
            login.cleanup_temp()
            status_dict = await asyncio.to_thread(
                _status_payload,
                login.harness_id,
                login.auth_home,
                login.status_resolver,
            )
            login.result = {
                "type": "done",
                "status": status_dict,
                "exitCode": code,
            }
            login.finished = True
            login.finished_at = time.monotonic()
            login.publish(login.result)


async def send_input(
    harness_id: str,
    text: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
    attempt: str | None = None,
) -> dict:
    login = _ACTIVE.get((scope_key, harness_id))
    if login is None or login.fd is None or login.finished or login.attempt != attempt:
        return {"ok": False, "error": "No sign-in is in progress."}
    if attempt and (
        login.harness_id == "codex" or login.submitted or not text.strip()
        or not text.isprintable() or len(text.encode("utf-8")) > 4094
    ):
        return {"ok": False, "error": "Expected a single authorization code."}
    payload = text if text.endswith("\n") else text + "\n"
    try:
        os.write(login.fd, payload.encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    if attempt:
        login.submitted = True
    return {"ok": True}


async def stream(
    harness_id: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
    attempt: str | None = None,
) -> AsyncIterator[str]:
    login = _ACTIVE.get((scope_key, harness_id))
    if login is None or login.attempt != attempt:
        yield json.dumps({"type": "idle"})
        return
    queue = login.subscribe()
    try:
        if login.buffer:
            yield json.dumps({"type": "output", "text": "".join(login.buffer)})
        for url in list(login.urls):
            yield json.dumps({"type": "url", "url": url})
        if login.device_code:
            yield json.dumps({"type": "deviceCode", "code": login.device_code})
        if login.result:
            yield json.dumps(login.result)
            return
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=20 if attempt else None)
            except asyncio.TimeoutError:
                # Device authentication can wait silently longer than a
                # reverse proxy's idle timeout.
                yield json.dumps({"type": "heartbeat"})
                continue
            yield event
            if json.loads(event)["type"] in ("replaced", "idle", "done"):
                return
    finally:
        login.unsubscribe(queue)


async def _cancel_login_unlocked(harness_id: str, *, scope_key: str = "host") -> None:
    login = _ACTIVE.pop((scope_key, harness_id), None)
    if login is None:
        return
    login.cancelled = True
    login.publish({"type": "idle"})
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if login.fd is not None and loop is not None:
        try:
            loop.remove_reader(login.fd)
        except (OSError, ValueError):
            pass
    if login.pump_task is not None and not login.pump_task.done():
        login.pump_task.cancel()
        try:
            await login.pump_task
        except (asyncio.CancelledError, Exception):
            pass
    if login.proc is not None:
        await terminate_tree(login.proc, graceful_timeout=5.0, hard_timeout=2.0)
    if login.fd is not None:
        close_fd, login.fd = login.fd, None
        try:
            os.close(close_fd)
        except OSError:
            pass
    login.cleanup_temp()
    login.finished = True
    login.finished_at = time.monotonic()


async def cancel_login(
    harness_id: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
    attempt: str | None = None,
    force: bool = False,
) -> None:
    async with _lock_for(scope_key, harness_id):
        login = _ACTIVE.get((scope_key, harness_id))
        if login is None or (not force and login.attempt != attempt):
            return
        await _cancel_login_unlocked(harness_id, scope_key=scope_key)


def logout(
    harness_id: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
    binary_resolver: Callable[[str], str | None] = harness_binary,
    status_resolver: Callable[[], dict] | None = None,
) -> dict:
    """Clear stored account credentials for `harness_id` inside `auth_home` (or host)."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        return {"ok": False, "error": f"{spec.name} does not use account sign-in."}
    if os.environ.get(spec.fake_auth_env) == "1":
        if status_resolver is not None:
            return {"ok": True, "status": status_resolver()}
        st = probe_harness(harness_id, include_version=False, auth_home=auth_home)
        return {"ok": True, "status": st.to_public_dict()}

    binary = binary_resolver(harness_id)
    if not binary:
        return {"ok": False, "error": f"{spec.name} CLI is not installed."}

    if auth_home is not None:
        # Per-user isolated logout: only ever mutate files inside this user's `auth_home`.
        if harness_id == "codex":
            try:
                (codex_home_dir(auth_home) / "auth.json").unlink(missing_ok=True)
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
        elif harness_id == "agy":
            try:
                agy_token_path(auth_home).unlink(missing_ok=True)
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
        elif harness_id == "claude":
            # Best-effort sandboxed server-side logout, then always remove local token files.
            try:
                prepared = prepare_harness_login_exec(
                    "claude",
                    [binary, "auth", "logout"],
                    auth_home=auth_home,
                )
                try:
                    subprocess.run(
                        prepared.argv,
                        capture_output=True,
                        cwd=prepared.cwd,
                        env=prepared.env,
                        timeout=10,
                        check=False,
                    )
                finally:
                    prepared.cleanup()
            except Exception:
                pass
            for target in (
                claude_config_dir(auth_home) / ".credentials.json",
                claude_config_dir(auth_home) / ".claude.json",
                Path(auth_home) / ".claude.json",
            ):
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
    else:
        env = host_cli_env(harness_id)
        if harness_id in ("codex", "claude"):
            logout_argv = [binary, "auth", "logout"] if harness_id == "claude" else [binary, "logout"]
            try:
                res = subprocess.run(
                    logout_argv,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=30 if harness_id == "claude" else 20,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return {"ok": False, "error": str(exc)}
            if res.returncode != 0:
                reason = (res.stderr or res.stdout or "").strip()
                return {"ok": False, "error": reason[:200] or "could not sign out"}
        elif harness_id == "agy":
            token_path = agy_token_path()
            try:
                token_path.unlink(missing_ok=True)
            except OSError as exc:
                return {"ok": False, "error": str(exc)}

    if status_resolver is not None:
        return {"ok": True, "status": status_resolver()}
    st = probe_harness(harness_id, include_version=False, auth_home=auth_home)
    return {
        "ok": True,
        "status": {
            **st.to_public_dict(),
            "loggedIn": st.account_logged_in,
            "email": st.account_label,
        },
    }
