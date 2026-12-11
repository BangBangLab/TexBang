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
import signal
import subprocess
import tempfile
import time
from typing import AsyncIterator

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

try:
    import fcntl
    import pty
    import struct
    import termios

    HAVE_PTY = True
except ImportError:  # Windows
    HAVE_PTY = False

TERM_ROWS, TERM_COLS = 40, 200
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\x1b[()][B0]|[\x00-\x08\x0b\x0c\x0e-\x1f]")
URL_RE = re.compile(r"https://[^\s\"'<>]+")

ALREADY_SIGNING_IN = (
    "Another tab is already signing in. Finish there, or restart here."
)


class _PtyLogin:
    def __init__(self, scope_key: str, harness_id: str, auth_home: Path | None) -> None:
        self.scope_key = scope_key
        self.harness_id = harness_id
        self.auth_home = auth_home
        self.pid: int | None = None
        self.fd: int | None = None
        self.proc: subprocess.Popen | None = None
        self.buffer: list[str] = []
        self.urls: list[str] = []
        self.subscribers: set[asyncio.Queue] = set()
        self.finished = False
        self.finished_at: float | None = None
        self.pump_task: asyncio.Task | None = None
        self.temp_dir: Path | None = None
        self.url_capture_file: Path | None = None
        self.prepared: PreparedHarnessExec | None = None

    def publish(self, payload: dict) -> None:
        text = json.dumps(payload)
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(text)
            except asyncio.QueueFull:
                self.subscribers.discard(queue)

    def record_url(self, raw_url: str) -> None:
        clean = raw_url.strip().rstrip(".,)")
        if clean and clean not in self.urls:
            self.urls.append(clean)
            self.publish({"type": "url", "url": clean})

    def cleanup_temp(self) -> None:
        if self.prepared is not None:
            self.prepared.cleanup()
            self.prepared = None
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None
            self.url_capture_file = None


_ACTIVE: dict[tuple[str, str], _PtyLogin] = {}
_FINISHED_TTL_SECONDS = 600.0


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


