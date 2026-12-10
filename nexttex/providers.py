"""Which writing agent this instance uses, if any.

NextTex is a LaTeX editor first.  The agent is the reason many people will
want it, and it is still not the reason the app exists: the editor, the
preview, the version history, the trash, the reference tools and the git
panel all work with no model behind them at all, and a writer who does not
want an AI in their thesis should get a complete application rather than a
crippled one with a dead panel down the right-hand side.

So there are three providers and one of them is "none".  All three satisfy
the same small protocol -- the ask/stream/interrupt loop, `reset` for
starting a fresh conversation, and the settings the panel reads -- which is
what lets `ProjectSession` and every route stay ignorant of the choice.
A member added to one and forgotten in another is how the no-agent install
breaks, so add to all of them at once.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator

from .harness.registry import ALL_PROVIDERS

PROVIDERS = ALL_PROVIDERS


def _installer() -> str:
    """The installer for the platform this is actually running on.

    This message used to name `scripts/install.sh` unconditionally, which is
    not a file a Windows user can run and not the one that would have fixed
    the problem being described.
    """
    import os

    return r"scripts\install.ps1" if os.name == "nt" else "scripts/install.sh"


class NoAgent:
    """The agent that says there isn't one.

    Not a stub that throws: a stub that throws would surface as a red
    error strip every time something touched it.  This answers every
    question truthfully -- never busy, nothing to disconnect, no usage --
    and if a question does somehow reach it, says so in one sentence
    rather than failing.
    """

    #: Where the permission control is, read by the usage route.  Always
    #: "ask" here and it is not a placeholder: nothing this class does could
    #: need permission, so the honest answer is the position that would ask
    #: if there were ever anything to ask about.  There is no `set_mode`,
    #: which is what tells the interface not to draw the control at all.
    mode = "ask"
    auto = False

    def __init__(self, *_args: Any, **_kwargs: Any):
        self.model = ""
        self.usage = {
            "turns": 0, "costUsd": 0.0, "inputTokens": 0, "outputTokens": 0,
            "cacheReadTokens": 0, "durationMs": 0, "model": "none",
        }
        self._events: asyncio.Queue | None = None

    def _queue(self) -> asyncio.Queue:
        if self._events is None:
            self._events = asyncio.Queue()
        return self._events

    async def events(self) -> AsyncIterator[dict]:
        queue = self._queue()
        while True:
            yield await queue.get()

    @property
    def busy(self) -> bool:
        return False

    @property
    def idle_seconds(self) -> float:
        # Never idle rather than idle since the machine booted, which is
        # what the monotonic clock alone says.  Nothing is held open here
        # for the reaper to close, and a number that large invites a
        # caller to conclude something needs cleaning up.
        return 0.0

    def current_why(self) -> str:
        return ""

    async def disconnect(self) -> None:
        return None

    async def reset(self) -> None:
        return None

    async def interrupt(self) -> None:
        # Stop is the writer's one escape hatch and may never be a silent
        # no-op, here least of all: this is the agent that appears when the
        # SDK is missing, so the panel is on screen and a turn that ended
        # badly is exactly the state somebody would press Stop in.
        await self._queue().put({"type": "done", "subtype": "interrupted"})

    def resolve_permission(self, request_id: str, decision: str) -> bool:
        return False

    @property
    def pending_cards(self) -> list[dict]:
        """Nothing is running, so nothing is waiting to be answered.

        Answered rather than absent, because the route that asks is asking
        every agent, and a member missing from one of them is how the four
        drift apart: the caller grows a default, the default hides the gap,
        and the contract quietly becomes optional.
        """
        return []

    async def set_model(self, model: str | None) -> None:
        return None

    async def ask(self, prompt: str, *, context: str = "") -> None:
        await self._queue().put({
            "type": "error",
            "message": (
                "This NextTex is set up without a writing agent. "
                "Everything else works; choose a provider in Settings to "
                "turn one on."
            ),
        })
        await self._queue().put({"type": "done", "subtype": "success"})


def agent_for(provider: str, project_root: Path, state_dir: Path, **kwargs: Any):
    """Build the in-process agent stub if scripted testing is active.

    All four coding harnesses (`codex`, `agy`, `claude`, `dsh`) run
    exclusively as interactive sandboxed CLI terminals over WebSocket
    (`/api/projects/{project_id}/agent/cli`), so in-process rendered chat
    adapters are no longer instantiated.
    """
    from .scripted_agent import ScriptedAgent, scripted_name

    # Drop harness-specific kwargs cleanly so ScriptedAgent/NoAgent stay simple.
    for key in ("api_key", "base_url", "auth_mode", "auth_home", "run_remote", "remote_allowed"):
        kwargs.pop(key, None)

    if scripted_name():
        return ScriptedAgent(project_root, state_dir, **kwargs)

    return NoAgent()


class Unavailable(NoAgent):
    """An agent that was asked for and cannot be built.

    Not an exception: the writer's project has to open, their document has
    to typeset, and the reason the chat panel is not answering belongs in
    the chat panel rather than in a 500 from whatever route happened to
    touch a session first.
    """

    def __init__(self, why: str):
        super().__init__()
        self.why = why

    async def ask(self, prompt: str, *, context: str = "") -> None:
        await self._queue().put({"type": "error", "message": self.why})
        await self._queue().put({"type": "done", "subtype": "success"})
