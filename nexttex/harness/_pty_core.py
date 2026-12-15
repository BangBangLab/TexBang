"""Shared POSIX PTY primitives and bounded event broadcast for CLI harnesses."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import signal
import subprocess
from typing import Any

from nexttex.proctree import signal_tree

try:
    import fcntl
    import pty
    import struct
    import termios

    HAVE_PTY = True
except ImportError:  # Windows
    HAVE_PTY = False

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\x1b[()][B0]|[\x00-\x08\x0b\x0c\x0e-\x1f]"
)
URL_RE = re.compile(r"https://[^\s\"'<>]+")
DEFAULT_COLS = 100
DEFAULT_ROWS = 28


def set_pty_winsize(
    fd: int,
    cols: int,
    rows: int,
    *,
    notify_pid: int | None = None,
    min_cols: int = 20,
    max_cols: int = 400,
    min_rows: int = 6,
    max_rows: int = 160,
) -> None:
    """Apply clamped window dimensions (`TIOCSWINSZ`) to a POSIX PTY fd and
    optionally deliver `SIGWINCH` across `notify_pid`'s process tree."""
    if not HAVE_PTY:
        return
    safe_cols = max(min_cols, min(max_cols, int(cols)))
    safe_rows = max(min_rows, min(max_rows, int(rows)))
    try:
        fcntl.ioctl(
            fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", safe_rows, safe_cols, 0, 0),
        )
    except OSError:
        return
    if notify_pid and notify_pid > 0 and hasattr(signal, "SIGWINCH"):
        signal_tree(notify_pid, signal.SIGWINCH)


def spawn_pty(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    cols: int = 100,
    rows: int = 28,
) -> tuple[int, subprocess.Popen]:
    """Open a POSIX PTY pair, size the slave, spawn `argv` in a new session, and return `(master_fd, proc)`."""
    if not HAVE_PTY:
        raise RuntimeError("POSIX PTY support is unavailable on this platform.")
    master, slave = pty.openpty()
    try:
        set_pty_winsize(slave, cols, rows)
        proc = subprocess.Popen(
            argv,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    except BaseException:
        try:
            os.close(master)
        except OSError:
            pass
        raise
    finally:
        try:
            os.close(slave)
        except OSError:
            pass
    os.set_blocking(master, False)
    return master, proc


async def write_all_pty(
    loop: asyncio.AbstractEventLoop,
    fd: int,
    data: bytes,
) -> None:
    """Write all bytes to a non-blocking PTY master fd using `add_writer` backpressure."""
    view = memoryview(data)
    offset = 0
    total = len(view)
    while offset < total:
        try:
            written = os.write(fd, view[offset:])
        except BlockingIOError:
            ready: asyncio.Future[None] = loop.create_future()

            def _on_writable() -> None:
                if not ready.done():
                    ready.set_result(None)

            loop.add_writer(fd, _on_writable)
            try:
                await ready
            finally:
                try:
                    loop.remove_writer(fd)
                except (OSError, ValueError):
                    pass
            continue
        if written <= 0:
            raise OSError("PTY master closed during write")
        offset += written


class EventBroadcast:
    """Buffered JSON event broadcaster shared by PTY login and installer streams."""

    def __init__(self, *, max_queue: int = 256) -> None:
        self.buffer: list[str] = []
        self.urls: list[str] = []
        self.subscribers: set[asyncio.Queue[str]] = set()
        self.finished: bool = False
        self._max_queue = max_queue

    def publish(self, payload: dict[str, Any]) -> None:
        text = json.dumps(payload)
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(text)
            except asyncio.QueueFull:
                self.subscribers.discard(queue)

    def emit(self, text: str) -> None:
        self.buffer.append(text)
        self.publish({"type": "output", "text": text})

    def record_url(self, raw_url: str) -> bool:
        clean = raw_url.strip().rstrip(".,)")
        if clean and clean not in self.urls:
            self.urls.append(clean)
            self.publish({"type": "url", "url": clean})
            return True
        return False

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._max_queue)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self.subscribers.discard(queue)