def _is_host_claude(harness_id: str, scope_key: str, auth_home: Path | None) -> bool:
    return harness_id == "claude" and scope_key == "host" and auth_home is None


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
    scope_key: str = "host",
    auth_home: Path | None = None,
) -> dict:
    """Start an interactive PTY terminal login for `codex`, `agy`, or `claude`."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        return {"ok": False, "error": f"{spec.name} uses API key authentication only."}
    if _is_host_claude(harness_id, scope_key, auth_home):
        from nexttex import claude_auth

        return await claude_auth.start_login(console=console, restart=restart)

    _prune_stale_active()
    key = (scope_key, harness_id)
    running = _ACTIVE.get(key)
    if running is not None and not running.finished:
        if not restart:
            return {"ok": False, "busy": True, "error": ALREADY_SIGNING_IN}
        running.publish({"type": "replaced"})

    if not HAVE_PTY:
        return {
            "ok": False,
            "error": (
                f"Browser-driven login for {spec.name} requires a POSIX pseudo-terminal. "
                "Run the CLI login command in a terminal on the host machine."
            ),
        }

    binary = harness_binary(harness_id)
    if not binary:
        return {"ok": False, "error": f"{spec.name} CLI is not installed."}

    await cancel_login(harness_id, scope_key=scope_key, auth_home=auth_home)

    prepared, temp_dir, url_file = build_login_exec(
        harness_id,
        binary,
        console=console,
        auth_home=auth_home,
    )
    master, slave = pty.openpty()
    try:
        try:
            fcntl.ioctl(
                slave,
                termios.TIOCSWINSZ,
                struct.pack("HHHH", TERM_ROWS, TERM_COLS, 0, 0),
            )
        except OSError:
            pass
        proc = subprocess.Popen(
            prepared.argv,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=prepared.cwd,
            env=prepared.env,
            start_new_session=True,
            close_fds=True,
        )
    except BaseException:
        os.close(master)
        prepared.cleanup()
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    finally:
        os.close(slave)

    os.set_blocking(master, False)
    login = _PtyLogin(scope_key, harness_id, auth_home)
    login.pid = proc.pid
    login.fd = master
    login.proc = proc
    login.temp_dir = temp_dir
    login.url_capture_file = url_file
    login.prepared = prepared
    _ACTIVE[key] = login
    login.pump_task = asyncio.create_task(_pump(login))
    return {"ok": True}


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
                if login.proc is not None and login.proc.poll() is not None:
                    break
                continue
            if chunk is None:
                break
            _check_captured_url(login)
            text = ANSI.sub("", utf8_decoder.decode(chunk, final=False))
            if not text:
                continue
            login.buffer.append(text)
            pending += text
            login.publish({"type": "output", "text": text})

            match = URL_RE.search(pending)
            if match:
                login.record_url(match.group(0))
                pending = pending[match.end():]
    finally:
        try:
            loop.remove_reader(fd)
        except (OSError, ValueError):
            pass
        _check_captured_url(login)
        login.finished = True
        login.finished_at = time.monotonic()
        code = None
        if login.proc is not None:
            try:
                raw_code = await asyncio.to_thread(login.proc.wait)
                code = raw_code if raw_code >= 0 else 0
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
        st = await asyncio.to_thread(
            probe_harness,
            login.harness_id,
            include_version=False,
            auth_home=login.auth_home,
        )
        login.publish({
            "type": "done",
            "status": {
                "installed": st.installed,
                "loggedIn": st.account_logged_in,
                "accountLabel": st.account_label,
                "email": st.account_label,
            },
            "exitCode": code,
        })


async def send_input(
    harness_id: str,
    text: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
) -> dict:
    if _is_host_claude(harness_id, scope_key, auth_home):
        from nexttex import claude_auth

        return await claude_auth.send_input(text)
    login = _ACTIVE.get((scope_key, harness_id))
    if login is None or login.fd is None or login.finished:
        return {"ok": False, "error": "No sign-in is in progress."}
    payload = text if text.endswith("\n") else text + "\n"
    try:
        os.write(login.fd, payload.encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True}


async def stream(
    harness_id: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
) -> AsyncIterator[str]:
    if _is_host_claude(harness_id, scope_key, auth_home):
        from nexttex import claude_auth

        async for chunk in claude_auth.stream():
            yield chunk
        return
    login = _ACTIVE.get((scope_key, harness_id))
    if login is None:
        yield json.dumps({"type": "idle"})
        return
    queue: asyncio.Queue = asyncio.Queue(maxsize=256)
    login.subscribers.add(queue)
    try:
        if login.buffer:
            yield json.dumps({"type": "output", "text": "".join(login.buffer)})
        for url in list(login.urls):
            yield json.dumps({"type": "url", "url": url})
        if login.finished:
            st = await asyncio.to_thread(
                probe_harness,
                harness_id,
                include_version=False,
                auth_home=login.auth_home,
            )
            yield json.dumps({
                "type": "done",
                "status": {
                    "installed": st.installed,
                    "loggedIn": st.account_logged_in,
                    "accountLabel": st.account_label,
                    "email": st.account_label,
                },
            })
            return
        while True:
            yield await queue.get()
    finally:
        login.subscribers.discard(queue)


async def cancel_login(
    harness_id: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
) -> None:
    if _is_host_claude(harness_id, scope_key, auth_home):
        from nexttex import claude_auth

        await claude_auth.cancel_login()
        return
    login = _ACTIVE.pop((scope_key, harness_id), None)
    if login is None:
        return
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
    if login.pid:
        try:
            os.killpg(login.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                os.kill(login.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
    if login.proc is not None:
        try:
            await asyncio.to_thread(login.proc.wait, 5)
        except (OSError, subprocess.TimeoutExpired):
            try:
                login.proc.kill()
                await asyncio.to_thread(login.proc.wait, 2)
            except (OSError, subprocess.TimeoutExpired):
                pass
    if login.fd is not None:
        close_fd, login.fd = login.fd, None
        try:
            os.close(close_fd)
        except OSError:
            pass
    login.cleanup_temp()
    login.finished = True
    login.finished_at = time.monotonic()


def logout(
    harness_id: str,
    *,
    scope_key: str = "host",
    auth_home: Path | None = None,
) -> dict:
    """Clear stored account credentials for `harness_id` inside `auth_home` (or host)."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        return {"ok": False, "error": f"{spec.name} does not use account sign-in."}
    if os.environ.get(spec.fake_auth_env) == "1":
        st = probe_harness(harness_id, include_version=False, auth_home=auth_home)
        return {"ok": True, "status": st.to_public_dict()}

    binary = harness_binary(harness_id)
    if not binary:
        return {"ok": False, "error": f"{spec.name} CLI is not installed."}

    if _is_host_claude(harness_id, scope_key, auth_home):
        from nexttex import claude_auth

        return claude_auth.logout()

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
        if harness_id == "codex":
            try:
                res = subprocess.run(
                    [binary, "logout"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=20,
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

    st = probe_harness(harness_id, include_version=False, auth_home=auth_home)
    return {
        "ok": True,
        "status": {
            **st.to_public_dict(),
            "loggedIn": st.account_logged_in,
            "email": st.account_label,
        },
    }
