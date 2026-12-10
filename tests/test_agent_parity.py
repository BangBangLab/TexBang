"""One contract, four implementations, no Protocol to hold them together.

The agent is duck-typed: `ProjectSession` and the HTTP routes use a dozen
members, and four classes provide them -- the Claude one, the OpenAI one,
the scripted stand-in the browser tests drive, and the pair that stand in
for no agent at all.  Nothing in the language checks that they agree, and
the project has already paid for that twice: a constructor keyword added to
one of them turned every project open into a 500 for the other three, and a
guard added to the real agents was left out of the stand-in, so the browser
tests stopped covering it without anybody noticing.

These tests are that missing check.  They assert the shape, and then the
handful of promises the interface is actually built on -- above all that a
question always produces a `done`, because everything the panel does after
a question is keyed on one arriving.
"""

import asyncio
import inspect

import pytest

from nexttex.modes import MODES
from nexttex.providers import NoAgent, Unavailable
from nexttex.scripted_agent import ScriptedAgent

try:
    from nexttex.agent import ProjectAgent
except ImportError:                                  # no SDK on this machine
    ProjectAgent = None


#: What ProjectSession and the routes call.  Adding to this list is how a
#: new member gets carried to every implementation instead of one.
CONTRACT = (
    "ask", "events", "disconnect", "interrupt", "reset", "current_why",
    "resolve_permission", "set_model",
)
#: Read, not called: `busy` and `idle_seconds` are properties everywhere.
ATTRIBUTES = ("model", "usage", "busy", "idle_seconds", "mode",
              "pending_cards")


def build(kind, tmp_path):
    project = tmp_path / "project"
    state = project / ".nexttex"
    state.mkdir(parents=True, exist_ok=True)
    (project / "main.tex").write_text("x", encoding="utf-8")
    if kind is NoAgent:
        return NoAgent()
    if kind is Unavailable:
        return Unavailable("no sdk here")
    return kind(project, state)


KINDS = [NoAgent, Unavailable, ScriptedAgent]
if ProjectAgent is not None:
    KINDS.append(ProjectAgent)

IDS = [k.__name__ for k in KINDS]


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_every_agent_has_the_whole_contract(kind, tmp_path):
    agent = build(kind, tmp_path)
    missing = [name for name in CONTRACT if not callable(getattr(agent, name, None))]
    assert not missing, f"{kind.__name__} is missing {missing}"
    absent = [name for name in ATTRIBUTES if not hasattr(agent, name)]
    assert not absent, f"{kind.__name__} is missing {absent}"


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_the_members_that_must_be_awaitable_are(kind, tmp_path):
    agent = build(kind, tmp_path)
    for name in ("ask", "disconnect", "interrupt", "reset", "set_model"):
        assert inspect.iscoroutinefunction(getattr(agent, name)), (
            f"{kind.__name__}.{name} is not awaitable"
        )


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_usage_carries_the_fields_the_footer_reads(kind, tmp_path):
    agent = build(kind, tmp_path)
    for field in ("turns", "costUsd", "inputTokens", "outputTokens", "model"):
        assert field in agent.usage, f"{kind.__name__}.usage has no {field}"


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_nothing_is_busy_before_it_is_asked_anything(kind, tmp_path):
    agent = build(kind, tmp_path)
    assert agent.busy is False
    assert agent.current_why() == ""
    assert agent.idle_seconds >= 0.0
    # Idle *seconds*, not the monotonic clock: NoAgent used to report the
    # machine's uptime, which reads as half a year of neglect.
    assert agent.idle_seconds < 60 * 60


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_stop_is_never_a_silent_no_op(kind, tmp_path):
    """Even with nothing running, the panel is told the turn is over.

    This is the state a turn that died without a `done` leaves behind, and
    Stop is the writer's one escape from it.
    """
    async def scenario():
        agent = build(kind, tmp_path)
        await agent.interrupt()
        return await asyncio.wait_for(agent._queue().get(), timeout=2)

    event = asyncio.run(scenario())
    assert event["type"] == "done", event


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_resolving_a_permission_nobody_asked_for_is_false_not_a_crash(kind, tmp_path):
    agent = build(kind, tmp_path)
    assert agent.resolve_permission("perm-nothing", "allow") is False


@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_an_agent_with_nothing_running_can_be_reset(kind, tmp_path):
    async def scenario():
        agent = build(kind, tmp_path)
        await agent.reset()
        assert agent.busy is False

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kind",
    [k for k in KINDS if k not in (NoAgent, Unavailable)],
    ids=[k.__name__ for k in KINDS if k not in (NoAgent, Unavailable)],
)
def test_a_second_question_while_one_is_running_is_refused(kind, tmp_path):
    """The route turns this into a 409 and the panel queues it.

    An agent that quietly accepted the second question would drop the
    first turn's task on the floor and leave its `done` unsent.
    """
    async def scenario():
        agent = build(kind, tmp_path)
        agent._turn = asyncio.create_task(asyncio.sleep(5))
        try:
            assert agent.busy is True
            with pytest.raises(RuntimeError):
                await agent.ask("and another thing")
        finally:
            agent._turn.cancel()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kind",
    [k for k in KINDS if k not in (NoAgent, Unavailable)],
    ids=[k.__name__ for k in KINDS if k not in (NoAgent, Unavailable)],
)
def test_a_conversation_cannot_be_cleared_out_from_under_a_running_turn(kind, tmp_path):
    """The route answers 409 and the button is disabled, but this is the
    guard those two rest on: archiving the transcript while a turn is still
    writing into it leaves the record and the panel disagreeing."""
    async def scenario():
        agent = build(kind, tmp_path)
        agent._turn = asyncio.create_task(asyncio.sleep(5))
        try:
            with pytest.raises(RuntimeError):
                await agent.reset()
        finally:
            agent._turn.cancel()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", KINDS, ids=[k.__name__ for k in KINDS])
