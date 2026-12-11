"""Bidirectional WebSocket <-> sandboxed POSIX PTY bridge for interactive CLIs.

Serves two strictly isolated browser terminal experiences using one shared engine:
1. Per-user account sign-in CLI (`build_login_terminal_exec`): runs the CLI's
   native interactive login inside a hardened `bwrap` sandbox bound ONLY to
   that single user's `auth_home`.
2. Project-scoped interactive Coding Agent CLI (`build_project_cli_exec`):
   runs `codex`, `agy`, `claude`, or `dsh` interactively inside a hardened
   `bwrap` sandbox bound ONLY to the active project folder and the calling
   user's persistent per-harness config directory.

All four harnesses launch in auto-approval / YOLO / turbo mode (safe because
TexBang confines every process inside a hardened project-scoped `bwrap`
sandbox) and persist user configuration changes (such as `/model` or
preferences) directly across restarts.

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

from nexttex.atomic import write_atomically
from nexttex.context import ProjectContext
from nexttex.harness.config_store import (
    persistent_harness_dir,
    prepare_agy_config,
    prepare_claude_config,
    prepare_codex_config,
    prepare_dsh_config,
)
from nexttex.harness.pty_auth import build_login_exec
from nexttex.harness.registry import harness_binary, harness_spec
from nexttex.harness.sandbox_exec import SANDBOX_HOME, PreparedHarnessExec, prepare_harness_exec
from nexttex.harness.workspace_sync import sync_project_harness_workspace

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

_DSH_REPL_MJS = r"""#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { spawn } from "node:child_process";

const dshBin = process.env.TEXBANG_DSH_BIN || "dsh";
const dshHome = process.env.DSH_HOME || path.join(process.env.HOME || "/tmp", ".dsh");
const patchPath = path.join(dshHome, "cordis.patch.yml");
const historyPath = path.join(dshHome, "repl_history");
const sessionsDir = path.join(dshHome, "sessions");
const defaultModel = process.env.TEXBANG_DSH_DEFAULT_MODEL || "deepseek-flash";

