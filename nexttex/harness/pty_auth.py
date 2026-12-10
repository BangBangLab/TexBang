"""Unified PTY terminal login manager for account-based CLI harnesses (`codex`, `agy`, `claude`).

Headless server deployments run CLIs without a local browser. This module drives
each CLI's interactive terminal login under a pseudo-terminal, streams output to
admin browsers over SSE, extracts verification / OAuth URLs (using a lightweight
`BROWSER` capture hook for `agy` so long Google OAuth URLs are never wrapped),
accepts authorization codes pasted by the admin, and cleanly cancels or signs out.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
from typing import AsyncIterator

from nexttex.harness.registry import (
    agy_token_path,
    apply_proxy_env,
    harness_binary,
    harness_spec,
    probe_harness,
    resolve_real_binary,
)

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
    def __init__(self, harness_id: str) -> None:
        self.harness_id = harness_id
        self.pid: int | None = None
        self.fd: int | None = None
        self.proc: subprocess.Popen | None = None
        self.buffer: list[str] = []
        self.urls: list[str] = []
        self.subscribers: set[asyncio.Queue] = set()
        self.finished = False
        self.temp_dir: Path | None = None
        self.url_capture_file: Path | None = None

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
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None
            self.url_capture_file = None


_ACTIVE: dict[str, _PtyLogin] = {}


def _build_login_command(
    harness_id: str,
    binary: str,
    *,
    console: bool = False,
) -> tuple[list[str], dict[str, str], Path | None, Path | None]:
    env = apply_proxy_env(dict(os.environ), harness_id)
    env["TERM"] = "xterm-256color"
    temp_dir: Path | None = None
    url_file: Path | None = None

    if harness_id == "claude":
        argv = [binary, "auth", "login", "--console" if console else "--claudeai"]
        return argv, env, None, None

    if harness_id == "codex":
        argv = [binary, "login", "--device-auth"]
        return argv, env, None, None

    if harness_id == "agy":
        real_bin = resolve_real_binary("agy", binary) or binary
        temp_dir = Path(tempfile.mkdtemp(prefix="texbang-agy-login-"))
        os.chmod(temp_dir, 0o700)
        url_file = temp_dir / "oauth.url"
        helper = temp_dir / "capture-browser.sh"
        helper.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            f'printf "%s\\n" "$1" > "{url_file.as_posix()}.tmp"\n'
            f'mv -f "{url_file.as_posix()}.tmp" "{url_file.as_posix()}"\n'
            "exit 1\n",
            encoding="utf-8",
        )
        os.chmod(helper, 0o700)
        env["BROWSER"] = str(helper)
        argv = [real_bin, "acp", "--login"]
        return argv, env, temp_dir, url_file

    raise ValueError(f"Harness '{harness_id}' does not support account login.")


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
) -> dict:
    """Start an interactive PTY terminal login for `codex`, `agy`, or `claude`."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        return {"ok": False, "error": f"{spec.name} uses API key authentication only."}
    if harness_id == "claude":
        from nexttex import claude_auth

        return await claude_auth.start_login(console=console, restart=restart)

    running = _ACTIVE.get(harness_id)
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

    await cancel_login(harness_id)

    argv, env, temp_dir, url_file = _build_login_command(harness_id, binary, console=console)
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
            argv,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    except BaseException:
        os.close(master)
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    finally:
        os.close(slave)

    os.set_blocking(master, False)
    login = _PtyLogin(harness_id)
    login.pid = proc.pid
    login.fd = master
    login.proc = proc
    login.temp_dir = temp_dir
    login.url_capture_file = url_file
    _ACTIVE[harness_id] = login
    asyncio.create_task(_pump(login))
    return {"ok": True}


async def _pump(login: _PtyLogin) -> None:
    loop = asyncio.get_running_loop()
    reader: asyncio.Queue[bytes | None] = asyncio.Queue()
    fd = login.fd
    assert fd is not None

    def on_readable() -> None:
        try:
            chunk = os.read(fd, 8192)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        reader.put_nowait(chunk or None)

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
            text = ANSI.sub("", chunk.decode("utf-8", errors="replace"))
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
        st = await asyncio.to_thread(probe_harness, login.harness_id, include_version=False)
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


async def send_input(harness_id: str, text: str) -> dict:
    if harness_id == "claude":
        from nexttex import claude_auth

        return await claude_auth.send_input(text)
    login = _ACTIVE.get(harness_id)
    if login is None or login.fd is None or login.finished:
        return {"ok": False, "error": "No sign-in is in progress."}
    payload = text if text.endswith("\n") else text + "\n"
    try:
        os.write(login.fd, payload.encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True}


async def stream(harness_id: str) -> AsyncIterator[str]:
    if harness_id == "claude":
        from nexttex import claude_auth

        async for chunk in claude_auth.stream():
            yield chunk
        return
    login = _ACTIVE.get(harness_id)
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
            st = await asyncio.to_thread(probe_harness, harness_id, include_version=False)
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


async def cancel_login(harness_id: str) -> None:
    if harness_id == "claude":
        from nexttex import claude_auth

        await claude_auth.cancel_login()
        return
    login = _ACTIVE.pop(harness_id, None)
    if login is None:
        return
    if login.pid:
        try:
            os.kill(login.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    if login.fd is not None:
        close_fd, login.fd = login.fd, None
        try:
            os.close(close_fd)
        except OSError:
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
    login.cleanup_temp()
    login.finished = True


def logout(harness_id: str) -> dict:
    """Clear stored host account credentials for `harness_id`."""
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        return {"ok": False, "error": f"{spec.name} does not use account sign-in."}
    if os.environ.get(spec.fake_auth_env) == "1":
        st = probe_harness(harness_id, include_version=False)
        return {"ok": True, "status": st.to_public_dict()}

    binary = harness_binary(harness_id)
    if not binary:
        return {"ok": False, "error": f"{spec.name} CLI is not installed."}

    env = apply_proxy_env(dict(os.environ), harness_id)
    if harness_id == "claude":
        from nexttex import claude_auth

        return claude_auth.logout()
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

    st = probe_harness(harness_id, include_version=False)
    return {
        "ok": True,
        "status": {
            **st.to_public_dict(),
            "loggedIn": st.account_logged_in,
            "email": st.account_label,
        },
    }
