"""Keep citation-to-PDF matches current for the readers of one project."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time

from nexttex.paperpdfs import PaperPdfs, can_read as can_read_pdfs
from nexttex.project import Project
from server.events import Broadcaster, spawn


class PaperLinks:
    def __init__(
        self, project: Project, inputs: Callable[[], tuple[list[str], list, list[str], set[str]]],
        events: Broadcaster,
    ) -> None:
        self.project = project
        self.inputs = inputs
        self.events = events
        self.closing = False
        self.index = PaperPdfs(project.root, project.state_dir)
        self._seeded = False
        self._started = False
        self._lock = asyncio.Lock()
        self._timer: asyncio.TimerHandle | None = None
        self._reseed = False
        self._reading: asyncio.Task | None = None
        #: When the answer last changed, in milliseconds, so a browser keeps
        #: the newest when the first ask and a change cross on the way.
        self.version = 0

    async def links(self) -> dict:
        """Each citation key with a PDF on disk, for the hover card and the
        typeset bibliography. The first ask lists the project's PDFs from
        the file tree and answers from the cheap steps; the PDFs that need
        reading for their DOI are read after, one at a time, and the
        answer is published again if it changed."""
        if not self._seeded:
            # Started before the walk, so an event that lands while the
            # first answer is being worked out is followed, not dropped.
            self._started = True
            await self._refresh(seed=True, announce=False)
        return self.index.as_dict()

    def follow(self, event: dict) -> None:
        """A PDF or a `.bib` changed, or the References drawer imported:
        the answer may have changed, so it is worked out again, once, a
        second after the last such event."""
        if not self._started or self.closing:
            return
        kind = event.get("type")
        if kind == "files_changed":
            wanted = self.index.touched(event.get("paths") or [])
            if event.get("structural"):
                wanted = "reseed"
            if not wanted:
                return
            # A folder made, moved or deleted names the folder, not its
            # PDFs, so the list is walked again.
            self._reseed = self._reseed or wanted == "reseed"
        elif not (kind == "library_scan" and event.get("phase") in ("done", "stopped")):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._timer is not None:
            self._timer.cancel()
        self._timer = loop.call_later(1.0, lambda: spawn(
            self._refresh(seed=self._reseed), "matching citations to their PDFs",
        ))

    async def _refresh(self, seed: bool = False, announce: bool = True) -> None:
        # One at a time. The first ask's walk and a watcher event's refresh
        # ran side by side, and the first, slower and from an older walk,
        # finished last and put back a list without the PDF that had just
        # landed, with the newer version.
        async with self._lock:
            await self._refresh_now(seed, announce)

    async def _refresh_now(self, seed: bool, announce: bool) -> None:
        if self.closing:
            return
        if seed and self._seeded and not announce:
            # A second first ask, behind the one that has just seeded.
            return
        self._reseed = False
        before = self.index.as_dict()

        def work() -> set[str]:
            if seed:
                self.index.seed(self.project.tree())
            bibs, papers, sources, skip = self.inputs()
            self.index.resolve(bibs, papers, sources, skip=skip)
            return skip

        skip = await asyncio.to_thread(work)
        self._seeded = True
        after = self.index.as_dict()
        if after != before:
            # A clock rather than a count, so a server restarted under an
            # open tab still says newer.
            self.version = max(self.version + 1, time.time_ns() // 1_000_000)
        if announce and after != before and not self.closing:
            await self.events.publish(
                {"type": "paper_pdfs_changed", "links": after, "version": self.version}
            )
        self._read_later(skip)

    def _read_later(self, skip: set[str]) -> None:
        """Read, in the background, the PDFs step 3 needs and has not read."""
        if self.closing or not self.index.wanting or not can_read_pdfs():
            return
        if self._reading is not None and not self._reading.done():
            return
        pending = self.index.unread(skip)
        if not pending:
            return

        async def read() -> None:
            await asyncio.to_thread(
                self.index.read_pending, pending, stopped=lambda: self.closing,
            )
            if not self.closing:
                await self._refresh()

        self._reading = spawn(read(), "reading the project's PDFs for their DOIs")

    def close(self) -> None:
        self.closing = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._reading is not None and not self._reading.done():
            self._reading.cancel()
