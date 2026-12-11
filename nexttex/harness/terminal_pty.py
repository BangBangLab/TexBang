"""Bidirectional WebSocket <-> sandboxed POSIX PTY bridge for interactive CLIs.

Command assembly lives in `nexttex/harness/cli_exec.py` and the interactive DSH
REPL lives in `nexttex/harness/dsh_repl.py`. This module owns the pure async PTY
bridge and re-exports `build_login_terminal_exec` / `build_project_cli_exec`.

Wire protocol over WebSocket:
- Server -> Client:
  - binary frame: raw PTY output bytes (ANSI/UTF-8 TUI stream for xterm.js)
  - text frame (JSON): control events `{"type": "url", "url": "..."}`,
    `{"type": "exit", "code": 0}`, `{"type": "error", "message": "..."}`
- Client -> Server:
  - binary frame: raw keyboard/paste bytes forwarded to PTY stdin
  - text frame: JSON `{"type": "resize", "cols": 100, "rows": 30}` or plain
    text input forwarded to PTY stdin
"""

from __future__ import annotations

import asyncio
import codecs
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from typing import Any, Awaitable, Callable

from nexttex.harness import cli_exec
from nexttex.harness.dsh_repl import DSH_REPL_MJS as _DSH_REPL_MJS
from nexttex.harness.registry import harness_binary
from nexttex.harness.sandbox_exec import PreparedHarnessExec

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

_PTY_QUEUE_MAX = 256
_PTY_HIGH_WATER = 192
_PTY_LOW_WATER = 64

__all__ = [
    "ANSI_RE",
    "DEFAULT_COLS",
    "DEFAULT_ROWS",
    "HAVE_PTY",
    "URL_RE",
    "_DSH_REPL_MJS",
    "build_login_terminal_exec",
    "build_project_cli_exec",
    "harness_binary",
    "serve_pty_websocket",
]


def _set_pty_size(fd: int, cols: int, rows: int) -> None:
    if not HAVE_PTY:
        return
    safe_cols = max(20, min(400, int(cols)))
    safe_rows = max(6, min(160, int(rows)))
    try:
        fcntl.ioctl(
            fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", safe_rows, safe_cols, 0, 0),
        )
    except OSError:
        pass


def build_login_terminal_exec(
    harness_id: str,
    *,
    auth_home: Path | None,
    console: bool = False,
) -> tuple[PreparedHarnessExec, Path | None, Path | None]:
    """Prepare a sandboxed interactive CLI login process for one user."""
    return cli_exec.build_login_terminal_exec(
        harness_id,
        auth_home=auth_home,
        console=console,
        binary_resolver=harness_binary,
    )


def build_project_cli_exec(
    harness_id: str,
    *,
    project_root: Path,
    state_dir: Path,
    auth_mode: str,
    auth_home: Path | None,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
) -> PreparedHarnessExec:
    """Prepare a project-scoped interactive TUI CLI inside hardened `bwrap`."""
    return cli_exec.build_project_cli_exec(
        harness_id,
        project_root=project_root,
        state_dir=state_dir,
        auth_mode=auth_mode,
        auth_home=auth_home,
        api_key=api_key,
        base_url=base_url,
        model=model,
        binary_resolver=harness_binary,
    )


