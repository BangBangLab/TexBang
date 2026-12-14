"""Signing in to Claude from the browser.

The server is headless and is usually reached from a different machine, so
the login cannot assume a browser on the same box. `claude auth login` is an
interactive terminal program: it prints a verification URL, waits, and reads
a code back. This module runs it under a pseudo-terminal, streams what it
prints to the browser, and writes what the user pastes back to its stdin.

A pseudo-terminal rather than a pipe, because the CLI checks whether it is
talking to a terminal and behaves differently when it is not -- and because
it prints its prompts without a trailing newline, which a pipe would buffer
until the process exited.

Nothing here stores credentials. `claude` writes them where it always does,
and NextTex only ever asks it what the current state is.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import AsyncIterator

from .harness import pty_auth
from .harness._pty_core import (
    ANSI_RE as ANSI,
    HAVE_PTY,
    URL_RE as URL,
    EventBroadcast,
)
from .harness.registry import host_cli_env, probe_harness

# Enough to render the CLI's output without wrapping mid-URL.
TERM_ROWS, TERM_COLS = pty_auth.TERM_ROWS, pty_auth.TERM_COLS


# What an executable is called, in the order worth trying.  Windows needs
# the extension: `claude.exe` is what the official installer writes, and a
# bare "claude" matches nothing there.
_SUFFIXES = ("", ".exe", ".cmd", ".bat")


def claude_binary() -> str | None:
    """Where the Claude CLI is, or None if it is not on this machine."""
    stand_in = os.environ.get("NEXTTEX_CLAUDE_BINARY", "")
    if stand_in:
        return stand_in if os.path.exists(stand_in) else None
    found = shutil.which("claude")
    if found:
        return found
    home = os.path.expanduser("~")
    for rel_dir in ((".local", "bin"), (".npm-global", "bin"), (".pnpm",)):
        base = os.path.join(home, *rel_dir, "claude")
        for suffix in _SUFFIXES:
            if os.path.exists(base + suffix):
                return base + suffix
    return None


# The old private name, kept because tests and callers reference it.
_claude = claude_binary


def status(*, auth_home: Path | None = None) -> dict:
    """What `claude auth status` reports, as structured data.

    When `auth_home` is given (multi-user mode), probes strictly inside that
    user's isolated auth directory and never touches host credentials.
    """
    if os.environ.get("NEXTTEX_FAKE_CLAUDE_AUTH") == "1":
        return {"installed": True, "loggedIn": True,
                "email": "tests@example.invalid", "plan": "test"}
    if auth_home is not None:
        st = probe_harness("claude", include_version=False, auth_home=auth_home)
        return {
            "installed": st.installed,
            "loggedIn": st.account_logged_in,
            "accountLabel": st.account_label,
            "email": st.account_label,
            "reason": st.reason,
        }
    binary = _claude()
    if not binary:
        return {"installed": False, "loggedIn": False,
                "reason": "The Claude CLI is not installed."}
    try:
        result = subprocess.run(
            [binary, "auth", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=host_cli_env("claude"),
            timeout=30,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return {"installed": True, "loggedIn": False, "reason": str(exc)}

    text = (result.stdout or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {
            "installed": True,
            "loggedIn": "not logged in" not in text.lower() and bool(text),
            "raw": text[:400],
        }
    return {"installed": True, **data}


#: What a second tab is told while a sign-in is already running.
ALREADY_SIGNING_IN = (
    "Another tab is signing in to Claude. Finish there, or start again "
    "here, which stops that one."
)


async def start_login(console: bool = False, restart: bool = False) -> dict:
    """Launch `claude auth login` under a pseudo-terminal via `pty_auth`."""
    if not HAVE_PTY:
        return {
            "ok": False,
            "error": (
                "Signing in from the browser needs a pseudo-terminal, which "
                "Windows does not have. Run `claude auth login` in a terminal "
                "once, then reload this page, or use an OpenAI key instead."
            ),
        }
    return await pty_auth.start_login(
        "claude",
        console=console,
        restart=restart,
        scope_key="host",
        auth_home=None,
        binary_resolver=lambda _h: _claude(),
        busy_error=ALREADY_SIGNING_IN,
        status_resolver=status,
    )


async def send_input(text: str) -> dict:
    """Type something into the running login, as the user would."""
    return await pty_auth.send_input("claude", text, scope_key="host", auth_home=None)


async def stream() -> AsyncIterator[str]:
    """The login's output, from the beginning, as it happens."""
    async for chunk in pty_auth.stream("claude", scope_key="host", auth_home=None):
        yield chunk


async def cancel_login() -> None:
    await pty_auth.cancel_login("claude", scope_key="host", auth_home=None)


# ---------------------------------------------------------------------------
# Installing the CLI from inside the app


class _Install(EventBroadcast):
    """One CLI install in flight."""

    def __init__(self) -> None:
        super().__init__()
        self.ok: bool | None = None


_installing: _Install | None = None


async def start_install() -> dict:
    """Fetch and run the Claude CLI installer, streaming what it says."""
    global _installing

    if _claude():
        return {"ok": True, "installed": True, "status": status()}
    if _installing is not None and not _installing.finished:
        return {"ok": True, "running": True}
    install = _Install()
    _installing = install
    asyncio.get_running_loop().create_task(_run_install(install))
    return {"ok": True, "running": True}


async def _run_install(install: _Install) -> None:
    import tempfile

    from .install.steps import (
        claude_install_command,
        claude_install_url,
        claude_script_name,
        fetch,
    )
    from .install.ui import child_env

    platform = "windows" if os.name == "nt" else "posix"
    try:
        with tempfile.TemporaryDirectory() as work:
            script = Path(work) / claude_script_name(platform)
            install.emit("Downloading the installer...\n")
            error = await asyncio.to_thread(
                fetch, claude_install_url(platform), script
            )
            if error:
                install.emit(error + "\n")
                _finish_install(install, ok=False)
                return
            argv = claude_install_command(platform, script)
            install.emit("Running it...\n")
            process = await asyncio.create_subprocess_exec(
                *argv,
                env=child_env(argv),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            assert process.stdout is not None
            while True:
                chunk = await process.stdout.readline()
                if not chunk:
                    break
                install.emit(chunk.decode("utf-8", "replace"))
            code = await process.wait()
    except (OSError, asyncio.CancelledError) as exc:
        install.emit(f"{exc}\n")
        _finish_install(install, ok=False)
        return
    _finish_install(install, ok=code == 0 and bool(_claude()))


def _finish_install(install: _Install, *, ok: bool) -> None:
    install.finished = True
    install.ok = ok
    if ok:
        install.publish({"type": "done", "ok": True, "status": status()})
    else:
        install.publish({
            "type": "done",
            "ok": False,
            "error": "The Claude CLI did not install. You can install it "
                     "yourself from https://claude.ai/download, or choose "
                     "OpenAI or no agent.",
        })


async def install_stream() -> AsyncIterator[str]:
    """The installer's output, from the beginning, as it happens."""
    install = _installing
    if install is None:
        yield json.dumps({"type": "idle"})
        return
    queue = install.subscribe()
    try:
        if install.buffer:
            yield json.dumps({"type": "output", "text": "".join(install.buffer)})
        if install.finished:
            yield json.dumps({"type": "done", "ok": bool(install.ok),
                              "status": status() if install.ok else None})
            return
        while True:
            yield await queue.get()
    finally:
        install.unsubscribe(queue)


def logout() -> dict:
    return pty_auth.logout(
        "claude",
        scope_key="host",
        auth_home=None,
        binary_resolver=lambda _h: _claude(),
        status_resolver=status,
    )
