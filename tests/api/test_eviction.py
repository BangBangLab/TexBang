"""Opening a project used to be a one way door.

Nothing evicted a session. The reaper disconnected an idle agent and left
everything else resident, so fifty projects touched over a week meant fifty
CRDT stores, symbol caches, dependency graphs and libraries held until the
server was restarted, on a machine somebody is also trying to write on.

A session can always be rebuilt from disk, so evicting one is never about
losing state. It is about what would be interrupted, which is what `in_use`
answers and what most of this file is about.
"""

import asyncio
import time

from server import main as server_main


def reap(client) -> None:
    """Run one pass of the reaper on the loop the app is running on.

    Not `asyncio.run`. The CRDT objects a session holds are bound to the
    thread that built them, so closing a session from a fresh loop on the
    test's own thread makes pycrdt panic outright. That is worth knowing
    rather than working around: it is why the reaper is a task on the app's
    loop and could not be, say, a thread.
    """
    client.portal.call(server_main._reap_once)


def gone_stale(session):
    """Put the last request far enough back to be past any timeout."""
    session.touched = time.monotonic() - server_main.SESSION_IDLE_TIMEOUT - 1


def test_a_project_nobody_is_using_is_given_back(client, opened):
    session = server_main.session_for(opened["id"])
    gone_stale(session)

    reap(client)

    assert opened["id"] not in server_main.SESSIONS


def test_and_the_next_request_simply_opens_it_again(client, opened):
    """Which is why evicting is safe: the door swings both ways."""
    first = server_main.session_for(opened["id"])
    gone_stale(first)
    reap(client)

    answer = client.get(f"/api/projects/{opened['id']}/tree")
    assert answer.status_code == 200
    assert server_main.session_for(opened["id"]) is not first


def test_a_project_touched_recently_is_left_alone(client, opened):
    session = server_main.session_for(opened["id"])
    reap(client)
    assert server_main.SESSIONS[opened["id"]] is session


def test_a_browser_holding_the_event_stream_keeps_it(client, opened):
    session = server_main.session_for(opened["id"])
    gone_stale(session)
    queue = session.events.subscribe()
    try:
        assert session.in_use()
        reap(client)
        assert opened["id"] in server_main.SESSIONS
    finally:
        session.events.unsubscribe(queue)


def test_a_browser_holding_an_editing_socket_keeps_it(client, opened):
    session = server_main.session_for(opened["id"])
    gone_stale(session)
    session.sync.rooms["main.tex"] = [object()]
    try:
        assert session.in_use()
        reap(client)
        assert opened["id"] in server_main.SESSIONS
    finally:
        session.sync.rooms.clear()


def test_asking_for_a_session_counts_as_using_it(client, opened):
    session = server_main.session_for(opened["id"])
    gone_stale(session)
    was = session.touched

    # Any route at all: they all come through `session_for`.
    client.get(f"/api/projects/{opened['id']}/tree")

    assert session.touched > was
    reap(client)
    assert opened["id"] in server_main.SESSIONS


def test_one_session_failing_does_not_strand_the_others(client, project_dir, monkeypatch, caplog):
    """The per-session catch, which was already here and is now load-bearing
    for eviction too rather than only for the agent."""
    import logging

    first = client.post("/api/projects", json={"path": str(project_dir)}).json()
    session = server_main.session_for(first["id"])
    gone_stale(session)

    async def refuse():
        raise RuntimeError("a test, deliberately")

    monkeypatch.setattr(session, "close", refuse)
    with caplog.at_level(logging.WARNING, logger="nexttex.server"):
        reap(client)
    assert "could not reap the idle session" in caplog.text


def test_evicting_collects_the_blobs_nothing_refers_to(client, opened, monkeypatch):
    """Collection walks the whole store and only ever ran when somebody
    emptied the trash, so a writer who never empties it kept every thinned
    blob forever. Eviction is the one moment a project is certainly idle."""
    session = server_main.session_for(opened["id"])
    gone_stale(session)

    collected: list[bool] = []
    monkeypatch.setattr(
        session.history, "collect", lambda *a, **k: collected.append(True)
    )

    reap(client)

    assert collected == [True]
    assert opened["id"] not in server_main.SESSIONS


def test_a_new_session_is_due_for_its_first_sweep(client, opened):
    """The bug underneath the one below, stated so it cannot come back.

    `collected_at` is compared against `time.monotonic()`, and monotonic's
    zero is an arbitrary point rather than any epoch, so the old 0.0 sentinel
    quietly meant "swept at boot" instead of "never swept".  Nothing was
    collected for the first hour of a machine's uptime, and every install
    starts this server at login.

    Written as a question about the gap rather than about the value, so it
    holds whatever the clock happens to read.
    """
    session = server_main.session_for(opened["id"])
    assert (
        time.monotonic() - session.collected_at > server_main.COLLECT_EVERY
    ), "a session that has never been swept must be due for one"


def test_a_session_is_closed_before_its_blobs_are_swept(client, opened, monkeypatch):
    """Closing flushes documents that are still pending, and each of those
    writes a version. Sweeping first took its picture of what is referenced
    before those lines existed."""
    session = server_main.session_for(opened["id"])
    gone_stale(session)

    order: list[str] = []
    monkeypatch.setattr(session.history, "collect", lambda *a, **k: order.append("swept"))
    original = session.close

    async def closing():
        order.append("closed")
        await original()

    monkeypatch.setattr(session, "close", closing)
    reap(client)
    assert order == ["closed", "swept"]


