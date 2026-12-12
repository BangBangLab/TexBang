"""The latest HTML page for each document, shared by its readers and exports."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from nexttex import webbuild
from nexttex.atomic import write_atomically

log = logging.getLogger(__name__)
DEBOUNCE = 1.5


@dataclass
class _Document:
    name: str
    result: dict | None = None
    revision: int = 0
    stale: bool = True
    error: str = ""
    conflict: bool = False
    requested: bool = False
    listeners: set[asyncio.Queue] = field(default_factory=set)
    task: asyncio.Task | None = None
    timer: asyncio.TimerHandle | None = None

    def status(self) -> dict:
        return {"document": self.name, "result": self.result, "stale": self.stale,
                "building": self.task is not None, "error": self.error}

    def notify(self) -> None:
        # Each message is a full snapshot. Slow or reconnecting readers only need the last.
        state = self.status()
        for queue in self.listeners:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(state)


def affected_documents(paths, names, owners) -> list[str]:
    """Resolve each path once, preserving the visible-first fallback in owners."""
    if not paths:
        return list(names)
    return sorted({name for path in dict.fromkeys(paths) for name in owners(path, names)})


class WebPreviews:
    def __init__(self, project, flush, owners):
        self.project = project
        self.flush = flush
        self.owners = owners
        self.documents: dict[str, _Document] = {}
        self.closed = False
        self.stop = threading.Event()

    @property
    def watching(self):
        return any(doc.listeners for doc in self.documents.values())

    @property
    def in_use(self):
        return self.watching or any(doc.task for doc in self.documents.values())

    def _pointer(self, name: str) -> Path:
        key = hashlib.sha256(name.encode("utf-8")).hexdigest()
        return webbuild.store(self.project.id) / "latest" / key

    def _result(self, build_id: str) -> dict:
        root = webbuild.store(self.project.id) / build_id
        warnings = (root / "warnings.txt").read_text(encoding="utf-8")
        if re.search(r"\b[1-9]\d* fatal errors?\b", warnings, re.I):
            raise webbuild.BuildError(warnings)
        base = f"/api/projects/{self.project.id}/web-builds/{build_id}"
        return {"build": build_id, "preview": f"{base}/site/index.html", "archive": f"{base}/website.zip",
                "warnings": warnings}

    def _document(self, name: str) -> _Document:
        if name not in self.documents:
            doc = _Document(name)
            try:
                build_id = self._pointer(name).read_text().strip()
                directory = webbuild.store(self.project.id) / build_id
                if (re.fullmatch(r"[0-9a-f]{64}", build_id)
                        and (directory / "site/index.html").is_file()
                        and (directory / "website.zip").is_file()):
                    doc.result = self._result(build_id)
            except (OSError, ValueError, webbuild.BuildError):
                pass
            self.documents[name] = doc
        return self.documents[name]

    def _schedule(self, doc: _Document) -> None:
        if doc.timer:
            doc.timer.cancel()
            doc.timer = None
        if doc.listeners and self.project.config.autocompile and doc.stale and not doc.task:
            doc.timer = asyncio.get_running_loop().call_later(DEBOUNCE, self._start, doc)

    def changed(self, paths) -> None:
        if not self.documents or self.closed:
            return
        self.invalidate(affected_documents(paths, list(self.documents), self.owners))

    def invalidate(self, targets) -> None:
        if self.closed:
            return
        for name in targets:
            doc = self.documents[name]
            doc.revision += 1
            doc.stale = True
            doc.notify()
            self._schedule(doc)

    def settings_changed(self):
        for doc in self.documents.values():
            self._schedule(doc)

    def rebuild_if_watched(self, name: str):
        doc = self.documents.get(name)
        if doc and doc.listeners:
            doc.requested = True
            self._start(doc)

    @contextmanager
    def watch(self, name: str):
        doc = self._document(name)
        queue = asyncio.Queue(maxsize=1)
        doc.listeners.add(queue)
        if doc.stale and self.project.config.autocompile and not doc.task:
            self._start(doc)
        if queue.empty():
            queue.put_nowait(doc.status())
        try:
            yield queue
        finally:
            doc.listeners.discard(queue)
            if not doc.listeners and doc.timer:
                doc.timer.cancel()
                doc.timer = None

    def _start(self, doc: _Document) -> asyncio.Task:
        if doc.timer:
            doc.timer.cancel()
            doc.timer = None
        if not doc.task:
            doc.error = ""
            doc.task = asyncio.create_task(self._build(doc))
            doc.notify()
        return doc.task

    async def request(self, name: str) -> dict:
        doc = self._document(name)
        # A running conversion may have snapshotted an older editor buffer.
        # Project the newest shared text before joining that worker.
        self.flush()
        doc.requested = True
        try:
            await asyncio.shield(self._start(doc))
        except asyncio.CancelledError as exc:
            if self.closed:
                raise webbuild.BuildError(doc.error or "The project has closed.") from exc
            raise
        if doc.error:
            failure = webbuild.SourceChanged if doc.conflict else webbuild.BuildError
            raise failure(doc.error)
        if not doc.result:
            raise webbuild.BuildError("The HTML build did not finish.")
        return doc.result

    async def _build(self, doc: _Document) -> None:
        try:
            while not self.closed:
                error = ""
                conflict = False
                self.flush()
                revision = doc.revision
                try:
                    main = self.project.resolve(doc.name)
                    if not main.is_file():
                        raise webbuild.BuildError("This TeX document no longer exists.")
                    async with webbuild.slots:
                        build_id = await asyncio.to_thread(webbuild.build, self.project, main, self.stop)
                    result = self._result(build_id)
                except (webbuild.BuildError, OSError, ValueError) as exc:
                    error = str(exc)
                    conflict = isinstance(exc, webbuild.SourceChanged)
                if self.closed:
                    return
                if revision != doc.revision:
                    # A slow completion must never replace the last good page with an
                    # obsolete snapshot. Coalesce edits made in flight into one rerun.
                    if doc.requested or (doc.listeners and self.project.config.autocompile):
                        continue
                    return
                if error:
                    doc.error, doc.conflict, doc.stale = error, conflict, True
                else:
                    pointer = self._pointer(doc.name)
                    pointer.parent.mkdir(parents=True, exist_ok=True)
                    write_atomically(pointer, build_id)
                    doc.result, doc.error, doc.stale = result, "", False
                return
        except Exception as exc:
            log.exception("HTML preview failed for %s", doc.name)
            doc.error, doc.conflict, doc.stale = str(exc), False, True
        finally:
            doc.requested = False
            doc.task = None
            doc.notify()

    async def close(self) -> None:
        pending = []
        self.closed = True
        self.stop.set()
        for doc in self.documents.values():
            if doc.timer:
                doc.timer.cancel()
            if doc.task:
                doc.task.cancel()
                pending.append(doc.task)
            doc.stale = True
            doc.error = "The project has closed."
            doc.notify()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.to_thread(webbuild.close_project, self.project.id)