async def _write_all_pty(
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


async def serve_pty_websocket(
    websocket: Any,
    prepared: PreparedHarnessExec,
    *,
    cols: int = DEFAULT_COLS,
    rows: int = DEFAULT_ROWS,
    temp_dir: Path | None = None,
    url_capture_file: Path | None = None,
    on_exit: Callable[[int | None], Awaitable[dict[str, Any] | None]] | None = None,
) -> None:
    """Attach an accepted WebSocket to a sandboxed PTY subprocess until close or exit."""
    await websocket.accept()
    if not HAVE_PTY:
        await websocket.send_text(
            json.dumps({
                "type": "error",
                "message": "Interactive CLI terminal requires POSIX PTY support (Linux/macOS).",
            })
        )
        await websocket.close(code=1011)
        prepared.cleanup()
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return

    master, slave = pty.openpty()
    slave_open = True
    _set_pty_size(slave, cols, rows)
    proc: subprocess.Popen | None = None
    try:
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
    except BaseException as exc:
        try:
            os.close(master)
        except OSError:
            pass
        prepared.cleanup()
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        if not isinstance(exc, asyncio.CancelledError):
            try:
                await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
                await websocket.close(code=1011)
            except Exception:
                pass
            return
        raise
    finally:
        if slave_open:
            slave_open = False
            try:
                os.close(slave)
            except OSError:
                pass

    os.set_blocking(master, False)
    loop = asyncio.get_running_loop()
    pty_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=_PTY_QUEUE_MAX)
    seen_urls: set[str] = set()
    url_tail = ""
    closed = False
    reader_active = False
    eof_reached = False
    utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    write_lock = asyncio.Lock()

    def _stop_reader() -> None:
        nonlocal reader_active
        if not reader_active:
            return
        reader_active = False
        try:
            loop.remove_reader(master)
        except (OSError, ValueError):
            pass

    def _start_reader() -> None:
        nonlocal reader_active
        if reader_active or eof_reached:
            return
        reader_active = True
        loop.add_reader(master, on_readable)

    def on_readable() -> None:
        nonlocal eof_reached
        try:
            chunk = os.read(master, 8192)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:
            eof_reached = True
            _stop_reader()
            try:
                pty_queue.put_nowait(None)
            except asyncio.QueueFull:
                try:
                    pty_queue.get_nowait()
                    pty_queue.put_nowait(None)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
            return
        try:
            pty_queue.put_nowait(chunk)
        except asyncio.QueueFull:
            _stop_reader()
            return
        if pty_queue.qsize() >= _PTY_HIGH_WATER:
            _stop_reader()

    _start_reader()

    async def maybe_emit_url(raw_url: str) -> None:
        clean = raw_url.strip().rstrip(".,)")
        if clean and clean not in seen_urls:
            seen_urls.add(clean)
            try:
                await websocket.send_text(json.dumps({"type": "url", "url": clean}))
            except Exception:
                pass

    async def check_capture_file() -> None:
        if url_capture_file is None or not url_capture_file.is_file():
            return
        try:
            captured = url_capture_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return
        if captured.startswith("https://"):
            await maybe_emit_url(captured)

    async def pty_to_ws() -> None:
        nonlocal url_tail
        while True:
            try:
                chunk = await asyncio.wait_for(pty_queue.get(), timeout=0.4)
            except asyncio.TimeoutError:
                await check_capture_file()
                if proc.poll() is not None and pty_queue.empty():
                    break
                continue
            if not reader_active and not eof_reached and pty_queue.qsize() <= _PTY_LOW_WATER:
                _start_reader()
            if chunk is None:
                break
            await check_capture_file()
            await websocket.send_bytes(chunk)
            decoded = utf8_decoder.decode(chunk, final=False)
            plain = ANSI_RE.sub("", decoded)
            if plain:
                url_tail = (url_tail + plain)[-2048:]
                for match in URL_RE.finditer(url_tail):
                    await maybe_emit_url(match.group(0))
                if seen_urls:
                    url_tail = url_tail[-256:]

    async def write_stdin(payload: bytes) -> None:
        if not payload:
            return
        async with write_lock:
            await _write_all_pty(loop, master, payload)

    async def ws_to_pty() -> None:
        while True:
            msg = await websocket.receive()
            msg_type = msg.get("type")
            if msg_type == "websocket.disconnect":
                return
            raw_bytes = msg.get("bytes")
            if raw_bytes:
                try:
                    await write_stdin(raw_bytes)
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
                        _set_pty_size(
                            master,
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
                            await write_stdin(data.encode("utf-8"))
                        except OSError:
                            return
                    continue
            try:
                await write_stdin(text.encode("utf-8"))
            except OSError:
                return

    out_task = asyncio.create_task(pty_to_ws())
    in_task = asyncio.create_task(ws_to_pty())
    exit_code: int | None = None
    try:
        done, pending = await asyncio.wait(
            {out_task, in_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in pending:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        for task in done:
            try:
                await task
            except Exception:
                pass
    finally:
        # Nested try/finally guarantees fd removal, close, and staging cleanup
        # even if this coroutine is cancelled again while waiting on `proc`.
        try:
            _stop_reader()
            try:
                loop.remove_writer(master)
            except (OSError, ValueError):
                pass
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                try:
                    exit_code = await asyncio.to_thread(proc.wait, 3)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    try:
                        exit_code = await asyncio.to_thread(proc.wait, 2)
                    except subprocess.TimeoutExpired:
                        exit_code = -9
            else:
                exit_code = proc.returncode
        finally:
            _stop_reader()
            try:
                loop.remove_writer(master)
            except (OSError, ValueError):
                pass
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            try:
                os.close(master)
            except OSError:
                pass
            prepared.cleanup()
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)

        extra: dict[str, Any] | None = None
        if on_exit is not None:
            try:
                extra = await on_exit(exit_code)
            except Exception:
                extra = None
        if not closed:
            try:
                payload: dict[str, Any] = {"type": "exit", "code": exit_code}
                if extra:
                    payload.update(extra)
                await websocket.send_text(json.dumps(payload))
            except Exception:
                pass
            try:
                await websocket.close()
            except Exception:
                pass