function readConfig() {
  let model = defaultModel;
  let baseURL = (process.env.DEEPSEEK_BASE_URL || "").trim().replace(/\/+$/, "");
  try {
    const raw = fs.readFileSync(patchPath, "utf8");
    let section = "";
    for (const line of raw.split(/\r?\n/)) {
      const s = line.trim();
      if (s.startsWith("- id:")) {
        section = s.slice(5).trim().replace(/^['"]|['"]$/g, "");
        continue;
      }
      if (section === "agent-default-model" && s.startsWith("model:")) {
        const val = s.slice(6).trim();
        try {
          const parsed = JSON.parse(val);
          if (typeof parsed === "string" && parsed.trim()) model = parsed.trim();
        } catch {
          model = val.replace(/^['"]|['"]$/g, "") || model;
        }
      }
      if (section === "llm-deepseek" && s.startsWith("baseURL:")) {
        const val = s.slice(8).trim();
        try {
          const parsed = JSON.parse(val);
          if (typeof parsed === "string" && parsed.trim()) baseURL = parsed.trim().replace(/\/+$/, "");
        } catch {
          baseURL = val.replace(/^['"]|['"]$/g, "").replace(/\/+$/, "") || baseURL;
        }
      }
    }
  } catch {}
  return { model, baseURL };
}

function saveModel(nextModel) {
  const { baseURL } = readConfig();
  const lines = [
    "- id: llm-deepseek",
    "  config:",
    '    apiKeyEnv: "DEEPSEEK_API_KEY"',
  ];
  if (baseURL) lines.push(`    baseURL: ${JSON.stringify(baseURL)}`);
  lines.push(
    "",
    "- id: agent-default-model",
    "  config:",
    '    provider: "deepseek-official"',
    `    model: ${JSON.stringify(nextModel)}`,
    "",
  );
  fs.mkdirSync(dshHome, { recursive: true, mode: 0o700 });
  const tmp = `${patchPath}.tmp.${process.pid}`;
  fs.writeFileSync(tmp, lines.join("\n"), { mode: 0o600 });
  fs.renameSync(tmp, patchPath);
}

function snapshotSessions() {
  const map = new Map();
  try {
    for (const name of fs.readdirSync(sessionsDir)) {
      const full = path.join(sessionsDir, name);
      try {
        const st = fs.statSync(full);
        map.set(name, st.mtimeMs);
      } catch {}
    }
  } catch {}
  return map;
}

function detectNewSession(before) {
  let best = "";
  let bestTime = 0;
  try {
    for (const name of fs.readdirSync(sessionsDir)) {
      const full = path.join(sessionsDir, name);
      try {
        const st = fs.statSync(full);
        const prev = before.get(name);
        if ((prev === undefined || st.mtimeMs > prev) && st.mtimeMs >= bestTime) {
          bestTime = st.mtimeMs;
          best = name.replace(/\.jsonl$/i, "");
        }
      } catch {}
    }
  } catch {}
  return best;
}

let savedHistory = [];
try {
  savedHistory = fs
    .readFileSync(historyPath, "utf8")
    .split(/\r?\n/)
    .filter(Boolean)
    .slice(-200)
    .reverse();
} catch {}

let currentSessionId = "";
let activeChild = null;
const initCfg = readConfig();

process.stdout.write(
  `\x1b[1;36mDSH CLI\x1b[0m  model=\x1b[1;32m${initCfg.model}\x1b[0m  mode=\x1b[1;33mdanger-full-access\x1b[0m\r\n` +
    `\x1b[2mCommands: /model <name>, /new, /help, /exit\x1b[0m\r\n`,
);

const rl = readline.createInterface({
  input: process.stdin,
  output: process.stdout,
  history: savedHistory,
  historySize: 200,
  terminal: true,
});

function showPrompt() {
  const { model } = readConfig();
  rl.setPrompt(`\x1b[1;33mdsh\x1b[0m(\x1b[36m${model}\x1b[0m)> `);
  rl.prompt();
}

rl.on("SIGINT", () => {
  if (activeChild && !activeChild.killed) {
    activeChild.kill("SIGINT");
    return;
  }
  process.stdout.write("^C\r\n");
  showPrompt();
});

rl.on("line", (rawLine) => {
  const line = rawLine.trim();
  if (!line) {
    showPrompt();
    return;
  }
  try {
    fs.mkdirSync(dshHome, { recursive: true, mode: 0o700 });
    fs.appendFileSync(historyPath, line + "\n", { mode: 0o600 });
  } catch {}

  if (line === "exit" || line === "quit" || line === "/exit" || line === "/quit") {
    rl.close();
    return;
  }
  if (line === "/help") {
    process.stdout.write(
      "  /model          Show saved model\r\n" +
        "  /model <name>   Switch & persist default model in $DSH_HOME/cordis.patch.yml\r\n" +
        "  /new            Start a fresh conversation session\r\n" +
        "  /exit           Exit DSH CLI\r\n",
    );
    showPrompt();
    return;
  }
  if (line === "/new") {
    currentSessionId = "";
    process.stdout.write("\x1b[2mStarted a new session.\x1b[0m\r\n");
    showPrompt();
    return;
  }
  if (line === "/model" || line.startsWith("/model ")) {
    const arg = line.slice(6).trim();
    if (!arg) {
      process.stdout.write(`Current model: ${readConfig().model}\r\n`);
    } else {
      saveModel(arg);
      process.stdout.write(`\x1b[32mSaved model:\x1b[0m ${arg}\r\n`);
    }
    showPrompt();
    return;
  }

  rl.pause();
  const before = snapshotSessions();
  const args = [
    "--profile",
    "headless",
    "--permission-mode",
    "danger-full-access",
    "--approval-policy",
    "never",
  ];
  if (currentSessionId) {
    args.push("--session-id", currentSessionId);
  }
  args.push(line);

  const child = spawn(dshBin, args, {
    stdio: "inherit",
    env: { ...process.env, DSH_PERMISSION_MODE: "danger-full-access" },
  });
  activeChild = child;
  child.on("exit", () => {
    activeChild = null;
    if (!currentSessionId) {
      const found = detectNewSession(before);
      if (found) currentSessionId = found;
    }
    process.stdout.write("\r\n");
    rl.resume();
    showPrompt();
  });
  child.on("error", (err) => {
    activeChild = null;
    process.stderr.write(`DSH error: ${err.message}\r\n`);
    rl.resume();
    showPrompt();
  });
});

rl.on("close", () => {
  process.exit(0);
});

showPrompt();
"""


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
    """Prepare a project-scoped interactive TUI CLI inside hardened `bwrap`.

    All four harnesses launch in auto-approval / YOLO / turbo mode (safe inside
    TexBang's project-scoped bubblewrap sandbox) and bind ONLY the calling
    user's persistent config directory for that harness so `/model` and other
    CLI settings persist automatically across restarts.
    """
    spec = harness_spec(harness_id)
    binary = harness_binary(harness_id)
    if not binary:
        raise FileNotFoundError(f"{spec.name} CLI is not installed on this server.")

    resolved_project = Path(project_root).resolve()
    resolved_state = Path(state_dir).resolve()
    sync_project_harness_workspace(resolved_project, ProjectContext(resolved_state))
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

    # In multi-user mode (`auth_home is not None`), bind the user's isolated
    # per-harness directory directly so all CLI settings persist immediately.
    # In standalone single-user `api_key` mode (`auth_home is None`), persist
    # under `<state_dir>/harness-config`. In standalone single-user `account`
    # mode, stage & sync back through `sandbox_exec` so host home stays confined.
    fallback_root = (
        resolved_state / "harness-config"
        if (auth_home is None and effective_mode == "api_key")
        else None
    )
    persist_dir = persistent_harness_dir(
        harness_id,
        auth_home=auth_home,
        auth_mode=effective_mode,
        fallback_root=fallback_root,
    )

    staging_files: dict[str, bytes] = {}
    env_overrides: dict[str, str] = {
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
    }
    extra_rw: dict[Path, str] = {}
    extra_ro: list[Path] = []
    # When project state lives outside `project_root` (e.g. shadow artifact dir),
    # bind the attachments folder at `<project_root>/.nexttex/attachments` so
    # pasted clipboard images resolve at the exact same sandbox absolute path.
    attachments_host = resolved_state / "attachments"
    try:
        state_inside_project = resolved_state.is_relative_to(resolved_project)
    except (OSError, ValueError):
        state_inside_project = False
    if not state_inside_project:
        extra_rw[attachments_host] = str(resolved_project / ".nexttex" / "attachments")
    skip_staging = persist_dir is not None

    if harness_id == "codex":
        argv = [
            binary,
            "--cd",
            str(resolved_project),
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        env_overrides["CODEX_HOME"] = f"{SANDBOX_HOME}/.codex"
        if persist_dir is not None:
            prepare_codex_config(
                persist_dir,
                auth_mode=effective_mode,
                project_root=resolved_project,
                api_key=clean_key,
                base_url=clean_base,
                model=clean_model,
                force_model=False,
            )
            extra_rw[persist_dir] = f"{SANDBOX_HOME}/.codex"
        if effective_mode == "api_key" and clean_key:
            env_overrides["OPENAI_API_KEY"] = clean_key
            env_overrides["CODEX_API_KEY"] = clean_key
        sessions_dir = resolved_state / "harness-state" / "codex-sessions"
        extra_rw[sessions_dir] = f"{SANDBOX_HOME}/.codex/sessions"

    elif harness_id == "agy":
        argv = [
            binary,
            "--dangerously-skip-permissions",
        ]
        env_overrides["AGY_GEMINI_DIR"] = f"{SANDBOX_HOME}/.gemini"
        if persist_dir is not None:
            prepare_agy_config(
                persist_dir,
                project_root=resolved_project,
                model=clean_model,
                force_model=False,
            )
            extra_rw[persist_dir] = f"{SANDBOX_HOME}/.gemini/antigravity-cli"

    elif harness_id == "claude":
        argv = [
            binary,
            "--dangerously-skip-permissions",
        ]
        env_overrides["CLAUDE_CONFIG_DIR"] = f"{SANDBOX_HOME}/.claude"
        if persist_dir is not None:
            prepare_claude_config(
                persist_dir,
                auth_mode=effective_mode,
                auth_home=auth_home,
                project_root=resolved_project,
                model=clean_model,
                force_model=False,
            )
            extra_rw[persist_dir] = f"{SANDBOX_HOME}/.claude"
        if effective_mode == "api_key":
            if clean_key:
                env_overrides["ANTHROPIC_API_KEY"] = clean_key
            if clean_base:
                env_overrides["ANTHROPIC_BASE_URL"] = clean_base.rstrip("/")
        claude_projects = resolved_state / "harness-state" / "claude-projects"
        extra_rw[claude_projects] = f"{SANDBOX_HOME}/.claude/projects"

    elif harness_id == "dsh":
        effective_base = (clean_base or spec.default_base_url).strip().rstrip("/")
        assert persist_dir is not None
        prepare_dsh_config(
            persist_dir,
            base_url=effective_base,
            model=clean_model,
            force_model=False,
        )
        extra_rw[persist_dir] = f"{SANDBOX_HOME}/.dsh"
        env_overrides["DSH_HOME"] = f"{SANDBOX_HOME}/.dsh"
        env_overrides["DSH_PERMISSION_MODE"] = "danger-full-access"
        env_overrides["DEEPSEEK_API_KEY"] = clean_key or "local"
        env_overrides["TEXBANG_DSH_BIN"] = binary
        env_overrides["TEXBANG_DSH_DEFAULT_MODEL"] = spec.default_model
        if effective_base:
            env_overrides["DEEPSEEK_BASE_URL"] = effective_base

        resolved_dsh = Path(binary).resolve()
        if not str(resolved_dsh).startswith("/usr/"):
            extra_ro.append(resolved_dsh.parent)

        node_bin = shutil.which("node")
        if node_bin:
            repl_path = persist_dir / "dsh-cli-repl.mjs"
            write_atomically(repl_path, _DSH_REPL_MJS.encode("utf-8"), mode=0o700)
            argv = [node_bin, f"{SANDBOX_HOME}/.dsh/dsh-cli-repl.mjs"]
        else:
            repl_sh = persist_dir / "dsh-cli-repl.sh"
            write_atomically(
                repl_sh,
                (
                    "#!/bin/sh\n"
                    "printf '\\033[1;36mDSH CLI\\033[0m (danger-full-access, Ctrl+D to exit)\\n'\n"
                    "while printf '\\033[1;33mdsh> \\033[0m'; IFS= read -r line; do\n"
                    "  [ -z \"$line\" ] && continue\n"
                    "  case \"$line\" in exit|quit|/exit|/quit) break ;; esac\n"
                    f"  \"{binary}\" --profile headless --permission-mode danger-full-access --approval-policy never \"$line\" || true\n"
                    "  printf '\\n'\n"
                    "done\n"
                ).encode("utf-8"),
                mode=0o700,
            )
            argv = ["/bin/sh", f"{SANDBOX_HOME}/.dsh/dsh-cli-repl.sh"]

    else:
        raise ValueError(f"Unsupported CLI harness: {harness_id}")

    return prepare_harness_exec(
        harness_id,
        argv,
        project_root=resolved_project,
        auth_mode=effective_mode,
        auth_home=auth_home,
        staging_files=staging_files,
        env_overrides=env_overrides,
        extra_ro_paths=extra_ro,
        extra_rw_bindings=extra_rw,
        skip_credential_staging=skip_staging,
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
