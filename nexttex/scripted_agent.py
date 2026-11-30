"""An agent that follows a script instead of a model.

The real `ProjectAgent` spawns the `claude` CLI: slow, costly, and different
every time.  That makes a large part of NextTex untestable -- streamed
prose, edit chips with their diffs and undo, permission cards and the 350 ms
shield that guards them, the follow-up queue, usage, model switching.  All
of that is interface, and interface is exactly what a test should be able to
drive.

So this stands in.  It has the members the rest of the app actually uses -- `ask`, `events`,
`busy`, `idle_seconds`, `disconnect`, `reset`, `current_why`,
`resolve_permission`, `set_mode`, `set_model`, `model`, `usage` -- and
replays a list of steps through the same event queue the real agent writes
to.  An `edit` step
performs a *real* write through the same `apply_edit` callback, so the
version, the rebuild, the chip and the undo all run for real; a `permission`
step really does block until somebody answers it.

Selected with NEXTTEX_SCRIPTED_AGENT=<name>, which names a file in
tests/scripts/.  It is never reachable in an ordinary run.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from .conversation import clean_name, title_from
from .lines import first_changed_line
from .modes import MODES

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "tests" / "scripts"

# How long a `text` step takes to "stream", in total.  Short enough that a
# test does not wait, long enough that a browser sees more than one frame.
STREAM_SECONDS = 0.12


def scripted_name() -> str:
    return os.environ.get("NEXTTEX_SCRIPTED_AGENT", "")


def load_script(name: str) -> list[dict]:
    """The steps for one scripted turn, by name."""
    if not name:
        return []
    path = SCRIPT_DIR / f"{name}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else data.get("steps", [])


class Vanish(Exception):
    """A scripted turn stopping the way the real one did: mid-answer, with
    no result and nothing raised that anybody would have logged."""


class ScriptedAgent:
    """A stand-in for ProjectAgent that replays a script."""

    def __init__(
        self,
        project_root: Path,
        state_dir: Path,
        *,
        context_prompt: Callable[[], str] | None = None,
        has_voice: Callable[[], bool] | None = None,
        remember: Callable[[str], tuple[bool, str]] | None = None,
        revise_memory: Callable[[str, str], tuple[bool, str]] | None = None,
        editor_state: Callable[[], dict] | None = None,
        diagnostics: Callable[[], list[dict]] | None = None,
        build_status: Callable[[], list[dict]] | None = None,
        compile_now: Callable[[], Any] | None = None,
        documents: Callable[[], list[str]] | None = None,
        adopt_document: Callable[[str], Awaitable[str]] | None = None,
        run_script: Callable[[Path], Any] | None = None,
        apply_edit: Callable[[Path, str], Any] | None = None,
        on_edit: Callable[[Path, str | None, str | None], Any] | None = None,
        reveal: Callable[[str, int], Any] | None = None,
        show_page: Callable[[str, int], Any] | None = None,
        comments: Callable[[str], list[dict]] | None = None,
        reply_comment: Callable[[str, str], str] | None = None,
        model: str | None = None,
        script: str | None = None,
        compact_percent: Callable[[], int] | None = None,
    ):
        self.root = project_root.resolve()
        self.state_dir = state_dir
        self.editor_state = editor_state or (lambda: {})
        self.remember_note = remember or (
            lambda _note: (False, "This project has nowhere to keep a memory.")
        )
        self.revise_memory_note = revise_memory or (lambda _old, _new: (False, ""))
        self.mode = "ask"
        self._conversation_allow: set[str] = set()
        self.compile_now = compile_now
        self.documents = documents or (lambda: [])
        self.adopt_document = adopt_document
        self.diagnostics = diagnostics or (lambda: [])
        self.build_status = build_status or (lambda: [])
        self.apply_edit = apply_edit
        self.on_edit = on_edit
        self.reveal = reveal
        self.show_page = show_page
        self.comments = comments
        self.reply_comment = reply_comment
        #: What the last `list_comments` step found, so a reply step may
        #: answer "the first open thread" without knowing its id.
        self._threads: list[dict] = []
        self.run_script = run_script
        self.model = model
        self.script_name = script or scripted_name()

        self._events: asyncio.Queue | None = None
        self._turn: asyncio.Task | None = None
        # Turns a script says the CLI will begin on its own after this one.
        self._later: list[dict] = []
        self._pending: dict[str, asyncio.Future] = {}
        #: The cards themselves, beside the futures, because a
        #: reloading browser asks every agent what it is waiting on
        #: and a future cannot be drawn.
        self._pending_cards: dict[str, dict] = {}
        #: Whether this turn has already said it was over.  Both
        #: `interrupt` and the turn itself can be the one to say so,
        #: and the panel keys everything on exactly one arriving.
        self._ended = False
        self._why = ""
        self._last_used = 0.0
        self._counter = 0
        self.usage = {
            "turns": 0, "costUsd": 0.0, "inputTokens": 0, "outputTokens": 0,
            "cacheReadTokens": 0, "durationMs": 0, "model": model or "default",
        }
        # The session's controls, as the real agent keeps them: the name
        # and remote control on disk, the rest as a script last set it.
        self.compact_percent = compact_percent or (lambda: 60)
        self.session_settings = self._load_session_settings()
        #: The conversation's id, as the CLI's session id stands for it.
        self.session_id = "scripted-session"
        #: Set by the project session, as on the real agents.
        self.conversation_record: Callable[[], Path | None] = lambda: None
        self.context: dict | None = None
        self.remote: dict = {"state": "off", "url": ""}
        self.limits: dict[str, dict] = {}
        self.account: dict = {"plan": "max", "apiProvider": "firstParty", "remoteAvailable": True}
        # What the last turn was asked, so a test can assert on it.
        self.asked: list[str] = []
        #: The context each prompt came with, so a test can read what the
        #: model would have been given ahead of the question.
        self.contexts: list[str] = []

    # -- the session, as the real agent shows it ---------------------------
    def _load_session_settings(self) -> dict:
        try:
            saved = json.loads((self.state_dir / "session-settings.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = {}
        name = saved.get("name") if isinstance(saved.get("name"), str) else ""
        auto = saved.get("auto") if isinstance(saved.get("auto"), str) else ""
        return {"name": name, "auto": auto, "remote": saved.get("remote") is True}

    def _save_session_settings(self) -> None:
        (self.state_dir / "session-settings.json").write_text(
            json.dumps(self.session_settings), encoding="utf-8",
        )

    @property
    def conversation_name(self) -> str:
        return self.session_settings.get("name") or self.session_settings.get("auto") or ""

    @property
    def session_name(self) -> str:
        named = self.conversation_name
        return f"{self.root.name}: {named}" if named else self.root.name

    def conversation_state(self) -> dict:
        """As the real agent keeps it, with a session id that is the
        script's and that `restore_conversation` takes back."""
        return {
            "session_id": self.session_id,
            "name": self.session_settings.get("name", ""),
            "auto": self.session_settings.get("auto", ""),
        }

    async def restore_conversation(self, state: dict) -> bool:
        if self.busy:
            raise RuntimeError("a turn is still running")
        self.session_id = str(state.get("session_id") or "")
        self.session_settings["name"] = clean_name(state.get("name") or "")
        self.session_settings["auto"] = clean_name(state.get("auto") or "")
        self._save_session_settings()
        # A session id the script calls gone stands for one Claude Code
        # has deleted, so a browser test can reach the fallback's notice.
        kept = bool(self.session_id) and not self.session_id.startswith("gone-")
        return kept

    async def set_session(self, *, name: str | None = None, remote: bool | None = None) -> None:
        if name is not None:
            self.session_settings["name"] = " ".join(name.split())[:80]
        if remote is not None and bool(remote) != self.session_settings["remote"]:
            self.session_settings["remote"] = bool(remote)
            self.remote = (
                {"state": "connected", "url": "https://claude.ai/code/session_scripted"}
                if remote else {"state": "off", "url": ""}
            )
            await self._emit({"type": "remote", **self.remote})
        self._save_session_settings()

    async def connect_now(self) -> None:
        if self.session_settings["remote"] and self.remote["state"] == "off":
            self.remote = {"state": "connected", "url": "https://claude.ai/code/session_scripted"}
            await self._emit({"type": "remote", **self.remote})

    def session_view(self) -> dict:
        try:
            compact = int(self.compact_percent())
        except (TypeError, ValueError):
            compact = 60
        return {
            "id": self.session_id,
            "name": self.session_settings.get("name", ""),
            "autoName": self.session_settings.get("auto", ""),
            "sessionName": self.session_name,
            "folderName": self.root.name,
            "remote": {"enabled": bool(self.session_settings["remote"]), **self.remote},
            "context": self.context,
            "compactPercent": compact,
            "limits": sorted(self.limits.values(), key=lambda e: e["type"]),
            "account": dict(self.account),
        }

    # -- the shape ProjectSession and the routes expect --------------------
    def _queue(self) -> asyncio.Queue:
        if self._events is None:
            self._events = asyncio.Queue()
        return self._events

    async def _emit(self, event: dict) -> None:
        await self._queue().put(event)

    async def events(self) -> AsyncIterator[dict]:
        queue = self._queue()
        while True:
            yield await queue.get()

    @property
    def busy(self) -> bool:
        return self._turn is not None and not self._turn.done()

    @property
    def idle_seconds(self) -> float:
        return time.monotonic() - self._last_used if self._last_used else 0.0

    def current_why(self) -> str:
        return self._why

    async def reset(self) -> None:
        # Refused mid-turn exactly as the real agents refuse it.  A
        # stand-in that is more permissive than the thing it stands in for
        # stops the browser tests from covering the guard at all.
        if self.busy:
            raise RuntimeError("a turn is still running")
        self.asked.clear()
        self._conversation_allow.clear()
        self.session_id = f"scripted-{time.time_ns()}"
        self.session_settings["name"] = ""
        self.session_settings["auto"] = ""
        self._save_session_settings()

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"no such permission mode: {mode!r}")
        self.mode = mode

    @property
    def auto(self) -> bool:
        return self.mode != "ask"

    async def disconnect(self) -> None:
        return None

    async def interrupt(self) -> None:
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        else:
            # Nothing to cancel, and Stop may never be a silent no-op: this
            # is exactly the state a turn that died without a `done` leaves
            # behind, and the interface is still waiting on one.
            self._ended = False
        for future in list(self._pending.values()):
            if not future.done():
                future.cancel()
        await self._finish("interrupted")

    async def _finish(self, subtype: str, **rest) -> None:
        """Say the turn is over, once.

        Stop may not be a silent no-op, so `interrupt` says it even with
        nothing running; and a turn cancelled by anything else, an eviction
        or a shutdown or a test, has to say it too, because the panel is
        waiting on `done` and on nothing else.  Both of those are right and
        together they would say it twice for one turn, which the browser
        reads as two turns ending.  So whoever gets there first says it.
        """
        if self._ended:
            return
        self._ended = True
        await self._emit({"type": "done", "subtype": subtype, **rest})

    def resolve_permission(self, request_id: str, decision: str) -> bool:
        future = self._pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(decision)
        return True

    async def set_model(self, model: str | None) -> None:
        self.model = model or None
        self.usage["model"] = self.model or "default"

    async def ask(self, prompt: str, *, context: str = "") -> None:
        # Accepted and ignored: what a script replies does not depend on
        # what was selected, but the signature has to match the real ones.
        if self.busy:
            raise RuntimeError("a turn is already running")
        # A browser test cannot set an environment variable, so the script
        # for one turn can be named in the question itself: a first line of
        # `#script:permission` picks tests/scripts/permission.json and is
        # then taken out of the prompt.
        if prompt.startswith("#script:"):
            first, _, rest = prompt.partition("\n")
            self.script_name = first[len("#script:"):].strip() or self.script_name
            prompt = rest.lstrip()
        self.asked.append(prompt)
        self.contexts.append(context)
        if not self.conversation_name and title_from(prompt):
            self.session_settings["auto"] = title_from(prompt)
            self._save_session_settings()
        self._why = prompt.strip().splitlines()[0][:120] if prompt.strip() else ""
        self._turn = asyncio.create_task(self._run(prompt))

    # -- replaying ---------------------------------------------------------
    async def _run(self, prompt: str) -> None:
        started = time.monotonic()
        self._ended = False
        self._later = []
        await self._emit({"type": "turn_start", "prompt": prompt})
        vanished = False
        try:
            for step in load_script(self.script_name):
                await self._step(step)
        except asyncio.CancelledError:
            # Re-raised, so the task really ends cancelled: swallowing it
            # leaves a task that reports success and a cancellation that
            # never reached whoever asked for it.  The ending is said in
            # the shield below rather than here, because the emit is itself
            # a suspension point and would be cancelled in turn.
            await self._say_it_stopped()
            raise
        except Vanish:
            # The one fault the real agent had and nothing could reproduce:
            # a turn that stops without a result and without an error.  It
            # is what a mid-turn disconnect looks like from inside
            # `_stream`, and the interface has to settle anyway.
            vanished = True
        except Exception as error:                       # a broken script
            await self._emit({"type": "error", "message": str(error)})
        self.usage["turns"] += 1
        self.usage["durationMs"] += int((time.monotonic() - started) * 1000)
        self._last_used = time.monotonic()
        if vanished:
            await self._finish("no_result")
            return
        await self._finish(
            "success", costUsd=self.usage["costUsd"], usage=self.usage,
            context=self.context,
        )
        for step in self._later:
            asyncio.create_task(self._inject_later(step))

    async def _inject_later(self, step: dict) -> None:
        """Begin the kept turn after its delay, once nothing is running,
        with the `origin` the real agent reads off the CLI's message."""
        from .agent import origin_view

        await asyncio.sleep(float(step.get("after", 0.2)))
        while self.busy:
            await asyncio.sleep(0.05)
        origin = dict(step.get("origin") or {"kind": "peer"})
        self._turn = asyncio.create_task(
            self._run_injected(origin_view(origin, str(origin.get("body", ""))),
                               list(step.get("steps") or []))
        )

    async def _run_injected(self, view: dict, steps: list[dict]) -> None:
        self._ended = False
        self._later = []
        self._why = view["label"]
        # As the real CLI does it: the turn begins with its output and says
        # where it came from on its result.
        from .agent import ORIGIN_PENDING

        await self._emit({"type": "turn_start", "prompt": "", "origin": dict(ORIGIN_PENDING)})
        try:
            for step in steps:
                await self._step(step)
        except asyncio.CancelledError:
            await self._say_it_stopped()
            raise
        self._last_used = time.monotonic()
        await self._emit({"type": "turn_origin", "origin": view})
        await self._finish("success", costUsd=self.usage["costUsd"], usage=self.usage)

    async def _say_it_stopped(self) -> None:
        """Emit the ending from inside a cancellation.

        `await` on a cancelled task raises again immediately, so the emit
        has to be shielded.  It is a put on an unbounded queue, so it
        completes at once and the shield costs nothing.
        """
        await asyncio.shield(
            asyncio.ensure_future(self._finish("interrupted"))
        )

    @property
    def pending_cards(self) -> list[dict]:
        return list(self._pending_cards.values())

    async def _step(self, step: dict) -> None:
        kind = step.get("kind", "")

        # The session's state, which the real agent reads off the CLI.
        # Not `context`, which says back what the agent was given.
        if kind == "context_usage":
            self.context = {
                "percentage": step.get("percentage"),
                "totalTokens": step.get("totalTokens"),
                "maxTokens": step.get("maxTokens", 1_000_000),
                "threshold": step.get("threshold"),
            }
            return
        if kind == "compact":
            await self._emit({
                "type": "compacted",
                "beforePercent": step.get("beforePercent"),
                "beforeTokens": step.get("beforeTokens"),
                "trigger": "auto",
            })
            return
        if kind == "limits":
            for entry in step.get("limits") or []:
                self.limits[str(entry.get("type"))] = dict(entry)
            await self._emit({"type": "limits", "limits": sorted(self.limits.values(), key=lambda e: e["type"])})
            return
        if kind == "account":
            self.account.update(step.get("account") or {})
            return
        if kind == "remote":
            self.remote = {"state": str(step.get("state", "off")), "url": str(step.get("url", ""))}
            await self._emit({"type": "remote", **self.remote})
            return
        if kind == "page":
            # Through the same icon and placeholders the real tool fills
            # in, so a page in a spec or the README's film is the page the
            # agent would publish; the browser check is the real tool's.
            from . import page_icons, page_parts
            from .pages import Pages

            source = page_icons.wear(str(step.get("html", "")), str(step.get("icon", page_icons.DEFAULT)))
            filled = page_parts.fill(source, self.root)
            name = Pages(self.state_dir).save(str(step.get("name", "page")), source, filled.html)
            self._counter += 1
            tool = f"page-{self._counter}"
            await self._emit({"type": "tool_use", "id": tool, "name": "mcp__nexttex__publish_page",
                              "input": {"name": name}})
            await self._emit({"type": "tool_done", "id": tool, "name": "mcp__nexttex__publish_page",
                              "ms": 900, "ok": True})
            await self._emit({"type": "page", "name": name})
            return
        if kind == "refused":
            await self._emit({
                "type": "refused", "tool": step.get("tool", "Edit"), "toolId": "",
                "headline": step.get("headline", ""), "detail": step.get("detail", ""),
            })
            return

        if kind == "inject":
            # A turn the CLI will begin on its own once this one ends, for
            # a message from another session or a notice: kept, and started
            # after `done`, the way the real CLI's arrives.
            self._later.append(step)
            return

        if kind == "text":
            text = str(step.get("text", ""))
            # In pieces, so the stream itself is exercised rather than a
            # single lump that would never show the caret or the batching.
            pieces = max(1, min(len(text), int(step.get("pieces", 4))))
            size = max(1, len(text) // pieces)
            for index in range(0, len(text), size):
                await self._emit({"type": "text", "text": text[index : index + size]})
                await asyncio.sleep(STREAM_SECONDS / pieces)
            await self._emit({"type": "text_end"})

        elif kind == "tool":
            self._counter += 1
            # A pair, not one event.  A real turn always finishes the calls
            # it starts, so a stand-in whose tool rows never complete is a
            # stand-in kinder than the thing it stands in for, which is the
            # failure the parity test exists to catch.  The step gains an
            # optional `ms` so a spec can assert a number it chose, and
            # every script written before this keeps working.
            await self._tool(
                step.get("name", "Read"),
                step.get("input") or {},
                int(step.get("ms", 40)),
                bool(step.get("ok", True)),
            )

        elif kind == "edit":
            await self._edit(step)

        elif kind == "permission":
            decision = await self._permission(step)
            if decision == "deny" and step.get("stop_if_denied", True):
                raise asyncio.CancelledError

        elif kind == "run_script":
            # Through the session's runner, as the real tool goes, so the
            # pane in the browser follows the agent's run.
            name = str(step.get("name", ""))
            await self._tool("mcp__nexttex__run_script", {"name": name}, 12, True)
            if self.run_script is not None:
                await self.run_script(self.root / "scripts" / f"{name}.py")

        elif kind == "show_page":
            # Through the same callback the model's tool uses, so the
            # event, the strip and the pane are all exercised.
            document = str(step.get("document", ""))
            page = int(step.get("page", 1))
            await self._tool(
                "mcp__nexttex__show_page", {"document": document, "page": page}, 12, True,
            )
            if self.show_page is not None:
                self.show_page(document, page)

        elif kind == "goto":
            # Through the session's reveal, as the real tool goes, so the
            # editor and the strip that follows it are both exercised.
            path = str(step.get("path", ""))
            line = int(step.get("line", 1))
            await self._tool("mcp__nexttex__goto", {"path": path, "line": line}, 12, True)
            if self.reveal is not None:
                self.reveal(path, line)

        elif kind == "list_comments":
            # Through the session's own reading, as the real tool goes.
            path = str(step.get("path", ""))
            await self._tool("mcp__nexttex__list_comments", {"path": path}, 12, True)
            self._threads = self.comments(path) if self.comments is not None else []

        elif kind == "reply_to_comment":
            # Answers the thread named, or the first one the last listing
            # found, through the session's writer, so the reply lands in
            # the thread under the agent's name as a real one does.
            thread = str(step.get("thread", "")) or (self._threads[0]["id"] if self._threads else "")
            text = str(step.get("text", ""))
            await self._tool("mcp__nexttex__reply_to_comment", {"thread": thread, "text": text}, 12, True)
            if self.reply_comment is not None and thread:
                self.reply_comment(thread, text)

        elif kind == "remember":
            # Writes for real, through the same callback the model's tool
            # uses, so the panel and the prompt section are both exercised.
            note = str(step.get("note", ""))
            _kept, message = self.remember_note(note)
            await self._tool("mcp__nexttex__remember", {"note": note}, 12, True)
            await self._emit({"type": "text", "text": message})
            await self._emit({"type": "text_end"})

        elif kind == "thinking":
            # No text, only the fact of it.  The panel shows that the model
            # is reasoning and never what the reasoning says.
            await self._emit({"type": "thinking"})
            await asyncio.sleep(float(step.get("seconds", 0.05)))
            await self._emit({"type": "thinking_end",
                              "ms": int(step.get("ms", 50))})

        elif kind == "notice":
            await self._emit({"type": "notice",
                              "message": step.get("message", "")})

        elif kind == "error":
            await self._emit({"type": "error", "message": step.get("message", "")})

        elif kind == "context":
            # What this turn was given ahead of the question, said back as
            # the answer, so a browser test can see that a `/` command in
            # the composer was expanded before the model saw it.
            given = self.contexts[-1] if self.contexts else ""
            await self._emit({"type": "text",
                              "text": given or "Nothing came ahead of the question."})
            await self._emit({"type": "text_end"})

        elif kind == "wait":
            await asyncio.sleep(float(step.get("seconds", 0.1)))

        elif kind == "vanish":
            raise Vanish

    async def _tool(self, name: str, args: dict, ms: int, ok: bool) -> None:
        """One tool call, started and finished, the way a real one is.

        With the gap in the middle, which is the part that matters. A real
        call takes time between its two events, and that gap is the whole
        window in which the panel says what is being done; emitting the
        pair back to back made the stand-in report every call as having
        started and finished before anything could draw, so the activity
        line went straight back to "Thinking" and a browser spec asserting
        on it could not see the case a writer sees. The scripted duration
        is the wait, so a spec that wants a visible call asks for a longer
        one and the rest stay fast.
        """
        self._counter += 1
        identifier = f"scripted-tool-{self._counter}"
        # Remembered, so a card scripted after this call can name it the way
        # the real fence does. Without it the browser tier saw two rows
        # where a writer sees one, and could not see the tense the row above
        # an open card uses.
        self._last_tool_id = identifier
        await self._emit({
            "type": "tool_use", "id": identifier, "name": name, "input": args,
        })
        await asyncio.sleep(min(ms, 3000) / 1000)
        await self._emit({
            "type": "tool_done", "id": identifier, "name": name,
            "ms": ms, "ok": ok,
        })

    async def _edit(self, step: dict) -> None:
        """A real write, so everything downstream of one runs for real."""
        relative = str(step.get("path", ""))
        target = (self.root / relative).resolve()
        if not (target == self.root or self.root in target.parents):
            await self._emit({"type": "error", "message": "outside the project"})
            return
        try:
            before = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            before = ""

        after = step.get("text")
        if after is None:
            find, replace = step.get("find", ""), step.get("replace", "")
            after = before.replace(find, replace, 1) if find else before
        after = str(after)

        # Where the write is about to land, before it lands, which is what
        # the real fence emits from the moment it approves the call. The
        # gap after it is deliberate and is the only reason a browser spec
        # can tell "the editor went there first" from "the editor went
        # there afterwards", which is the whole feature.
        line = first_changed_line(before, after)
        await self._emit({"type": "focus", "path": relative, "line": line})
        await asyncio.sleep(float(step.get("before_ms", 250)) / 1000)

        if step.get("as") == "sdk" and self.on_edit is not None:
            # The order the real agent's Write takes: the CLI puts the file
            # on disk itself, where the watcher can see it, and NextTex
            # hears about it from the PostToolUse hook a few milliseconds
            # later. `apply_edit` records the write before it makes it.
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(after, encoding="utf-8")
            await asyncio.sleep(float(step.get("hook_ms", 40)) / 1000)
            self.on_edit(target, before, after)
        elif self.apply_edit is not None:
            self.apply_edit(target, after)
        elif self.on_edit is not None:
            target.write_text(after, encoding="utf-8")
            self.on_edit(target, before, after)
        await self._emit({
            "type": "edit", "path": relative, "before": before, "after": after,
        })

    async def _permission(self, step: dict) -> str:
        self._counter += 1
        request_id = f"scripted-perm-{self._counter}"
        # Three positions, and this stand-in has to model all of them or a
        # browser spec cannot see the case a writer actually runs into.  It
        # used to approve whatever the script said whenever the switch was
        # on, which is a stand-in kinder than the thing it stands in for.
        #
        # A step says what holds it back with `holds`, in the vocabulary the
        # real fence uses: "outside", "control" or "network".  The middle
        # position asks about those three and runs everything else,
        # including the compound commands it used to card; the last position
        # asks about nothing.
        holds = step.get("holds") or ("network" if step.get("uncovered") else "")
        rule = step.get("rule", "Bash:echo")
        silent = (
            self.mode == "all"
            or (self.mode == "project" and not holds)
            # An answer given earlier in this conversation, which the real
            # fence consults in the same place. Without this the stand-in
            # asked again, so a browser spec could see the button and not
            # what pressing it buys.
            or (rule and rule in self._conversation_allow)
        )
        if silent:
            # The same pre-decided card the real fence emits, so the browser
            # specs exercise what a writer would actually see.
            await self._emit({
                "type": "permission",
                "id": f"auto-{self._counter}",
                "tool": step.get("tool", "Bash"),
                "toolId": getattr(self, "_last_tool_id", ""),
                "rule": rule,
                "decision": (
                    "conversation"
                    if rule and rule in self._conversation_allow
                    else "auto"
                ),
                "headline": step.get("headline", "Run a shell command"),
                "detail": step.get("detail", "echo hello"),
                "consequence": step.get("consequence", ""),
                "reason": step.get("reason", ""),
            })
            return "allow"
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        card = {
            "type": "permission",
            "id": request_id,
            "tool": step.get("tool", "Bash"),
            "toolId": getattr(self, "_last_tool_id", ""),
            "rule": step.get("rule", "Bash:echo"),
            "headline": step.get("headline", "Run a shell command"),
            "detail": step.get("detail", "echo hello"),
            "consequence": step.get("consequence", ""),
            "reason": step.get("reason", ""),
        }
        self._pending_cards[request_id] = card
        await self._emit(card)
        try:
            answer = await future
        except asyncio.CancelledError:
            return "deny"
        finally:
            self._pending.pop(request_id, None)
            self._pending_cards.pop(request_id, None)
        if answer == "conversation" and rule:
            self._conversation_allow.add(rule)
        return answer
