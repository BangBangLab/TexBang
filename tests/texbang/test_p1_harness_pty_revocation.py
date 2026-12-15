"""Regression tests for Milestone 3: PTY core, proctree, harness credential resolution, install plan, and revocation."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from nexttex import claude_auth, proctree
from nexttex.config import Settings
from nexttex.harness import pty_auth, registry
from nexttex.install import plan as install_plan, survey as install_survey
from server import revocation
from server.events import CLOSED, force_push_sentinel
from texbang.container import build_context
from texbang.models import Principal


def test_registry_auth_mode_key_tail_and_readiness():
    assert registry.resolve_auth_mode("none", "api_key") == ""
    assert registry.resolve_auth_mode("dsh", "account") == "api_key"
    assert registry.resolve_auth_mode("agy", "api_key") == "account"
    assert registry.resolve_auth_mode("codex", "", api_key="sk-123456") == "api_key"
    assert registry.resolve_auth_mode("codex", "", api_key="", base_url="") == "account"
    assert registry.resolve_auth_mode("claude", "account", api_key="sk-123456") == "account"

    # Short API keys (<4 chars) must never be exposed in full via keyTail.
    assert registry.mask_key_tail("") == ""
    assert registry.mask_key_tail("a") == ""
    assert registry.mask_key_tail("abc") == ""
    assert registry.mask_key_tail("abcd") == "abcd"
    assert registry.mask_key_tail("sk-secret-9876") == "9876"

    installed_out = registry.HarnessStatus(
        id="codex", name="CodeX", installed=True, version="1.0",
        supports_account=True, supports_api_key=True, account_logged_in=False, account_label="",
    )
    assert registry.is_harness_ready(installed_out, auth_mode="account", has_api_key=False) is False
    assert registry.is_harness_ready(installed_out, auth_mode="api_key", has_api_key=True) is True
    assert registry.is_harness_ready(installed_out, auth_mode="api_key", has_api_key=False, base_url="http://localhost:8000") is True
    missing = registry.HarnessStatus(
        id="codex", name="CodeX", installed=False, version="",
        supports_account=True, supports_api_key=True, account_logged_in=True, account_label="x",
    )
    assert registry.is_harness_ready(missing, auth_mode="api_key", has_api_key=True) is False
    assert registry.harness_display_name("codex") == "CodeX"
    assert registry.harness_display_name("claude") == "Claude Code"
    assert registry.harness_display_name("unknown", default="Fallback") == "Fallback"


def test_resolve_harness_config_standalone_and_multiuser_isolation(tmp_path: Path):
    ctx = build_context(tmp_path / "state")
    try:
        alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "AlicePass123!")
        principal_alice = Principal(
            kind="user", id=alice.id, email=alice.email, display_name=alice.display_name, role="admin",
        )

        settings = Settings()
        settings.provider = "claude"
        settings.harness_configs = {
            "dsh": {"authMode": "api_key", "apiKey": "sk-host-dsh-9999", "baseUrl": "https://host.example/v1", "model": "deepseek-chat"},
            "codex": {"authMode": "api_key", "apiKey": "sk-host-codex-8888", "baseUrl": "", "model": "o4-mini"},
        }

        # Standalone mode (principal=None) resolves non-active harness credentials from instance settings.
        standalone_codex = ctx.web_agent.resolve_harness_config(None, "codex", settings)
        assert standalone_codex.provider == "codex"
        assert standalone_codex.auth_mode == "api_key"
        assert standalone_codex.api_key == "sk-host-codex-8888"
        assert standalone_codex.model == "o4-mini"

        # Multi-user mode NEVER inherits host/instance API keys for any harness.
        alice_codex = ctx.web_agent.resolve_harness_config(principal_alice, "codex", settings)
        assert alice_codex.api_key == ""
        assert alice_codex.auth_mode == "account"

        alice_dsh = ctx.web_agent.resolve_harness_config(principal_alice, "dsh", settings)
        assert alice_dsh.api_key == ""
        assert alice_dsh.base_url == ""
    finally:
        ctx.close()


def test_claude_auth_late_subscriber_receives_done_without_hanging(monkeypatch, tmp_path: Path):
    if not claude_auth.HAVE_PTY:
        pytest.skip("POSIX PTY required")
    fake_cli = Path(__file__).resolve().parents[1] / "fake_claude.py"
    state = tmp_path / "signed-in"
    monkeypatch.setenv("NEXTTEX_CLAUDE_BINARY", str(fake_cli))
    monkeypatch.setenv("NEXTTEX_FAKE_CLAUDE_STATE", str(state))
    monkeypatch.delenv("NEXTTEX_FAKE_CLAUDE_AUTH", raising=False)

    async def run() -> list[dict]:
        assert (await claude_auth.start_login(restart=True))["ok"] is True
        # Finish the login first through a normal subscriber.
        async for raw in claude_auth.stream():
            msg = json.loads(raw)
            if msg["type"] == "url":
                await claude_auth.send_input("code-123")
            if msg["type"] == "done":
                break
        # Now attach a LATE subscriber after completion: must yield done immediately and exit.
        late: list[dict] = []
        async for raw in claude_auth.stream():
            late.append(json.loads(raw))
        return late

    late_events = asyncio.run(asyncio.wait_for(run(), timeout=15))
    assert late_events and late_events[-1]["type"] == "done"
    assert late_events[-1]["status"]["loggedIn"] is True


def test_proctree_terminate_tree_async_and_sync():
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    code = proctree.terminate_process_sync(proc, graceful_timeout=1.0, hard_timeout=1.0)
    assert code is not None
    assert proc.poll() is not None

    async def run_async() -> int | None:
        aproc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(30)",
            start_new_session=True,
        )
        return await proctree.terminate_tree(aproc, graceful_timeout=1.0, hard_timeout=1.0)

    acode = asyncio.run(run_async())
    assert acode is not None


def test_install_plan_accepts_all_agent_cli_choices():
    s = install_survey.Survey(
        platform="linux",
        root=Path("/tmp/texbang"),
        tex_dir="/usr/bin",
        venv_ready=True,
        interface_present=True,
    )
    for choice in ("none", "claude", "codex", "agy", "dsh"):
        p = install_plan.build_plan(s, interactive=False, answers={"agent": choice})
        assert p.choice("agent") == choice


def test_force_push_sentinel_and_registered_revocation():
    q: asyncio.Queue = asyncio.Queue(maxsize=2)
    q.put_nowait("a")
    q.put_nowait("b")
    force_push_sentinel(q, CLOSED)
    drained = [q.get_nowait(), q.get_nowait()]
    assert CLOSED in drained

    principal = Principal(
        kind="user", id="u-rev", email="u@lab.edu", display_name="U", role="member", session_id="sess-1",
    )
    before = revocation.active_handle_count("u-rev")
    with revocation.registered_revocation(
        principal, project_id="p1", write_only=True, close_cb=lambda: None
    ):
        assert revocation.active_handle_count("u-rev") == before + 1
    assert revocation.active_handle_count("u-rev") == before


def test_proctree_end_tree_guards_nonpositive_pid_and_same_pgrp(monkeypatch):
    kills: list[tuple[int, int]] = []
    killpgs: list[tuple[int, int]] = []
    monkeypatch.setattr(proctree.os, "kill", lambda p, s: kills.append((p, s)))
    monkeypatch.setattr(proctree.os, "killpg", lambda p, s: killpgs.append((p, s)))

    # pid <= 0 must be a complete no-op (never os.kill(0, sig)).
    proctree.end_tree(0, hard=True, platform="linux")
    proctree.end_tree(-5, hard=True, platform="linux")
    assert kills == [] and killpgs == []
    assert proctree.descendants(0) == []

    # When child shares server's own pgrp, end_tree must signal only the pid, NOT killpg.
    monkeypatch.setattr(proctree, "descendants", lambda _pid: [])
    monkeypatch.setattr(proctree.os, "getpgid", lambda _pid: proctree.os.getpgrp())
    proctree.end_tree(999999, hard=False, platform="linux")
    assert killpgs == []
    assert kills and kills[0][0] == 999999


def test_proctree_escalates_sigterm_to_sigkill_on_stubborn_child():
    # Child ignores SIGTERM; terminate_process_sync must escalate to SIGKILL and reap cleanly.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"],
        start_new_session=True,
    )
    code = proctree.terminate_process_sync(proc, graceful_timeout=0.3, hard_timeout=2.0)
    assert code is not None
    assert proc.poll() is not None


def test_proctree_signal_tree_guards_nonpositive_pid_and_dedups_same_pgrp(monkeypatch):
    kills: list[tuple[int, int]] = []
    killpgs: list[tuple[int, int]] = []
    monkeypatch.setattr(proctree.os, "kill", lambda p, s: kills.append((p, s)))
    monkeypatch.setattr(proctree.os, "killpg", lambda p, s: killpgs.append((p, s)))

    proctree.signal_tree(0, 28, platform="linux")
    proctree.signal_tree(-1, 28, platform="linux")
    proctree.signal_tree(123, 28, platform="win32")
    assert kills == [] and killpgs == []

    # Same-pgrp child is already signaled by killpg; a separate-session descendant gets os.kill.
    monkeypatch.setattr(proctree, "descendants", lambda _pid: [101, 102])
    monkeypatch.setattr(
        proctree.os,
        "getpgid",
        lambda p: 100 if p in (100, 101) else 202,
    )
    proctree.signal_tree(100, 28, platform="linux")
    assert killpgs == [(100, 28)]
    assert kills == [(102, 28)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY required")
def test_pty_resize_delivers_sigwinch_directly_and_inside_bwrap(tmp_path):
    """WebSocket resize frames must deliver SIGWINCH and updated TIOCGWINSZ to
    both direct PTY children and CLIs isolated in bwrap --new-session."""
    from nexttex import sandbox
    from nexttex.harness.sandbox_exec import PreparedHarnessExec
    from nexttex.harness.terminal_pty import serve_pty_websocket

    probe_script = (
        "import fcntl, signal, struct, sys, termios\n"
        "def sz():\n"
        "    r, c, _, _ = struct.unpack('HHHH', fcntl.ioctl(0, termios.TIOCGWINSZ, b'\\x00'*8))\n"
        "    return f'{c}x{r}'\n"
        "signal.signal(signal.SIGWINCH, lambda s, f: print('WINCH:' + sz(), flush=True))\n"
        "print('START:' + sz(), flush=True)\n"
        "for line in sys.stdin:\n"
        "    if line.strip() == 'quit':\n"
        "        break\n"
    )

    class FakeResizeWS:
        def __init__(self) -> None:
            self.incoming: asyncio.Queue[dict] = asyncio.Queue()
            self.buf = bytearray()
            self.ready = asyncio.Event()
            self.resized = asyncio.Event()

        async def accept(self) -> None:
            return None

        async def send_bytes(self, data: bytes) -> None:
            self.buf.extend(data)
            text = self.buf.decode("utf-8", errors="replace")
            if "START:50x20" in text:
                self.ready.set()
            if "WINCH:110x38" in text:
                self.resized.set()

        async def send_text(self, _text: str) -> None:
            return None

        async def receive(self) -> dict:
            return await self.incoming.get()

        async def close(self, code: int = 1000) -> None:
            return None

    async def exercise(argv: list[str]) -> str:
        ws = FakeResizeWS()
        prepared = PreparedHarnessExec(
            argv=argv,
            cwd=tmp_path,
            env=dict(os.environ),
            sandboxed=False,
        )
        task = asyncio.create_task(serve_pty_websocket(ws, prepared, cols=50, rows=20))
        try:
            await asyncio.wait_for(ws.ready.wait(), timeout=5.0)
            await ws.incoming.put(
                {"type": "websocket.receive", "text": json.dumps({"type": "resize", "cols": 110, "rows": 38})}
            )
            await asyncio.wait_for(ws.resized.wait(), timeout=5.0)
            await ws.incoming.put({"type": "websocket.receive", "bytes": b"quit\n"})
            await asyncio.wait_for(task, timeout=5.0)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        return ws.buf.decode("utf-8", errors="replace")

    direct_out = asyncio.run(exercise([sys.executable, "-c", probe_script]))
    assert "START:50x20" in direct_out
    assert "WINCH:110x38" in direct_out

    status = sandbox.probe_sandbox(mode="auto")
    if status.active and sys.platform.startswith("linux"):
        use_userns = sandbox.probe_userns_support(status.bwrap_path)
        bwrap_argv = sandbox.build_bwrap_base_args(
            status.bwrap_path,
            use_userns=use_userns,
            allow_network=False,
            include_net_etc=False,
        )
        bwrap_argv.extend(["--", "/usr/bin/python3", "-c", probe_script])
        bwrap_out = asyncio.run(exercise(bwrap_argv))
        assert "START:50x20" in bwrap_out
        assert "WINCH:110x38" in bwrap_out


