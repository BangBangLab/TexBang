"""Session event delivery and reporting for background tasks."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging

log = logging.getLogger("nexttex.session")


#: What a subscriber's queue receives instead of an event when the server
#: has given up on it.  The SSE generator ends its response on seeing this,
#: which is what makes the browser's EventSource reconnect.
CLOSED = object()


def force_push_sentinel(
    queue: asyncio.Queue,
    sentinel: object = CLOSED,
    *,
    drain: bool = False,
) -> None:
    """Enqueue `sentinel` into a bounded queue without blocking, evicting oldest entries if full."""
    if drain:
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
    while True:
        try:
            queue.put_nowait(sentinel)
            return
        except asyncio.QueueFull:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                return


class Broadcaster:
    """Fan out one event stream to every connected browser tab."""

    def __init__(self, after: Callable[[dict], None] | None = None) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        # Resolve project-specific fields once before subscribers see them.
        self._after = after

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=512)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    @property
    def watchers(self) -> int:
        """How many browsers are holding this project's event stream open."""
        return len(self._subscribers)

    async def publish(self, event: dict) -> None:
        if self._after is not None:
            self._after(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A tab that has stopped reading must not stall the server
                # or block every other tab.
                #
                # Dropping it from the set is not enough on its own, and the
                # comment that used to sit here claimed otherwise: the
                # generator is still reading that queue, so it would serve
                # 512 stale events and then keepalive on a queue nobody ever
                # writes to again.  EventSource never sees an error, so it
                # never reconnects, and the tab shows a frozen project for
                # as long as it stays open.  Emptying the queue and leaving
                # a sentinel ends the response instead, which is the event
                # the browser actually reacts to.
                self._subscribers.discard(queue)
                self._close(queue)

    @staticmethod
    def _close(queue: asyncio.Queue) -> None:
        force_push_sentinel(queue, CLOSED, drain=True)


def spawn(coro, what: str) -> asyncio.Task | None:
    """Start a task nobody awaits, and make sure it cannot fail in silence.

    Without the callback, an exception in one of these is delivered when
    the task is garbage collected -- as a warning, on a thread nobody is
    reading, possibly minutes later and possibly never.  Every one of these
    tasks is doing something the interface depends on.

    Returns None when there is no loop to start it on.  That became
    reachable when writes stopped coming only from request handlers: a
    shared document is flushed on shutdown and from tests, on threads with
    no loop running, and `create_task` raising there would turn "the file
    was written" into "the file was written and then an exception".  The
    work skipped is always a rebuild or a broadcast -- worth having, never
    worth losing the write for.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        log.debug("%s was skipped: no event loop is running", what)
        return None
    task = asyncio.create_task(coro)

    def done(finished: asyncio.Task) -> None:
        if finished.cancelled():
            return
        error = finished.exception()
        if error is not None:
            log.error("%s failed: %s: %s", what, type(error).__name__, error)

    task.add_done_callback(done)
    return task