def test_every_agent_can_say_where_its_permission_control_is(kind, tmp_path):
    """A route reads this on every agent, so every agent has to answer.

    `set_mode` is deliberately *not* on all of them: the no-agent pair
    never puts a card up, and the interface decides whether to draw the
    control by asking whether that method exists. The Claude agent and,
    since the backlog close-out, the OpenAI one ask before a script runs
    and have it. So the probe and the method have to agree, and the way to
    keep them agreeing is to say it here rather than to trust that they do.
    """
    agent = build(kind, tmp_path)
    assert agent.mode in MODES
    if callable(getattr(agent, "set_mode", None)):
        agent.set_mode("project")
        assert agent.mode == "project"
        with pytest.raises(ValueError):
            agent.set_mode("nonsense")
    else:
        # Nothing to move, so it stays where it is rather than pretending.
        assert agent.mode == "ask"


def test_the_browser_s_copy_of_first_changed_line_has_the_same_answers():
    """One answer, two implementations, in two languages.

    Python has one copy, in `nexttex/lines.py`, shared by the fence, the
    stand-in and the OpenAI agent. The browser has the other, in
    `frontend/src/store.ts`, because the editor needs it without a round
    trip and it cannot import Python. Nothing in either language would
    notice them drifting, so these are the cases both are held to, and
    `frontend/src/store.test.ts` carries the same list with a comment
    naming this test.
    """
    from nexttex.lines import first_changed_line

    cases = [
        ("a\nb\nc", "a\nb\nc", 1),
        ("a\nb", "A\nb", 1),
        ("a\nb\nc", "a\nB\nc", 2),
        ("a\nb", "a\nb\nc", 3),
        ("a\nb\nc", "a\nc", 2),
        ("", "the first sentence", 1),
    ]
    for before, after, line in cases:
        assert first_changed_line(before, after) == line, (before, after)


# R-055.  Two promises the panel is built on and only one implementation
# kept.  A turn cancelled by anything other than `interrupt` emitted no
# `done` at all, so the Stop button stayed up for ever over a turn that had
# already stopped; and `pending_cards`, which a reloading browser asks every
# agent for, existed on one of the four, with the route papering over the
# other three with a `getattr` default.  A default in the caller is the
# shape of the bug this file exists to catch: it makes the contract
# optional, silently, at the one place that can see all four.

@pytest.mark.parametrize("kind", KINDS, ids=IDS)
def test_every_agent_can_be_asked_what_it_is_waiting_on(kind, tmp_path):
    agent = build(kind, tmp_path)
    assert isinstance(agent.pending_cards, list)


@pytest.mark.parametrize(
    "kind",
    [k for k in KINDS if k not in (NoAgent, Unavailable)],
    ids=[k.__name__ for k in KINDS if k not in (NoAgent, Unavailable)],
)
def test_a_turn_cancelled_from_outside_still_ends(kind, tmp_path, monkeypatch):
    """`interrupt` is not the only way a turn stops.

    The session reaper cancels one on eviction, a shutdown cancels one, and
    a test cancels one.  Every such ending is invisible to the browser,
    which is waiting on `done` and on nothing else, so the turn was over
    and the panel still said it was thinking with a Stop button that then
    really was a no-op.
    """
    async def scenario():
        agent = build(kind, tmp_path)
        if isinstance(agent, ScriptedAgent):
            agent.script_name = "slow"
        if ProjectAgent is not None and isinstance(agent, ProjectAgent):
            async def stream(*arguments, **named):
                await asyncio.sleep(30)

            monkeypatch.setattr(agent, "_stream", stream, raising=False)
        seen = []

        async def drain():
            async for event in agent.events():
                seen.append(event)

        reader = asyncio.create_task(drain())
        await agent.ask("hello")
        await asyncio.sleep(0.05)
        agent._turn.cancel()
        for _ in range(40):
            await asyncio.sleep(0.02)
            if any(event["type"] == "done" for event in seen):
                break
        reader.cancel()
        return seen

    seen = asyncio.run(scenario())
    endings = [event for event in seen if event["type"] == "done"]
    assert len(endings) == 1, f"{kind.__name__} ended {len(endings)} times: {seen}"


#: What the session hands every provider at construction, by keyword.  A
#: provider that accepts one of these and drops it is the shape of the
#: stand-in that took `run_script` and kept no attribute for it: its
#: script step then raised inside the scripted turn, which the browser
#: tier saw as an error row where a run should have been.
CALLBACKS = ("compile_now", "documents", "run_script", "apply_edit", "on_edit",
             "reveal", "show_page", "diagnostics", "editor_state", "remember",
             "revise_memory")


@pytest.mark.parametrize("kind", [ScriptedAgent, ProjectAgent])
def test_every_callback_the_session_hands_over_is_kept(kind, tmp_path):
    if kind is None:
        pytest.skip("no SDK here")
    project = tmp_path / "project"
    state = project / ".nexttex"
    state.mkdir(parents=True, exist_ok=True)
    (project / "main.tex").write_text("x", encoding="utf-8")
    handed = {name: (lambda *a, **k: None) for name in CALLBACKS}
    made = kind(project, state, **handed)
    for name in CALLBACKS:
        kept = getattr(made, {"remember": "remember_note",
                              "revise_memory": "revise_memory_note"}.get(name, name), None)
        assert kept is not None, f"{kind.__name__} accepted {name} and kept nothing"
