"""Bidirectional WebSocket <-> sandboxed POSIX PTY bridge for interactive CLIs.

Serves two strictly isolated browser terminal experiences using one shared engine:
1. Per-user account sign-in CLI (`build_login_terminal_exec`): runs the CLI's
   native interactive login inside a hardened `bwrap` sandbox bound ONLY to
   that single user's `auth_home`.
2. Project-scoped interactive Coding Agent CLI (`build_project_cli_exec`):
   runs `codex`, `agy`, `claude`, or `dsh` interactively inside a hardened
   `bwrap` sandbox bound ONLY to the active project folder and the calling
   user's own staged credentials / API key.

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
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from typing import Any, Awaitable, Callable

from nexttex.harness.codex_adapter import build_codex_api_config
from nexttex.harness.dsh_adapter import build_dsh_patch_yaml
from nexttex.harness.pty_auth import build_login_exec
from nexttex.harness.registry import harness_binary, harness_spec
from nexttex.harness.sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec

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
    spec = harness_spec(harness_id)
    if not spec.supports_account:
        raise ValueError(f"{spec.name} uses API key authentication only.")
    binary = harness_binary(harness_id)
    if not binary:
        raise FileNotFoundError(f"{spec.name} CLI is not installed on this server.")
    return build_login_exec(harness_id, binary, console=console, auth_home=auth_home)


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
    spec = harness_spec(harness_id)
    binary = harness_binary(harness_id)
    if not binary:
        raise FileNotFoundError(f"{spec.name} CLI is not installed on this server.")

    clean_key = (api_key or "").strip()
    clean_base = (base_url or "").strip()
    clean_model = (model or "").strip()

    effective_mode = auth_mode
    if not spec.supports_account:
        effective_mode = "api_key"
    elif not spec.supports_api_key:
        effective_mode = "account"
    elif effective_mode not in ("account", "api_key"):
        effective_mode = "api_key" if (clean_key or clean_base) else "account"

    staging_files: dict[str, bytes] = {}
    env_overrides: dict[str, str] = {
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
    }
    extra_rw: dict[Path, str] = {}

    if harness_id == "codex":
        argv = [
            binary,
            "--cd",
            str(Path(project_root).resolve()),
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        if clean_model:
            argv.extend(["--model", clean_model])
        env_overrides["CODEX_HOME"] = f"{SANDBOX_HOME}/.codex"
        if effective_mode == "api_key":
            staging_files[".codex/config.toml"] = build_codex_api_config(
                base_url=clean_base,
                model=clean_model,
            )
            if clean_key:
                env_overrides["OPENAI_API_KEY"] = clean_key
                env_overrides["CODEX_API_KEY"] = clean_key
                staging_files[".codex/auth.json"] = json.dumps(
                    {"OPENAI_API_KEY": clean_key}
                ).encode("utf-8")
        sessions_dir = Path(state_dir).resolve() / "harness-state" / "codex-sessions"
        extra_rw[sessions_dir] = f"{SANDBOX_HOME}/.codex/sessions"

    elif harness_id == "agy":
        argv = [binary]
        if clean_model:
            argv.extend(["--model", clean_model])

    elif harness_id == "claude":
        argv = [binary]
        if clean_model:
            argv.extend(["--model", clean_model])
        env_overrides["CLAUDE_CONFIG_DIR"] = f"{SANDBOX_HOME}/.claude"
        if effective_mode == "api_key":
            if clean_key:
                env_overrides["ANTHROPIC_API_KEY"] = clean_key
            if clean_base:
                env_overrides["ANTHROPIC_BASE_URL"] = clean_base.rstrip("/")
        claude_projects = Path(state_dir).resolve() / "harness-state" / "claude-projects"
        extra_rw[claude_projects] = f"{SANDBOX_HOME}/.claude/projects"

    elif harness_id == "dsh":
        effective_base = (clean_base or spec.default_base_url).strip().rstrip("/")
        staging_files[".dsh/cordis.patch.yml"] = build_dsh_patch_yaml(
            base_url=effective_base,
            model=clean_model,
        )
        env_overrides["DSH_HOME"] = f"{SANDBOX_HOME}/.dsh"
        env_overrides["DEEPSEEK_API_KEY"] = clean_key or "local"
        if effective_base:
            env_overrides["DEEPSEEK_BASE_URL"] = effective_base
        # `@deepseek-ai/dsh` npm distribution ships `headless` and `acp` profiles
        # rather than a built-in `tui` profile; provide a clean interactive REPL
        # loop over `dsh --profile headless` inside the same sandbox.
        repl_script = (
            "#!/bin/sh\n"
            "printf '\\033[1;36mDSH Interactive CLI\\033[0m (type your prompt, Ctrl+D to exit)\\n'\n"
            "while printf '\\033[1;33mdsh> \\033[0m'; IFS= read -r line; do\n"
            "  [ -z \"$line\" ] && continue\n"
            "  case \"$line\" in\n"
            "    exit|quit|/exit|/quit) break ;;\n"
            "  esac\n"
            f"  \"{binary}\" --profile headless \"$line\" || true\n"
            "  printf '\\n'\n"
            "done\n"
        ).encode("utf-8")
        staging_files[".dsh/dsh-cli-repl.sh"] = repl_script
        argv = ["/bin/sh", f"{SANDBOX_HOME}/.dsh/dsh-cli-repl.sh"]

    else:
        raise ValueError(f"Unsupported CLI harness: {harness_id}")

    extra_ro: list[Path] = []
    if harness_id == "dsh":
        resolved_dsh = Path(binary).resolve()
        if not str(resolved_dsh).startswith("/usr/"):
            extra_ro.append(resolved_dsh.parent)

    return prepare_harness_exec(
        harness_id,
        argv,
        project_root=project_root,
        auth_mode=effective_mode,
        auth_home=auth_home,
        staging_files=staging_files,
        env_overrides=env_overrides,
        extra_ro_paths=extra_ro,
        extra_rw_bindings=extra_rw,
    )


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
        os.close(master)
        os.close(slave)
        prepared.cleanup()
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
        await websocket.close(code=1011)
        return
    finally:
        try:
            os.close(slave)
        except OSError:
            pass

    os.set_blocking(master, False)
    loop = asyncio.get_running_loop()
    pty_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)
    seen_urls: set[str] = set()
    url_tail = ""
    closed = False

    def on_readable() -> None:
        try:
            chunk = os.read(master, 8192)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        try:
            pty_queue.put_nowait(chunk or None)
        except asyncio.QueueFull:
            pass

    loop.add_reader(master, on_readable)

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
                if proc.poll() is not None:
                    break
                continue
            if chunk is None:
                break
            await check_capture_file()
            await websocket.send_bytes(chunk)
            plain = ANSI_RE.sub("", chunk.decode("utf-8", errors="replace"))
            if plain:
                url_tail = (url_tail + plain)[-2048:]
                for match in URL_RE.finditer(url_tail):
                    await maybe_emit_url(match.group(0))
                if seen_urls:
                    url_tail = url_tail[-256:]

    async def ws_to_pty() -> None:
        while True:
            msg = await websocket.receive()
            msg_type = msg.get("type")
            if msg_type == "websocket.disconnect":
                return
            raw_bytes = msg.get("bytes")
            if raw_bytes:
                try:
                    os.write(master, raw_bytes)
                except OSError:
                    return
                continue
            text = msg.get("text")
            if not text:
                continue
            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict) and parsed.get("type") == "resize":
                        _set_pty_size(
                            master,
                            int(parsed.get("cols") or DEFAULT_COLS),
                            int(parsed.get("rows") or DEFAULT_ROWS),
                        )
                        continue
                    if isinstance(parsed, dict) and parsed.get("type") == "input":
                        data = str(parsed.get("data") or "")
                        if data:
                            os.write(master, data.encode("utf-8"))
                        continue
                except (ValueError, TypeError, OSError):
                    pass
            try:
                os.write(master, text.encode("utf-8"))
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
        try:
            loop.remove_reader(master)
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
