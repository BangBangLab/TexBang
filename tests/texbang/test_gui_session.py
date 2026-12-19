"""The lifetime of a native process is independent of any one browser."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time

import pytest

from nexttex.harness.gui_session import ManagedGuiSession
from nexttex.harness.sandbox_exec import PreparedHarnessExec


def session(tmp_path: Path, script: str) -> ManagedGuiSession:
    prepared = PreparedHarnessExec(
        argv=[sys.executable, "-u", "-c", script], cwd=str(tmp_path), env={}, sandboxed=False,
    )
    return ManagedGuiSession(
        user_scope="member", project_id="paper", window_id="one", harness_id="codex",
        config_fingerprint="fake", prepared=prepared, state_dir=tmp_path / ".nexttex",
        model="", clock=time.monotonic,
    )


@pytest.mark.parametrize("output", [
    "not a JSON message",
    '{"id":1,"error":{"message":"private-diagnostic"}}',
])
def test_failed_initialization_reaps_child_and_does_not_publish_private_diagnostics(tmp_path, output):
    async def scenario():
        agent = session(tmp_path, f"""
import sys, time
sys.stdin.readline()
print('private-diagnostic', file=sys.stderr)
print({output!r})
time.sleep(60)
""")
        queue = asyncio.Queue()
        agent._clients.append(queue)
        try:
            await agent.start()
            event = await asyncio.wait_for(queue.get(), 5)
            assert event["type"] == "error" and "private-diagnostic" not in str(event)
            assert await queue.get() is None
            await asyncio.wait_for(agent._reader, 5)
            assert not agent.alive() and agent.prepared._cleaned
            assert agent.process.returncode is not None
        finally:
            await agent.close()

    asyncio.run(scenario())


def test_a_slow_tab_catches_up_with_one_snapshot_including_an_unanswered_request(tmp_path):
    async def scenario():
        agent = session(tmp_path, "import sys; sys.stdin.read()")
        await agent.start()
        try:
            slow, fast = asyncio.Queue(2), asyncio.Queue()
            agent._clients.extend([slow, fast])
            request = {"type": "permission", "id": "q", "title": "Edit"}
            agent._emit(request)
            agent._emit({"type": "text", "text": "A"})
            agent._emit({"type": "text", "text": "B"})
            assert fast.qsize() == 3 and slow.qsize() == 1
            snapshot = slow.get_nowait()
            assert snapshot["type"] == "snapshot"
            assert snapshot["events"] == [{"type": "text", "text": "AB"}, request]
        finally:
            child = agent.process
            await agent.close()
            assert child.returncode is not None and child.stdout.at_eof()
            assert slow.get_nowait() is None and fast.get_nowait() is None

    asyncio.run(scenario())