def slow_closing(session):
    """Make a session's close block until the test says, and say when it
    has started. Returns the two events."""
    import threading

    inside = threading.Event()
    may_finish = threading.Event()
    real = session.close

    async def slow_close():
        inside.set()
        await asyncio.to_thread(may_finish.wait, 5)
        return await real()

    session.close = slow_close
    return inside, may_finish


def test_a_request_during_a_close_waits_for_it_and_is_then_served(client, opened):
    """`close()` awaits, and between popping a session and finishing with
    it there was a window: any request arriving in it built a fresh session
    over the same project, so one project had two sets of documents, two
    compile schedulers and two watchers, both flushing to the same files.

    The window is shut, and a request arriving in it used to be told 503
    and to try again in a moment. A moment is all the close ever is, so
    the request now waits it out and is answered, by a session built after
    the old one has gone.
    """
    import threading

    from server import main as server_main

    project_id = opened["id"]
    session = server_main.SESSIONS[project_id]
    inside, may_finish = slow_closing(session)
    answers: list = []

    def ask():
        answers.append(client.get(f"/api/projects/{project_id}/tree"))

    asking = threading.Thread(target=ask)
    try:
        client.portal.start_task_soon(
            server_main._close_session, project_id, session
        )
        assert inside.wait(timeout=5), "the close never started"
        asking.start()
        asking.join(timeout=0.5)
        assert asking.is_alive(), "the request was answered while the close was still under way"
        assert not answers
    finally:
        may_finish.set()
    asking.join(timeout=5)
    assert answers, "the request never came back"
    assert answers[0].status_code == 200
    assert server_main.SESSIONS[project_id] is not session
    assert len(
        [s for s in server_main.SESSIONS if s == project_id]
    ) == 1, "a second session was built beside the one going away"


def test_a_close_that_outlasts_the_wait_is_still_a_503(client, opened, monkeypatch):
    """The ceiling is what keeps a close stuck on a disk from holding every
    request to the project for ever: past it, the old answer."""
    from server import main as server_main, runtime as rt

    monkeypatch.setattr(rt, "CLOSE_WAIT_SECONDS", 0.05)
    project_id = opened["id"]
    session = server_main.SESSIONS[project_id]
    inside, may_finish = slow_closing(session)
    try:
        client.portal.start_task_soon(
            server_main._close_session, project_id, session
        )
        assert inside.wait(timeout=5), "the close never started"

        answer = client.get(f"/api/projects/{project_id}/tree")

        assert answer.status_code == 503
        assert "closing" in answer.json()["detail"]
        assert len(
            [s for s in server_main.SESSIONS if s == project_id]
        ) <= 1, "a second session was built beside the one going away"
    finally:
        may_finish.set()


def test_a_socket_arriving_during_a_close_is_not_served_by_the_closing_session(client, opened):
    """The HTTP middleware does not see the websocket scope, and the socket
    route looked the session up in the table before asking `session_for`,
    so a browser reconnecting its document during a close was handed the
    session whose documents were being flushed and closed. It waits like
    everything else now, and is served by the session built afterwards."""
    import threading

    from server import main as server_main

    project_id = opened["id"]
    session = server_main.SESSIONS[project_id]
    file_id = session.collab.file_id_for("main.tex")
    inside, may_finish = slow_closing(session)
    served_by: list = []

    def connect():
        with client.websocket_connect(
            f"/api/projects/{project_id}/sync/text/{file_id}"
        ) as socket:
            socket.receive_bytes()
            served_by.append(server_main.SESSIONS.get(project_id))

    connecting = threading.Thread(target=connect)
    try:
        client.portal.start_task_soon(
            server_main._close_session, project_id, session
        )
        assert inside.wait(timeout=5), "the close never started"
        connecting.start()
        connecting.join(timeout=0.5)
        assert not served_by, "the socket was served while the close was still under way"
    finally:
        may_finish.set()
    connecting.join(timeout=5)
    assert served_by and served_by[0] is not session


def test_changing_the_provider_closes_each_project_behind_the_same_guard(client, opened, monkeypatch):
    """The provider route closed every open session bare and cleared the
    table afterwards, so a request arriving while one was still flushing
    built a second session over the same project: the window the eviction
    path had already closed, left open on the other path."""
    import threading

    from server import main as server_main, runtime as rt

    project_id = opened["id"]
    session = server_main.SESSIONS[project_id]
    inside, may_finish = slow_closing(session)
    monkeypatch.setattr(rt, "CLOSE_WAIT_SECONDS", 0.05)
    try:
        future = client.portal.start_task_soon(
            server_main.agent_provider, "none", "", "", None,
        )
        assert inside.wait(timeout=5), "the close never started"
        answer = client.get(f"/api/projects/{project_id}/tree")
        assert answer.status_code == 503
        assert "closing" in answer.json()["detail"]
    finally:
        may_finish.set()
        try:
            future.result(timeout=5)
        except Exception:
            pass
