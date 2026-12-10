"""The NextTex server.

A single uvicorn process serves the built frontend, the API and the event
stream. There is no nginx and no container: this runs on one person's
machine, for that person, and every extra moving part is one more thing
between someone cloning the repository and having an editor open.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import logging
import json
import os
import mimetypes
import secrets
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Optional
from urllib.parse import quote as url_quote, urlsplit

from starlette.background import BackgroundTask
from fastapi import (
    Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from nexttex import (
    arrive, attachments, auth, auxlabels, claude_auth, dictionaries, equation, gitrepo, headings,
    plots, rename, report, submission_text, submit, synctex, texpkg,
)
from nexttex.version import VERSION
from nexttex.pdf_memo import PdfMemo
from nexttex.pages import MAX_STATE_BYTES, Pages, policy as page_policy, stored as page_stored, themed
from server.collab import identity as collab_identity
from server.collab import transport as collab_transport
from server.collab import endpoint as collab_endpoint
from server.collab import host as collab_host
from server.collab import peers as collab_peers
from server.collab.peers import PeerNetwork, WELL_FORMED_SHARE_ID
from server.collab.store import CollabStore
from nexttex.history import REPLACE as history_replace
from nexttex import audit, changes, diag, sshpaths
from server import comeback
from server.transcript import TranscriptError
from nexttex.atomic import (
    SUFFIX as SCRATCH_SUFFIX, NotAFile, read_bytes, read_text, unique_name,
    write_atomically,
)
from nexttex.compile import ENGINES, CompileScheduler, ProjectPaths, engine_for
from nexttex.config import Settings, ensure_tex_on_path, missing_tools
from nexttex import references, wordcount
from nexttex.library import (
    MAX_PDFS as LIBRARY_MAX, Library, Scan, have_pdftotext,
    title_is_on_the_page, walk as library_walk,
)
from nexttex.providers import OPENAI_DEFAULT_MODEL, PROVIDERS
from nexttex.context import KINDS, MEMORY_MAX_CHARS
from nexttex.history import History, now_ms
from nexttex.paths import shares_home, state_home
from nexttex.trash import Trash
from nexttex.project import (
    Project, ProjectConfig, Registry, id_for, instance_name, is_control_path,
    ignored_directory, is_ours, kind_of_file, under_ignored_directory,
    PROJECT_STATES, clean_hidden_warnings, clean_limits, clean_not_shared,
)
from nexttex.symbols import walk_project
from nexttex import paperhtml, webbuild, webmap
from nexttex import bibcheck, bibfix, bundle, consistency, deps, figures, published, reply, export, lint_explain, prompts, search, texstyles, updates, usage, venues
from nexttex.install.ui import child_env
from server.session import CLOSED, DocumentState, ProjectSession, spawn
from server.ssh_projects import SSHProjects
from server.pdf_split_routes import routes as pdf_split_routes
from server.pdf_splits import stamp as file_stamp
from server.quick_input import router as quick_input_router
from server.acl import AccessLevel, evaluate_access, match_http_rule
from server.auth_pages import all_auth_pages_for_csp, lab_sign_in_page
from server.context import get_context
from server.routers.admin import build_admin_router
from server.routers.agent_api import build_agent_api_router
from server.routers.auth import build_auth_router
from server.routers.projects import build_projects_router
from server.routers.ssh import build_ssh_config_router
from server.routers.web_agent import build_web_agent_router
from texbang.web_agent_manager import WebAgentError
from server.deps import client_ip, current_principal
from texbang.models import Principal
from texbang.project_service import unique_managed_dir

log = logging.getLogger("nexttex.server")

SESSIONS: dict[str, ProjectSession] = {}

# What each minute's diagnostics sample says about the app; nexttex/diag.py.
diag.gauges.update({
    "sessions": lambda: len(SESSIONS),
    "event_streams": lambda: sum(s.events.watchers for s in SESSIONS.values()),
    "sync_sockets": lambda: sum(len(room) for s in SESSIONS.values()
                                for room in s.sync.rooms.values()),
    "agents_busy": lambda: sum(1 for s in SESSIONS.values() if s.agent.busy),
})
# One folder-read per project at a time.  A second would race the first
# over the same .bib file for no benefit -- the network is the bottleneck.
LIBRARY_JOBS: dict[str, Scan] = {}
# Stop events for the running file watch.  Setting one makes the watcher
# restart against the current set of open projects.
WATCH_RESTART: list[asyncio.Event] = []
#: Set by `_restart_watch` while the watcher is idle with nothing to watch,
#: so a project opened into an idle watcher is watched at once rather than
#: after the second the idle loop used to sleep.
WATCH_WAKE: asyncio.Event | None = None
SETTINGS = Settings.load()
REGISTRY = Registry()
SSH_PROJECTS = SSHProjects(lambda: REGISTRY, lambda project_id: SESSIONS.get(project_id))
references.set_contact(SETTINGS.contact_email)

# Where this install lives, which is the thing an update updates.  The
# override exists for the browser tests, which need a repository whose
# remote they control rather than the real one.
INSTALL_ROOT = Path(
    os.environ.get("NEXTTEX_INSTALL_ROOT") or Path(__file__).resolve().parent.parent
)
UPDATES = updates.Cache(INSTALL_ROOT)
# Regenerated every time the process starts.  A page waiting for a restart
# asks "is this a different process", not "is the code different": an update
# that pulls nothing still restarts, and the commit would not have moved.
BOOT = secrets.token_hex(8)


def _head_now() -> str:
    """The commit the working tree is on, right now."""
    try:
        return gitrepo._run(INSTALL_ROOT, "rev-parse", "--short", "HEAD").strip()
    except gitrepo.GitError:
        return ""


#: The commit this process loaded, read once, here, before anything can move
#: it. Reading it at request time reads the working tree, which is a
#: different fact and was being reported as this one: an install whose files
#: have moved forward without a restart answered with the new commit while
#: running the old code, and the update footer, comparing that same disk
#: commit against the remote, said it was up to date. A Windows laptop was
#: found serving day-old code and being told three times over that it was
#: current.
HEAD_AT_BOOT = _head_now()
# One update at a time, and the log is kept so a tab that arrives late -- or
# reloads mid-update -- can be shown what has happened so far.
UPDATE_JOB: dict[str, object] = {}

COOKIE = "nexttex_token"
FRONTEND = Path(__file__).resolve().parent.parent / "frontend" / "dist"


# ---------------------------------------------------------------------------
# Lifecycle


#: How many listeners are inside the lifespan. `server/run.py` serves one
#: app on loopback and on the tailnet address, as two uvicorn servers, and
#: each runs the app's lifespan; until 8 November 2026 everything below ran
#: once per listener, so an install with a tailnet address had two file
#: watchers reporting every outside edit twice, two reapers and two rejoins.
#: The first entry starts the work and the last exit stops it.
_LISTENERS = 0
_BACKGROUND: list[asyncio.Task] = []

#: Set by `server/run.py` when the server begins to stop. An event stream
#: never finishes by itself, and uvicorn waits for open responses before
#: it stops, so every open tab held a stop until systemd killed the
#: process 90 s later. The streams end at this instead.
class _Stopping:
    """`asyncio.Event`, without its tie to the first loop that waits on it:
    made at import, and the test suite runs the app on many loops."""

    def __init__(self) -> None:
        self._set = False
        self._waiters: set[asyncio.Future] = set()

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True
        for waiter in list(self._waiters):
            waiter.get_loop().call_soon_threadsafe(
                lambda w=waiter: w.done() or w.set_result(None))

    def clear(self) -> None:
        self._set = False

    async def wait(self) -> None:
        if self._set:
            return
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            await waiter
        finally:
            self._waiters.discard(waiter)


STOPPING = _Stopping()

#: What `_next_or_stop` returns when the server is stopping.
STOPPED = object()


async def _next_or_stop(queue: asyncio.Queue, timeout: float):
    """The queue's next item, `None` after `timeout` seconds with nothing,
    or `STOPPED` once the server is stopping."""
    if STOPPING.is_set():
        return STOPPED
    getting = asyncio.ensure_future(queue.get())
    stopping = asyncio.ensure_future(STOPPING.wait())
    try:
        await asyncio.wait({getting, stopping}, timeout=timeout,
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopping.cancel()
        if not getting.done():
            getting.cancel()
    # An item that arrived is never dropped, even in the instant the stop
    # began: the stop is noticed at the next call.
    if getting.done() and not getting.cancelled():
        return getting.result()
    return STOPPED if STOPPING.is_set() else None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _LISTENERS
    _LISTENERS += 1
    if _LISTENERS == 1:
        await _start_background()
    try:
        yield
    finally:
        _LISTENERS -= 1
        if _LISTENERS == 0:
            await _stop_background()


async def _start_background() -> None:
    tex = ensure_tex_on_path()
    print(f"  LaTeX      {tex or 'NOT FOUND, so compiling will fail'}")
    for item in missing_tools():
        print(f"  missing    {item}")
    _BACKGROUND.append(asyncio.create_task(_watch_projects()))
    _BACKGROUND.append(asyncio.create_task(_reap_idle()))
    SSH_PROJECTS.resume()
    if SETTINGS.host:
        await _serve_host(True)
    _BACKGROUND.append(asyncio.create_task(_rejoin_shared_projects()))
    _BACKGROUND.append(asyncio.create_task(_warm_the_agent()))
    _BACKGROUND.append(asyncio.create_task(_settle_an_update()))


async def _stop_background() -> None:
    while _BACKGROUND:
        _BACKGROUND.pop().cancel()
    for pending in list(PENDING_JOINS.values()):
        PENDING_JOINS.pop(pending.token, None)
        await pending.release(keep=False)
    for session in list(SESSIONS.values()):
        await session.close()
    await SSH_PROJECTS.close()


async def _settle_an_update() -> None:
    """After an update, a server that has answered for a while is the new
    version working: `server/comeback.py` stops counting its starts and
    forgets the interface it kept, and there is nothing to go back to."""
    await asyncio.sleep(comeback.HEALTHY_AFTER)
    await asyncio.to_thread(comeback.healthy, state_home())


async def _warm_the_agent() -> None:
    """Import the agent SDK now, while nobody is waiting for it.

    `providers.agent_for` imports it the first time a project is opened, and
    deliberately: an install that chose OpenAI, or no agent at all, should
    never load it. The cost of that is six hundred milliseconds -- the SDK
    pulls in `mcp`, which builds several hundred pydantic models -- and it
    was being paid by the first person to open a project after a restart,
    which is to say by every update.

    So it is done here instead, on a thread because it is a synchronous
    import that would otherwise stall the event loop, and only for an
    install actually configured for Claude. Nothing depends on it finishing:
    if it has not by the time a project opens, the import happens there as
    it always did, and if it fails the same failure is reported the same way.
    """
    if SETTINGS.provider not in ("claude", ""):
        return

    def load() -> None:
        try:
            import nexttex.agent  # noqa: F401
        except Exception:
            # An install without the SDK says so when somebody asks a
            # question. It is not something to report at startup.
            pass

    try:
        await asyncio.get_running_loop().run_in_executor(None, load)
    except Exception:
        pass


async def _rejoin_shared_projects() -> None:
    """Open every shared project, so its peers can reach it again.

    A project is otherwise opened on demand, by somebody looking at it -- and
    that is right for a project nobody else has. It is wrong for a shared
    one: the peer is this server rather than the browser, which is what lets
    a collaborator's work arrive while the tab is shut, and after a restart
    there was no session to arrive at until somebody clicked the project.
    So the promise held all day and quietly stopped holding across a restart,
    which is exactly when nobody is watching.

    Only projects that have been shared, and only their peer network -- a
    private project still costs nothing and contacts nothing.
    """
    await asyncio.sleep(0.5)          # let the sockets bind first
    for entry in REGISTRY.list():
        if entry.get("missing"):
            continue
        root = Path(entry["path"])
        if not (root / ".nexttex" / "collab" / "share.json").is_file():
            continue
        try:
            session_for(Project.open(root).id, quiet=_is_kept(root))
        except Exception:
            # A project that has been moved or deleted since. The projects
            # screen already says so; this is not the place to complain.
            continue


#: How long a file read empty over a document that is not waits before it
#: is read again: longer than an editor takes between truncating and writing.
BLANK_SETTLE = 0.3


def _read_empty_over_text(session: ProjectSession, paths: set[str]) -> bool:
    """Whether any of the tick's files is empty on disk while its document,
    as last written, is not."""
    collab = session.collab
    for relative in paths:
        file_id = collab.file_id_for(relative)
        if file_id is None or not collab.last_projected.get(file_id):
            continue
        try:
            path = session.project.resolve(relative)
            if path.is_file() and path.stat().st_size == 0:
                return True
        except (OSError, ValueError, PermissionError):
            continue
    return False


def _folders_in_tick(session: ProjectSession, paths: set[str]) -> set[str]:
    """The files a tick's folders stand for.

    A folder renamed or removed whole is reported as the folder alone,
    with no word about the files inside it, and `ingest` knows files. So
    a `git mv` of a chapter left every record inside it naming a path
    that was gone, and on a shared project the other machine was asked
    for those files on every reconnect and they were written back (the
    thesis, 13 November 2026). A folder that went and one that came
    holding every file it held are a rename, kept as one so each file
    keeps its id and its past and the others move theirs; that takes
    exactly one candidate the manifest knows nothing under, or it is
    not guessed. A folder that only went is its files going, and one
    that only came is its files the manifest has not heard of arriving.
    """
    collab = session.collab
    went: list[tuple[str, dict[str, str]]] = []
    came: list[str] = []
    for relative in paths:
        try:
            target = session.project.resolve(relative)
        except (PermissionError, OSError, ValueError):
            continue
        if target.is_dir():
            came.append(relative)
        elif not target.exists():
            inside = collab.live_under(relative)
            if inside:
                went.append((relative, inside))
    if not went and not came:
        return paths
    out = set(paths)
    on_disk = {new: collab.files_under(new) for new in came}
    claimed: set[str] = set()
    for old, inside in went:
        out.discard(old)
        matches = [
            new for new in came
            if new not in claimed and on_disk[new]
            and set(inside) <= on_disk[new] and not collab.live_under(new)
        ]
        if len(matches) != 1:
            out |= {f"{old}/{rest}" for rest in inside}
            continue
        new = matches[0]
        claimed.add(new)
        collab.rename(old, new)
        session.history.note_move(old, new)
        session.note_moved(old, new)
    for new in came:
        out.discard(new)
        known = collab.live_under(new)
        out |= {f"{new}/{rest}" for rest in on_disk[new] if rest not in known}
    return out


async def _fold_tick(session: ProjectSession, paths: set[str]) -> None:
    """One watcher tick's changes, into the documents and the history.

    Into the shared document first.  This is the only way an outside
    write, a git pull, vim in another terminal, reaches the people editing
    the file, and `ingest` diffs, so handing it text the document already
    holds costs nothing and changes nothing.

    And then into the history, which nothing did before: the projection's
    own writes were versions, an edit made while the server was stopped
    was one since the projection record, and an edit the watcher saw was
    not.  Every file this tick touched is recorded under one stamp,
    `outside:<ms>`, as its `source`, so the forty versions a pull writes
    fold into one row of the timeline and none of them coalesces with a
    typed save.  The document's text before the fold is `previous`, which
    seeds the file's history the first time it is seen; `body()` is asked
    for it before `ingest`, because a document not yet open is opened
    there and its own fold, for a file that changed while nothing was
    watching, records inside the same stamp and leaves `ingest` nothing
    to change.  A file that `ingest` left alone is still recorded when it
    has no history yet, because a document opened between the write and
    the tick was seeded from the new text and has nothing to fold; one
    with a history and nothing to fold was rewritten to what it already
    said, and is left alone.  The versions are recorded off the loop, a
    sha256 and a zlib pass per file.

    And then to the compiler, which nothing did before either.  A typed
    edit reaches the preview because the store's projection writes the
    file and tells the session, but a change that came from disk is
    projected nowhere, so a pull, another editor's save or a figure a
    script outside NextTex regenerated reached the editor and the page
    stayed as it was until the writer typed.  Every file the tick saw
    that is still there is noted with `note_edit`, the same call the
    projection makes, so an outside write to a `.bib` counts as the
    citation change it is and a rewritten figure takes the full pass, and
    the build is scheduled once for the tick, after the loop, so a pull
    of forty files is one build per document and not forty.  Two things
    are skipped: a text file whose document was already open and which
    `ingest` left alone, since that is a rewrite to what the document
    already said, or the projection's own write coming back, and the page
    already shows it; and a file the tick saw go, whose deletion is not
    yet known to be one, see `ingest`; `_settle_gone` schedules the build
    for that at the flush that calls it a deletion.  A document opened inside the tick
    has nothing for `ingest` to fold and its earlier text is not known,
    so the compiler is told nothing about what changed and takes the full
    pass, which is the honest answer once.
    """
    stamp = f"outside:{now_ms()}"
    collab = session.collab
    paths = _folders_in_tick(session, paths)
    # An editor that truncates a file and then writes it can be read in
    # between, and folding that empty read would blank the document for
    # everybody. So a file read empty over a document that is not is read
    # again after a moment; empty then, it was emptied.
    # On the loop: the manifest is a pycrdt object and belongs to it, and
    # the check is one stat per file.
    if _read_empty_over_text(session, paths):
        await asyncio.sleep(BLANK_SETTLE)
    changed: list[tuple[Path, str, str | None, bool]] = []
    edited: list[tuple[Path, str | None, str | None]] = []
    with collab.live_outside_edits(stamp):
        for relative in paths:
            try:
                path = session.project.resolve(relative)
                here = path.exists()
                # `gone` and "could not read it" are different things, and
                # `read_text` returns None for both.  Conflating them marked
                # every figure in the project as deleted the moment it was
                # rewritten.
                text = read_text(path) if here else None
                before = None
                was_open = False
                if text is not None:
                    file_id = collab.file_id_for(relative)
                    if file_id is not None:
                        was_open = file_id in collab.texts
                        body = collab.body(file_id)
                        before = str(body) if body is not None else None
                folded = collab.ingest(relative, text, gone=not here)
                if text is not None:
                    changed.append((path, text, before if folded else None, folded))
                if here and (folded or not was_open or text is None):
                    edited.append((path, text, before if folded else None))
            except (OSError, ValueError):
                continue
    if edited:
        for path, text, before in edited:
            # By the file's clock: the build the agent started right after
            # writing it has already read it.  See `_wait_then_build`.
            try:
                written_at = path.stat().st_mtime
            except OSError:
                written_at = None
            session.note_edit(path, text, before, written_at)
        session.schedule_compile()
    if not changed:
        return

    def record() -> None:
        for path, text, before, folded in changed:
            relative = session.project.relative(path)
            known = bool(session.history.versions(relative))
            if not folded and known:
                # Nothing moved and the file has a past: a tool rewrote it
                # to what it already said, or the projection's own write
                # came back around.  Nothing to record.
                continue
            # Not folded and no past: the document was seeded from the file
            # as it now is, either because it was opened for the first
            # time inside this tick, or because it was opened in the gap
            # between the write and the tick.  Either way the earlier state
            # was never anywhere NextTex could see, and the new state is
            # still a change the watcher saw: its history begins here.
            # The disk's, not the writer's: nobody typed it here. History
            # draws it as "On disk", or as a collaborator's disk.
            session.record_version(
                path, text, by="outside",
                op="edit" if (before is not None or known) else "create",
                previous=before, why="changed outside NextTex", source=stamp,
            )

    await asyncio.to_thread(record)


async def _watch_projects() -> None:
    """Tell the browser when files change underneath it.

    An external edit -- a git pull, a checkout, the user's own editor -- has
    to reach the open tab, or it will save over changes it never saw.  Our
    *own* writes must not: the browser would then be told to reload the
    buffer it just sent us, discarding whatever was typed in the meantime.
    """
    from watchfiles import awatch

    global WATCH_WAKE
    WATCH_WAKE = asyncio.Event()
    while True:
        roots = []
        watched = []
        for session in list(SESSIONS.values()):
            root = Path(session.project.root)
            if root.is_dir():
                roots.append(root)
                watched.append(session)
            else:
                # A folder that went while nothing was watching it. Never
                # handed to the watcher: `awatch` refuses to start on a
                # path that is not there, and the retry below then failed
                # once a second for every other project as well.
                session.note_root_lost()
        if not roots:
            # Woken by `_restart_watch` rather than by a timer: a project
            # opened into an idle watcher used to go unwatched for up to a
            # second, and a file written in that second was never adopted.
            WATCH_WAKE.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(WATCH_WAKE.wait(), 1.0)
            continue
        stop = asyncio.Event()
        WATCH_RESTART.append(stop)
        # What appeared between a session opening and this watch starting.
        # `adopt()` at the session's opening is before the gap, and the
        # watcher reports only what happens after it.
        await _adopt_what_appeared(watched)
        try:
            # `step` is the poll interval; `debounce` is the window over which
            # changes are coalesced, and its default of 1600 ms would make an
            # external edit take nearly two seconds to appear.
            async for changes in awatch(
                *roots, step=120, debounce=300, recursive=True, stop_event=stop
            ):
                touched: dict[str, set[str]] = {}
                for _change, raw in changes:
                    path = Path(raw)
                    for session in SESSIONS.values():
                        root = session.project.root
                        if path == root:
                            # The folder itself. A move reports only this,
                            # with no word about the files inside it, and
                            # a removal reports it beside them.
                            if not root.is_dir():
                                session.note_root_lost()
                            continue
                        if root not in path.parents:
                            continue
                        # Build output and our own state churn constantly and
                        # are not the user's files.
                        rel = path.relative_to(root)
                        if rel.parts and rel.parts[0] in {
                            session.project.config.build_dir, ".nexttex", ".git"
                        }:
                            continue
                        # And whatever the tree would not show: a virtual
                        # environment inside the project churns thousands
                        # of files that are nobody's writing.
                        if under_ignored_directory(root, rel):
                            continue
                        if is_ours(path.name) or path.suffix in {
                            ".nexttex-tmp", ".part", ".swp"
                        }:
                            continue
                        # The agent SDK writes through its own temp files,
                        # named like main.tex.tmp.31337.abcdef.  Announcing
                        # those as changes tells the browser to reload a
                        # file that has never existed.
                        if ".tmp." in path.name or path.name.endswith("~"):
                            continue
                        if session.is_own_write(path):
                            continue
                        touched.setdefault(session.project.id, set()).add(rel.as_posix())
                for project_id, paths in touched.items():
                    session = SESSIONS.get(project_id)
                    if not session:
                        continue
                    await _fold_tick(session, paths)
                    await session.events.publish(
                        {"type": "files_changed", "paths": sorted(paths)}
                    )
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except Exception:
            # Said once, not once a second. The watcher is what makes a
            # `git pull`, an agent's write and an editor in another
            # terminal appear in the tree, and it retried in complete
            # silence: a project whose watch could not start looked like a
            # project where nothing outside the app ever changes, and
            # nothing anywhere said otherwise.
            global _WATCHER_COMPLAINED
            if not _WATCHER_COMPLAINED:
                _WATCHER_COMPLAINED = True
                log.warning(
                    "the file watcher stopped and is retrying every second; "
                    "changes made outside NextTex may not appear",
                    exc_info=True,
                )
            await asyncio.sleep(1.0)
        finally:
            if stop in WATCH_RESTART:
                WATCH_RESTART.remove(stop)


def _restart_watch() -> None:
    """Wake the file watcher so it picks up a newly opened or closed project."""
    while WATCH_RESTART:
        WATCH_RESTART.pop().set()
    if WATCH_WAKE is not None:
        WATCH_WAKE.set()


async def _adopt_what_appeared(sessions) -> None:
    """Fold in what changed while nothing was watching.

    Once per watch start, for each open project.  A file the manifest has
    not heard of becomes a record through `adopt()`, and used to be the
    whole of it: a file it knew was left alone, its contents being the
    document's business when the document was next opened.  For a
    document that was already open that was wrong.  An edit saved from
    another editor in the second between a project opening and its watch
    starting reached neither the document nor the history, and the next
    keystroke in the browser wrote the document over it.  So what appeared
    and what changed under an open document are handed to `_fold_tick`
    together, as the tick the watcher would have reported had it been
    watching, and the browsers are told the same way.
    """
    for session in sessions:
        try:
            collab = session.collab
            known = set(collab.files)
            collab.adopt()
            paths: set[str] = set()
            for file_id in set(collab.files) - known:
                record = collab.files.get(file_id)
                if record is not None and not record.get("trashed"):
                    paths.add(str(record.get("path") or ""))
            # An open document whose file is no longer what NextTex last
            # projected to it.  Not "differs from the document": the
            # document is ahead of the disk by the debounce whenever
            # somebody is typing, and the disk then holds NextTex's own
            # last write, which is nothing to fold and, for a file with no
            # history yet, would have been recorded as a change made
            # outside under that label.  `last_projected` is what the
            # store wrote or seeded, so a file that still matches it was
            # left alone by everybody else.
            for relative in collab.open_texts():
                file_id = collab.file_id_for(relative)
                if file_id is None:
                    continue
                try:
                    on_disk = read_text(session.project.resolve(relative))
                except (OSError, ValueError):
                    continue
                if on_disk is not None and on_disk != collab.last_projected.get(file_id):
                    paths.add(relative)
            paths.discard("")
            if not paths:
                continue
            await _fold_tick(session, paths)
            await session.events.publish(
                {"type": "files_changed", "paths": sorted(paths)}
            )
        except Exception:
            log.warning("could not fold what appeared in %s", session.project.root,
                        exc_info=True)


# How long a project stays open after the last request that wanted it.
#
# Nothing evicted a session at all: the reaper disconnected the idle agent
# and left everything else resident, so opening a project was a one way
# door.  Fifty projects touched over a week is fifty CRDT stores, symbol
# caches, dependency graphs and libraries held until the server restarts,
# on a machine somebody is also trying to write on.  The same half hour the
# agent gets, because the two are the same judgement: a person who has not
# touched this project in half an hour has moved on.
SESSION_IDLE_TIMEOUT = 30 * 60

# How often an *open* project has the contents nothing refers to swept out
# of its history.  Collection used to happen only when a session was
# evicted, and a shared project is deliberately never evicted -- somebody
# may be typing into it from another machine this second -- so unless the
# writer emptied the trash or cleared a file by hand, a shared project kept
# every thinned version's contents for ever.  That is the exact failure
# eviction-time collection was added to fix, reintroduced by the rule that
# keeps shared projects alive.
COLLECT_EVERY = 60 * 60


async def _reap_once() -> None:
    """One pass of the reaper.

    Separated from the loop so a test can run it without waiting a minute
    for the sleep or half an hour for the timeout.
    """
    # A join nobody answered holds a peer connection and a set of documents
    # open, so it is bounded here like everything else in this file.
    for token, pending in list(PENDING_JOINS.items()):
        if time.monotonic() - pending.at <= JOIN_DECISION_TIMEOUT:
            continue
        if PENDING_JOINS.pop(token, None) is not None:
            log.info("a join of %s was never answered, and was discarded",
                     pending.target)
            await pending.release(keep=False)

    for project_id, session in list(SESSIONS.items()):
        try:
            # The folder may have gone without the watcher saying so: on
            # Windows a deleted watch root produced no event at all, and
            # the session sat open on it until a peer's update happened to
            # touch the disk. A look once a minute is the backstop.
            if not Path(session.project.root).is_dir():
                session.note_root_lost()
                continue
            if (
                not session.in_use()
                and time.monotonic() - session.touched > SESSION_IDLE_TIMEOUT
            ):
                # `session_for` builds it again on the next request that asks,
                # so this is giving memory back rather than closing anything
                # the writer would notice.
                if SESSIONS.get(project_id) is session:
                    # Closed *before* collecting.  Closing flushes whatever
                    # documents are still pending out to disk, and each of
                    # those writes a version; collecting first took its
                    # picture of what is referenced before those lines
                    # existed.  In a thread because the walk is unbounded
                    # and this is still the event loop.
                    await _close_session(project_id, session)
                    await asyncio.to_thread(session.history.collect)
                    _restart_watch()
                continue
            await session.reap_idle_agent()
            if time.monotonic() - session.collected_at > COLLECT_EVERY:
                # Open, and swept anyway. See COLLECT_EVERY.
                session.collected_at = time.monotonic()
                await asyncio.to_thread(session.history.collect)
        except Exception:
            # One session's reaping must not stop the others being reaped, so
            # this is caught per session rather than around the loop.  But a
            # reaper that has silently stopped reaping leaves an agent
            # subprocess per project alive for as long as the server runs, and
            # nothing anywhere would say so.
            log.warning("could not reap the idle session for %s",
                        session.project.id, exc_info=True)


async def _reap_idle() -> None:
    while True:
        await asyncio.sleep(60)
        await _reap_once()


app = FastAPI(title="NextTex", lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(SSH_PROJECTS.routes())
app.include_router(quick_input_router)


# ---------------------------------------------------------------------------
# Authentication.
#
# Two credentials, doing two jobs.  The instance token is what the installer
# prints: it is the recovery path, and it is how a script gets in.  A session
# is what a browser holds, minted when it proves it knows the password or
# arrives carrying the token.  nexttex/auth.py explains why they are separate;
# the short version is that the cookie used to *be* the token, so every
# browser held the master credential and none of them could be signed out.
#
# EventSource cannot send an Authorization header, so the session has to live
# in a cookie for the event stream to be authenticated at all.
#
# Nothing here runs for WebSockets: Starlette's HTTP middleware is not called
# for the websocket scope.  `authorise_socket` below is what the sync route
# must use, and forgetting it would publish every document to anyone who can
# reach the port.

# Reachable without credentials, because they are how you get credentials, or
# because they are needed to draw the page that asks for them.
OPEN_PATHS = ("/assets/", "/favicon", "/api/login", "/register", "/api/register", "/api/bootstrap/")
#: KaTeX for published pages; readable from any origin, see `authenticate`.
KATEX_PATH = "/assets/katex/"
#: Where a published page posts its storage, from the sandbox that makes
#: its every request cross-site and cookieless; the route checks the
#: page's own key instead, see `authenticate` and `save_page_state`.
PAGE_STATE_PATH = re.compile(r"^/api/projects/[A-Za-z0-9_-]+/pages/[a-z0-9-]+/state$")


def _client_address(request: Request) -> str:
    return client_ip(request)


def _supplied_token(request: Request) -> str:
    """Whatever this request offers as a credential, in preference order."""
    header = request.headers.get("authorization", "")
    return (
        request.query_params.get("token")
        or request.cookies.get(COOKIE)
        or request.headers.get("x-nexttex-token")
        or (header[7:] if header.lower().startswith("bearer ") else "")
    )


def _resolve_principal(supplied: str) -> tuple[str, Principal | None]:
    """Resolve a bearer/cookie token into `(kind, Principal)`."""
    if not supplied:
        return "", None
    if auth.same_secret(supplied, SETTINGS.token):
        return "instance", Principal(
            kind="instance",
            id="instance",
            email="",
            display_name=SETTINGS.display_name or "Admin",
            role="admin",
        )
    ctx = get_context()
    user_principal = ctx.auth.principal_from_session(supplied)
    if user_principal is not None:
        return "user_session", user_principal
    if ctx.agent_gw is not None:
        agent_principal = ctx.agent_gw.resolve_token(supplied)
        if agent_principal is not None:
            return "agent", agent_principal
    record = auth.find_session(SETTINGS.sessions, supplied)
    if record is None:
        return "", None
    if auth.touch(record):
        _save_settings()
    return "session", Principal(
        kind="instance",
        id="instance",
        email="",
        display_name=SETTINGS.display_name or "Admin",
        role="admin",
    )


def _authorise(supplied: str) -> str:
    """"instance", "session", "user_session", "agent" or ""."""
    kind, _ = _resolve_principal(supplied)
    return kind


def _has_live_session(request: Request) -> bool:
    """Whether this browser is already carrying a session of its own.

    Asked before minting one.  A bookmarked `?token=` link is loaded again
    and again -- it is the URL the installer printed, so it is the one people
    keep -- and without this check every one of those loads filed another row
    in the settings card for the same browser.
    """
    cookie = request.cookies.get(COOKIE, "")
    if not cookie or auth.same_secret(cookie, SETTINGS.token):
        return False
    if get_context().auth.principal_from_session(cookie) is not None:
        return True
    return auth.find_session(SETTINGS.sessions, cookie) is not None


def _save_settings() -> None:
    """Persist settings, ignoring an unwritable state directory.

    Settings.load() already runs in memory when the directory cannot be
    written, and a session that survives only until restart is much better
    than a 500 on sign-in.
    """
    try:
        SETTINGS.save()
    except OSError:
        pass


def _issue_session(response, request: Request) -> None:
    """Mint a session for this browser and put it in the cookie."""
    token, record = auth.new_session(auth.label_for(request.headers.get("user-agent", "")))
    SETTINGS.sessions = auth.prune([*SETTINGS.sessions, record])
    _save_settings()
    response.set_cookie(
        COOKIE, token,
        httponly=True, samesite="lax",
        secure=request.url.scheme == "https",
        max_age=auth.SESSION_TTL_SECONDS,
    )


def authorise_socket_principal(websocket) -> Principal | None:
    """Authenticate a WebSocket handshake and return its resolved Principal, or None."""
    origin = websocket.headers.get("origin")
    if origin:
        host = websocket.headers.get("host", "")
        try:
            if urlsplit(origin).netloc != host:
                return None
        except ValueError:
            return None

    supplied = (
        websocket.cookies.get(COOKIE)
        or websocket.query_params.get("token")
        or ""
    )
    _, principal = _resolve_principal(supplied)
    return principal


def authorise_socket(websocket) -> bool:
    """Whether a WebSocket may proceed."""
    return authorise_socket_principal(websocket) is not None


# Requests that change something and were made by a page rather than by a
# person or a script.  `SameSite=lax` is the cookie's own defence and it is
# not enough here, because "site" is scheme and host and *not port*: a page
# on http://127.0.0.1:5173 -- a Vite dev server, a notebook, whatever a
# `npm start` in another project put there -- is same-site with NextTex on
# 127.0.0.1:8450, and its cookies ride along.
#
# What that reached was not theoretical.  `POST /api/projects/{id}/upload`
# takes a multipart body, so it needs no preflight, and it writes a named
# file into the project: `latexmkrc` is arbitrary Perl at the next full
# build.  `POST /api/update` runs the update script.  Neither takes a JSON
# body, which is what had been quietly doing the work of a CSRF defence for
# every other route.
#
# The rule is the one `authorise_socket` already argues for, applied to the
# other half of the app: same-origin, or no origin at all.  A browser always
# sends `Origin` on a request that changes something and `Sec-Fetch-Site` on
# everything; curl, the installer and the test client send neither, and a
# page cannot forge their absence.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _same_origin_request(request: Request) -> bool:
    # Asked of every method, before the safe-method exemption. A GET is
    # supposed to be safe, and a page on `http://127.0.0.1:5173` is
    # same-site with this one, so `SameSite=Lax` lets its cookie travel:
    # that page could read a project's file list, its transcript, its
    # papers and its settings, one GET at a time, and the exemption said
    # yes before anything looked. A browser sends this header on every
    # request; curl, the installer and the printed link send none, and a
    # page cannot forge an absence.
    fetch_site = request.headers.get("sec-fetch-site", "")
    if fetch_site:
        # "none" is the address bar or a bookmark, which is a person.
        # "same-site" is the different-port case above, and is refused.
        return fetch_site in ("same-origin", "none")

    if request.method in SAFE_METHODS:
        return True

    origin = request.headers.get("origin", "")
    if not origin:
        return True
    try:
        return urlsplit(origin).netloc == request.headers.get("host", "")
    except ValueError:
        return False


# Headers this app had none of.  Each one is here for something specific
# that was found rather than for a checklist.
#
# `X-Content-Type-Options: nosniff` and `frame-ancestors 'none'` are the
# cheap ones: nothing here should ever be re-typed by a browser's guess, and
# nothing here should ever be in somebody else's frame.
#
# The content policy is the interesting one, and it is built from hashes
# rather than from `'unsafe-inline'` because this app really does serve two
# inline scripts: the theme stamp in `index.html`, which has to be blocking
# and classic so the first frame is already the right colour, and the small
# script on the sign-in page.  Hashing them keeps `script-src` strict, which
# is the half of a policy actually worth having.  Styles are not hashed:
# React writes `style` attributes all over this interface, and no policy that
# forbids those survives contact with the code.
#
# `blob:` is here for pdf.js, which runs its renderer in a worker built
# from a blob.  It was also in `img-src`, on the grounds that the history
# panel made an object URL for every figure thumbnail.  It does not and
# never did: `blobUrl(sha)` in that panel returns this app's own history
# route, an ordinary URL that happens to be named after what it fetches,
# and it goes straight into an `img` src.  There is no `createObjectURL`
# anywhere in this interface except the one in `saveBlob`, which hands a
# download to an anchor and is not an image at all.  So `img-src` no longer
# says `blob:`, because a policy is only worth having as tight as it can
# actually be.  That claim missed one: the agent composer drew a pasted
# picture's chip thumbnail from an object URL, and it showed as a broken
# image from then on.  It now makes a small data URL instead.
SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
}


def _inline_hashes() -> str:
    """`'sha256-...'` for every inline script this app serves.

    Computed once, from the files themselves, so a rebuild that changes the
    theme stamp cannot leave a policy behind that blocks it.  A missing
    `dist/` is not an error: the dev server serves the unbuilt page and this
    process is then only serving the API.
    """
    import base64
    import re as _re

    sources: list[str] = [_legacy_sign_in_page(), *all_auth_pages_for_csp()]
    index = FRONTEND / "index.html"
    if index.is_file():
        try:
            sources.append(index.read_text(encoding="utf-8"))
        except OSError:
            pass

    hashes: list[str] = []
    for text in sources:
        for body in _re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",
                                text, _re.S):
            digest = hashlib.sha256(body.encode("utf-8")).digest()
            hashes.append(f"'sha256-{base64.b64encode(digest).decode()}'")
    return " ".join(dict.fromkeys(hashes))


def _content_policy() -> str:
    return "; ".join([
        "default-src 'self'",
        # 'wasm-unsafe-eval' lets WebAssembly compile and nothing else: no
        # string of JavaScript is ever evaluated. Hunspell, which checks
        # spelling in German, French, Spanish and Portuguese, is
        # WebAssembly, and without it the browser refuses to start it.
        f"script-src 'self' 'wasm-unsafe-eval' {_inline_hashes()}".strip(),
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self' data:",
        # The event stream and the collaboration sockets are same-origin, but
        # a websocket scheme is not covered by `'self'` in every browser.
        "connect-src 'self' ws: wss:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


CONTENT_POLICY = ""


def _secure(response: Response) -> Response:
    """Stamp the security headers onto one response.

    A function and not only a middleware, because two kinds of response never
    reach that middleware.  `authenticate` refuses some requests before it,
    and an unhandled exception becomes a response above it, in Starlette's own
    error middleware.  The sign-in page was one of those: the one page an
    unauthenticated visitor actually sees, and the one most worth framing,
    came back with no content policy, no nosniff and no framing rule at all.
    """
    global CONTENT_POLICY
    if not CONTENT_POLICY:
        # Built on the first response rather than at import, because the
        # sign-in page and the built index are both read from disk and this
        # module is imported by tests that redirect the state directory.
        CONTENT_POLICY = _content_policy()
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    response.headers.setdefault("content-security-policy", CONTENT_POLICY)
    return response


# The most this install will take in one request.  Starlette spools a
# multipart body to a temporary file before any route sees it, so without a
# gate here the per-file limits below bound what lands in the project and
# nothing bounds what the machine absorbs on the way.  A chunked request
# sends no `Content-Length` and slips past this, which is why the per-file
# limits exist as well rather than instead.
MAX_BODY_BYTES = 512 * 1024 * 1024


#: The project id in a route's path, for the wait below.
PROJECT_PATH = re.compile(r"^/api/projects/([^/]+)/")


@app.middleware("http")
async def wait_for_closing(request: Request, call_next):
    """Hold a request to a project whose session is closing until it has.

    Declared before `authenticate` in this file, which makes it the inner
    of the two: Starlette wraps the last middleware declared outermost, and
    a request that has not been authorised must not be able to wait on
    anything. `session_for` still answers 503 if the close outlasts the
    ceiling, so what this changes is only that a moment's close is waited
    out rather than reported.
    """
    found = PROJECT_PATH.match(request.url.path)
    if found and found.group(1) in CLOSING:
        await _wait_for_close(found.group(1))
    return await call_next(request)


@app.middleware("http")
async def authenticate(request: Request, call_next):
    # KaTeX is loaded by the agent's published pages, whose sandbox makes
    # every load cross-site, and the check below refused them all, a 403
    # the browser then blocked as an opaque response: the maths stayed
    # source. It is the bundle's own static copy, served to anyone signed
    # in or not, so reading it from elsewhere gives nothing away.
    if request.method in SAFE_METHODS and request.url.path.startswith(KATEX_PATH):
        return await call_next(request)
    # A page's storage comes back the same way, a POST from an origin of
    # `null` with no cookie, and the route takes the page's own key in
    # the cookie's place; nothing else of this server is open to it.
    if request.method == "POST" and PAGE_STATE_PATH.match(request.url.path):
        return await call_next(request)
    if not _same_origin_request(request):
        return JSONResponse(
            {"error": "This request came from another page, so it was refused."},
            status_code=403,
        )

    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(
            {"error": "That request is larger than this install accepts at once."},
            status_code=413,
        )

    if request.url.path.startswith(OPEN_PATHS):
        return await call_next(request)

    supplied = _supplied_token(request)
    kind, principal = _resolve_principal(supplied)
    if not kind or principal is None:
        # The same limiter the password route has. A token is 32 bytes of
        # `secrets` and is not guessable in any useful sense, so this is
        # not the wall that stops an attack; it is what stops the port
        # being a free unlimited oracle, and it costs a legitimate writer
        # nothing, because a cookie that has gone stale is not counted.
        #
        # Only a *supplied* credential that matched nothing. An ordinary
        # first visit sends none, and every password set clears the session
        # list, so counting a stale cookie would lock out the writer who
        # had just changed their own password.
        if supplied and not request.cookies.get(COOKIE):
            address = _client_address(request)
            auth.note_failure(address)
            delay = auth.failure_delay(address)
            if delay:
                await asyncio.sleep(delay)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return HTMLResponse(_sign_in_page(), status_code=401)

    request.state.principal = principal

    # Centralized default-deny ACL check for every `/api/*` request.
    if request.url.path.startswith("/api/"):
        rule, params = match_http_rule(request.method, request.url.path)
        if rule is None:
            from starlette.routing import Match
            best_match = Match.NONE
            for route in app.routes:
                if not hasattr(route, "original_router"):
                    route_path = getattr(route, "path", "") or ""
                    if not route_path.startswith("/api/"):
                        continue
                matched, _ = route.matches(request.scope)
                if matched == Match.FULL:
                    best_match = Match.FULL
                    break
                if matched == Match.PARTIAL:
                    best_match = Match.PARTIAL
            if best_match == Match.NONE:
                return JSONResponse({"error": "Not found."}, status_code=404)
            if best_match == Match.PARTIAL:
                return JSONResponse({"error": "Method not allowed."}, status_code=405)
        project_id = params.get("project_id")
        ctx = get_context()
        project_role = None
        if (
            project_id
            and rule is not None
            and rule.level in (AccessLevel.PROJECT_READ, AccessLevel.PROJECT_WRITE, AccessLevel.PROJECT_ADMIN, AccessLevel.AGENT_PROTOCOL)
            and principal.is_user
        ):
            project_role = ctx.projects.role_for(project_id, principal.id)
        allowed, status_code, message = evaluate_access(
            principal, rule, project_id=project_id, project_role=project_role,
        )
        if not allowed:
            return JSONResponse({"error": message}, status_code=status_code)

    response = await call_next(request)

    # A browser arriving with the instance token -- from the printed URL, or
    # holding the pre-session cookie an older install gave it -- is upgraded
    # to a session in place, so it never has to be told to sign in again.
    # Only once: a browser that already has a session keeps it.
    if kind == "instance" and not _has_live_session(request):
        wants_page = "text/html" in request.headers.get("accept", "")
        if wants_page or request.query_params.get("token"):
            _issue_session(response, request)
    return response


# Declared after `authenticate`, which is what puts it outside it: Starlette
# builds the stack with the last middleware added on the outside.  So this now
# sees the refusals `authenticate` returns without ever calling a route.
@app.middleware("http")
async def security_headers(request: Request, call_next):
    return _secure(await call_next(request))


# Declared last, so outermost: it times everything, refusals included, and
# counts each request against its route's template in nexttex/diag.py. A
# streamed response is timed to its first byte, which is what a writer
# waits on; an event stream would otherwise read as one very slow request.
@app.middleware("http")
async def timed(request: Request, call_next):
    if not diag.active():
        return await call_next(request)
    started = time.monotonic()
    key = id(request.scope)
    diag.inflight[key] = (request.scope, started)
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        diag.inflight.pop(key, None)
        diag.request_done(request.method, diag.route_of(request.scope), status,
                          time.monotonic() - started)


@app.exception_handler(RequestValidationError)
async def malformed(request: Request, exc: RequestValidationError) -> Response:
    """A body FastAPI would not accept, in the shape the browser reads.

    The default answer is a list of objects under `detail`, each with a
    `loc`, a `msg` and a `type`. `api.ts` has one error path and it reads
    `error`, so what reached the writer was the string "[object Object]"
    or the bare status line, for what is nearly always a missing field.

    The first error is the useful one, said as a sentence.
    """
    first = (exc.errors() or [{}])[0]
    where = [part for part in (first.get("loc") or []) if isinstance(part, str)]
    field = where[-1] if where else "the request"
    said = first.get("msg") or "is not acceptable"
    return _secure(JSONResponse({"error": f"{field}: {said}"}, status_code=422))


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception) -> Response:
    """What the writer is told when something breaks that nothing anticipated.

    Starlette answers an unhandled exception with the plain text "Internal
    Server Error", which is not JSON, so the browser's single error path could
    not read it and fell back to the status line.  The writer was told
    "Internal Server Error" and given no way to connect that to anything.
    This answers in the shape `api.ts` already reads, and puts a short
    reference in both halves so the message on screen and the line in the
    terminal name each other.

    The traceback is deliberately not repeated here.  Starlette re-raises once
    this returns and uvicorn logs the stack immediately after this line, so
    logging it again would put two copies of it in front of somebody trying to
    read one.
    """
    reference = secrets.token_hex(4)
    log.error("unhandled %s during %s %s [%s]", type(exc).__name__,
              request.method, request.url.path, reference)
    return _secure(JSONResponse(
        {"error": "Something went wrong inside NextTex. The server's log has "
                  f"the details, under {reference}."},
        status_code=500,
    ))


def _sign_in_page() -> str:
    """Return the lab email sign-in page once users exist, or the legacy single-user page."""
    if get_context().auth.has_users():
        return lab_sign_in_page()
    return _legacy_sign_in_page()


def _legacy_sign_in_page() -> str:
    """The page a browser without credentials is given.

    The shell's palette is inlined because its bundle requires authentication.
    """
    has_password = bool(SETTINGS.password_hash)
    recovery = """
        <p class=aside>Lost it? Run this on the machine running NextTex:</p>
        <pre class=aside><code>.venv/bin/python server/run.py --print-url</code></pre>
    """
    if has_password:
        body = f"""
        <form id=f autocomplete=on>
          <label for=p>Password</label>
          <input id=p name=password type=password autocomplete=current-password
                 autofocus required>
          <p id=e role=alert hidden></p>
          <button type=submit>Sign in</button>
        </form>
        {recovery}
        <p class=aside>Or <code>run.py --set-password</code> to choose a new
        one, then restart NextTex.</p>
        """
    else:
        body = f"""
        <p><b>You need the full link.</b> This install has no password yet, so
        the only way in is the address the server printed: the one
        ending <code>?token=&hellip;</code></p>
        {recovery}
        <p class=aside>You can set a password once you are in.</p>
        """
    return f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>NextTex</title>
<script>
  try {{
    var theme = localStorage.getItem('nexttex.theme');
    if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
  }} catch (e) {{}}
</script>
<style>
  :root {{
    color-scheme: light dark;
    --surround:light-dark(#EAF0F6, #161D26);
    --surface:light-dark(#FDFEFF, #202933);
    --surface-3:light-dark(#E2E9F1, #344253);
    --ink:light-dark(#172334, #E6EBF2);
    --ink-2:light-dark(#3F5065, #C7D1DD);
    --ink-3:light-dark(#536477, #A7B7C8);
    --control-line:light-dark(#758598, #75869A);
    --pen:light-dark(#1858A8, #84B7FF);
    --on-pen:light-dark(#FFFFFF, #101E32);
    --error:light-dark(#AB3439, #FF958F);
  }}
  :root[data-theme="dark"] {{ color-scheme: dark; }}
  :root[data-theme="light"] {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  ::selection {{ background: color-mix(in oklab, var(--pen) 22%, transparent); }}
  body {{ margin:0; min-height:100dvh; display:grid; place-items:center;
          grid-template-columns:minmax(0,1fr);
          background:var(--surround); color:var(--ink);
          font:13.5px/1.55 ui-sans-serif,system-ui,sans-serif; padding:1.5rem; }}
  main {{ background:var(--surface); border:1px solid var(--surface-3);
          border-radius:8px; padding:16px; width:min(23rem,100%); min-width:0;
          box-shadow:0 3px 12px rgb(20 33 52 / 10%); }}
  .top {{ display:flex; align-items:center; gap:8px; }}
  h1 {{ font:600 15px/1.3 ui-sans-serif,system-ui,sans-serif; margin:0; }}
  .lead {{ color:var(--ink-3); margin:6px 0 14px; font-size:12.5px; }}
  label {{ display:block; font-size:12.5px; color:var(--ink-3);
           margin-bottom:4px; }}
  input {{ width:100%; padding:5px 8px; font:inherit; color:var(--ink);
           background:var(--surface); border:1px solid var(--control-line);
           border-radius:4px; }}
  input:focus-visible, button:focus-visible {{
    outline:2px solid var(--pen); outline-offset:2px; }}
  button {{ margin-top:10px; width:100%; height:28px; font:inherit;
            font-weight:600; color:var(--on-pen); background:var(--pen);
            border:0; border-radius:4px;
            cursor:pointer; }}
  button:hover:not([disabled]) {{ background:color-mix(in oklab, var(--pen) 90%, var(--ink)); }}
  button[disabled] {{ background:var(--surface-3); color:var(--ink-3); cursor:default; }}
  code {{ font:12px ui-monospace,SFMono-Regular,monospace; }}
  pre {{ margin:4px 0 0; padding:5px 8px; background:var(--surround);
         border:1px solid var(--surface-3); border-radius:3px;
         overflow-x:auto; color:var(--ink-2); }}
  pre code {{ color:var(--ink-2); }}
  pre.aside {{ color:var(--ink-2); }}
  p {{ margin:10px 0 0; }}
  .aside {{ color:var(--ink-3); font-size:12.5px; }}
  #e {{ color:var(--error); font-size:12.5px; margin:6px 0 0; }}
</style>
<main>
  <div class=top>
    <!-- The app's own mark, path for path, rather than an approximation of
         it: this page cannot import the component, and two drawings that
         are nearly the same read worse than one that is. -->
    <svg width="18" height="18" viewBox="0 0 32 32" role="img"
         aria-label="NextTex">
      <rect x="7" y="3" width="18" height="26" rx="2" fill="none"
            stroke="var(--ink)" stroke-width="1.9" />
      <path d="M11.9 9 L20.1 23" fill="none" stroke="var(--pen)"
            stroke-width="3.2" stroke-linecap="round" />
    </svg>
    <h1>NextTex</h1>
  </div>
  <p class=lead>Sign in to reach your projects.</p>
  {body}
</main>
<script>
  var f = document.getElementById('f');
  if (f) f.addEventListener('submit', async function (ev) {{
    ev.preventDefault();
    var e = document.getElementById('e'), b = f.querySelector('button');
    e.hidden = true; b.disabled = true; b.textContent = 'Signing in\u2026';
    try {{
      var r = await fetch('/api/login', {{
        method: 'POST', headers: {{ 'content-type': 'application/json' }},
        body: JSON.stringify({{ password: document.getElementById('p').value }})
      }});
      if (r.ok) {{ location.replace(location.pathname + location.search); return; }}
      var d = await r.json().catch(function () {{ return {{}}; }});
      e.textContent = d.error || 'That is not the password.';
    }} catch (err) {{
      e.textContent = 'Could not reach the server.';
    }}
    e.hidden = false; b.disabled = false; b.textContent = 'Sign in';
    document.getElementById('p').select();
  }});
</script>
</html>
"""


# ---------------------------------------------------------------------------
# Sharing a project with other installs


@app.get("/api/projects/{project_id}/collab")
async def collab_state(project_id: str):
    """Whether this project is shared, with whom, and whether they are here."""
    return _collab_state(session_for(project_id))


@app.post("/api/projects/{project_id}/collab/share")
async def start_sharing(project_id: str, name: str = Body("", embed=True)):
    """Make a private project a shared one.

    "First" carries no privileges and is not recorded as anything: there is
    no owner, which is the point. Every member can invite, and every member
    can remove.
    """
    if not collab_transport.available():
        raise HTTPException(
            501,
            "Peer-to-peer collaboration is not available on this platform. "
            "iroh publishes no wheel for it yet.",
        )
    session = session_for(project_id)
    newly = not session.peers.share.shared
    session.peers.begin_sharing(name or SETTINGS.display_name or "Unnamed")
    await session.peers.start()
    if newly:
        # "Keep on my host" is on by default: a writer who paired with a
        # host did it so their shared projects would be kept there.
        for kept in list(SETTINGS.hosts):
            spawn(_keep_on(session, kept), "asking the host to keep a project")
    return _collab_state(session)


# ---------------------------------------------------------------------------
# The always-on host


def _install_endpoint() -> collab_endpoint.Endpoint:
    me = collab_identity.peer_id()
    return collab_endpoint.endpoint_for(me, collab_peers.maker(me))


def _host_name() -> str:
    return SETTINGS.display_name or "An always-on host"


def _is_kept(root: Path) -> bool:
    """Whether a folder is one a host keeps for its writers."""
    try:
        return Path(root).resolve().parent == SETTINGS.kept_root().resolve()
    except OSError:
        return False


def _kept_projects() -> list[dict]:
    out = []
    for entry in REGISTRY.list():
        root = Path(entry["path"])
        if _is_kept(root):
            out.append({"id": entry.get("id", ""), "name": root.name,
                        "missing": bool(entry.get("missing"))})
    return out


def _share_is_kept(share_id: str) -> bool:
    for entry in REGISTRY.list():
        root = Path(entry["path"])
        if not _is_kept(root):
            continue
        try:
            data = json.loads((root / ".nexttex" / "collab" / "share.json").read_text())
        except (OSError, ValueError):
            continue
        if data.get("share_id") == share_id:
            return True
    return False


async def _keep_for_host(invite: str, project: str) -> str:
    """Join a writer's invite into a folder of the host's own and accept it
    with nobody asked, since nobody is here to look at an offer card."""
    share = str(_unwrap_invite(invite).get("share") or "")
    if not WELL_FORMED_SHARE_ID.fullmatch(share):
        return "That invite could not be read."
    if _share_is_kept(share):
        return ""
    root = SETTINGS.kept_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        target = collab_host.folder_for(root, project)
    except (PermissionError, OSError) as error:
        return str(error)
    try:
        offered = await join_share(invite=invite, path=str(target))
        await accept_join(token=offered["token"])
    except HTTPException as error:
        return str(error.detail)
    except Exception:
        log.exception("a host could not keep a project")
        return "The host could not take the project."
    return ""


HOST_SERVICE = collab_host.HostService(
    settings=lambda: SETTINGS, save=lambda: _save_settings(),
    keep=_keep_for_host, name=_host_name,
)


async def _serve_host(on: bool) -> None:
    collab_peers.HOSTING = on
    if on and not SETTINGS.host_secret:
        SETTINGS.host_secret = collab_host.make_secret()
        _save_settings()
    if not collab_transport.available():
        return
    await _install_endpoint().serve_host(HOST_SERVICE.handle if on else None)


def _host_state() -> dict:
    endpoint = _install_endpoint()
    address = endpoint.transport.address() if endpoint.transport is not None else ""
    # Connected is a live link in any open project; there is no link to a
    # host or a writer outside one.
    linked = {
        peer for session in list(SESSIONS.values())
        for peer, link in list(session.peers.links.items()) if link.alive
    }
    return {
        "host": SETTINGS.host,
        "code": collab_host.make_code(address, SETTINGS.host_secret)
        if SETTINGS.host and address and SETTINGS.host_secret else "",
        "root": str(SETTINGS.kept_root()),
        "paired": [{"peer": p.get("peer", ""), "name": p.get("name", ""),
                    "connected": p.get("peer", "") in linked} for p in SETTINGS.host_paired],
        "kept": _kept_projects(),
        "hosts": [{"peer": h.get("peer", ""), "name": h.get("name", ""),
                   "connected": h.get("peer", "") in linked} for h in SETTINGS.hosts],
        "boot": _boot_state() if SETTINGS.host else "",
    }


def _boot_state() -> str:
    """"yes" when this machine starts NextTex at boot with nobody logged
    in, "no" when it could and does not, "" where that cannot be told."""
    if not sys.platform.startswith("linux"):
        return ""
    from nexttex.install import service

    answer = service.lingering(_boot_user())
    return "" if answer is None else ("yes" if answer else "no")


@app.get("/api/host")
async def host_state():
    """This install as a host, and the hosts it is paired with."""
    return _host_state()


@app.post("/api/host")
async def set_host(on: bool = Body(..., embed=True)):
    """Turn host mode on or off. Off keeps the kept projects and the
    pairings; it stops answering new writers and building nothing changes."""
    if on and not collab_transport.available():
        raise HTTPException(501, "Not available on this platform.")
    SETTINGS.host = on
    _save_settings()
    await _serve_host(on)
    return _host_state()


def _boot_user() -> str:
    import getpass

    return os.environ.get("USER") or getpass.getuser()


@app.post("/api/host/boot")
async def host_starts_at_boot():
    """Ask the machine to start NextTex when it boots, with nobody logged
    in, which a host needs to be always on. Linux only: its answer is one
    `loginctl` away. Asked in a thread, since that may wait on polkit."""
    if not sys.platform.startswith("linux"):
        raise HTTPException(
            501,
            "Only Linux can be asked from here. On Windows, run "
            "scripts\\register-task.ps1 -AtStartup from an administrator's PowerShell.",
        )
    from nexttex.install import service

    said = await asyncio.to_thread(service.start_at_boot, _boot_user())
    state = _host_state()
    state["said"] = said
    return state


@app.post("/api/host/code")
async def new_host_code():
    """A new pairing code. Installs already paired stay paired."""
    SETTINGS.host_secret = collab_host.make_secret()
    _save_settings()
    return _host_state()


@app.delete("/api/host/paired/{peer}")
async def unpair_writer(peer: str):
    """Stop keeping new projects for an install. What it already shared
    stays, since the host is a member of those shares like anybody."""
    SETTINGS.host_paired = [p for p in SETTINGS.host_paired if p.get("peer") != peer]
    _save_settings()
    return _host_state()


@app.post("/api/hosts")
async def pair_with_host(code: str = Body(..., embed=True)):
    """Pair with a host by its code: it is asked, once, and remembered."""
    if not collab_transport.available():
        raise HTTPException(501, "Not available on this platform.")
    read = collab_host.read_code(code)
    if read is None:
        raise HTTPException(400, "That does not look like a pairing code.")
    answer = await collab_host.ask(
        _install_endpoint(), read["address"], read["secret"],
        SETTINGS.display_name or "Unnamed",
    )
    if not answer["ok"]:
        raise HTTPException(400, answer["reason"] or "The host said no.")
    if answer["peer"] == collab_identity.peer_id():
        raise HTTPException(400, "That is this install's own code.")
    SETTINGS.hosts = [h for h in SETTINGS.hosts if h.get("peer") != answer["peer"]] + [{
        "peer": answer["peer"], "name": answer["name"] or "A host",
        "address": read["address"], "secret": read["secret"],
    }]
    _save_settings()
    return _host_state()


@app.delete("/api/hosts/{peer}")
async def unpair_host(peer: str):
    SETTINGS.hosts = [h for h in SETTINGS.hosts if h.get("peer") != peer]
    _save_settings()
    return _host_state()


async def _keep_on(session: ProjectSession, kept: dict) -> str:
    """Ask a paired host to keep this shared project: an invite, handed to
    it with the pairing secret and the project's name."""
    network = session.peers
    invite = network.invite(SETTINGS.display_name or "Unnamed")
    answer = await collab_host.ask(
        _install_endpoint(), kept.get("address", ""), kept.get("secret", ""),
        SETTINGS.display_name or "Unnamed", invite=invite,
        project=Path(session.project.root).name,
    )
    if not answer["ok"]:
        log.warning("the host %s did not keep %s: %s",
                    kept.get("name", ""), session.project.root, answer["reason"])
        network.last_error = answer["reason"]
    return "" if answer["ok"] else answer["reason"]


def _collab_state(session: ProjectSession) -> dict:
    state = session.peers.state()
    members = {m["peer"]: m for m in state["members"]}
    state["hosts"] = [
        {"peer": h.get("peer", ""), "name": h.get("name", ""),
         "keeping": bool(members.get(h.get("peer", "")))
         and not members[h.get("peer", "")]["removed"]}
        for h in SETTINGS.hosts
    ]
    state["hosting"] = SETTINGS.host
    return state


@app.post("/api/projects/{project_id}/collab/host")
async def keep_on_host(project_id: str, peer: str = Body(..., embed=True),
                       on: bool = Body(..., embed=True)):
    """Keep this shared project on a paired host, or stop."""
    session = session_for(project_id)
    kept = next((h for h in SETTINGS.hosts if h.get("peer") == peer), None)
    if kept is None:
        raise HTTPException(404, "That host is not paired with this install.")
    if not session.peers.share.shared:
        raise HTTPException(400, "Share the project first.")
    if on:
        reason = await _keep_on(session, kept)
        if reason:
            raise HTTPException(502, reason)
    elif session.peers.share.allows(peer):
        session.peers.remove(peer)
    return _collab_state(session)


@app.post("/api/projects/{project_id}/collab/invite")
async def make_invite(project_id: str):
    """A single-use string for one other install.

    Only its hash is kept. Somebody who reads the config file cannot use an
    invite out of it, and it can be spent exactly once.
    """
    if not collab_transport.available():
        raise HTTPException(501, "Not available on this platform.")
    session = session_for(project_id)
    # Sharing first, then listening, then the invite. Starting the transport
    # before the project was shared did nothing -- `start` returns
    # immediately for an unshared project -- so `address()` was empty and the
    # invite carried nothing to dial.
    name = SETTINGS.display_name or "Unnamed"
    session.peers.begin_sharing(name)
    await session.peers.start()
    invite = session.peers.invite(name)
    if not _unwrap_invite(invite).get("address"):
        raise HTTPException(
            503, "This install is not reachable yet. Try again in a moment.",
        )
    return {"invite": invite}


def _unwrap_invite(invite: str) -> dict:
    from server.collab.peers import _unwrap

    try:
        return _unwrap(invite)
    except Exception:
        return {}


@app.post("/api/collab/join")
async def join_share(
    invite: str = Body(..., embed=True),
    path: str = Body(..., embed=True),
):
    """Accept an invite into a folder of our own.

    The folder must be empty or new.  Two documents built independently from
    identical text merge into *both* copies -- every line twice -- and
    nothing raises, so a joiner has to start from nothing and be sent the
    whole state.
    """
    if not collab_transport.available():
        raise HTTPException(501, "Not available on this platform.")

    share = str(_unwrap_invite(invite).get("share") or "")
    whole = _whole_copy(Path(path), share)
    if whole is not None:
        return whole
    target, made = _folder_for_joining(path)
    # Joined *before* the project is opened, because an empty folder is not
    # yet a project: `ProjectSession` needs a main document, and the joiner
    # has no files at all until the first sync brings them.  So this is a
    # bootstrap -- documents, then disk, then a project -- and the session
    # that opens afterwards finds an ordinary LaTeX folder.
    project = Project.open(target)
    store = CollabStore(project)
    network = PeerNetwork(store)
    return await _hold_join(
        target, project, store, network,
        # A host with no name of its own joins as what it called itself when
        # it paired, so a writer sees one name for it, not "Unnamed".
        network.join(invite, SETTINGS.display_name or (_host_name() if SETTINGS.host else "Unnamed")),
        made=made,
    )


@app.post("/api/collab/rejoin")
async def rejoin_share(
    share: str = Body(..., embed=True),
    path: str = Body(..., embed=True),
):
    """Get back into a share this install is a member of, with no invite.

    For the project whose folder is gone. The card in the state directory
    says which share it was and whom to dial, and every member's gate
    admits a member's key on its own, so the invite an ordinary join
    needs is not needed here. The rest is the ordinary held join: the
    project arrives into memory, the offer card lists it, and accepting
    writes it and points the old registry entry at the new folder.
    """
    if not collab_transport.available():
        raise HTTPException(501, "Not available on this platform.")
    if not WELL_FORMED_SHARE_ID.fullmatch(share or ""):
        raise HTTPException(404, "That is not a share this install knows.")
    card_path = shares_home() / f"{share}.json"
    try:
        card = json.loads(card_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(404, "That is not a share this install knows.")
    if not isinstance(card, dict) or card.get("share_id") != share:
        raise HTTPException(404, "That is not a share this install knows.")

    whole = _whole_copy(Path(path), share)
    if whole is not None:
        _card_points_at(share, card, Path(whole["project"]["path"]))
        return whole
    target, made = _folder_for_joining(path)
    project = Project.open(target)
    store = CollabStore(project)
    network = PeerNetwork(store)
    # The card is this share's one card, and it points at the old folder
    # until the rejoin is accepted: a rejoin that is discarded must leave
    # it as it was.
    network.share.card_dir = None
    return await _hold_join(
        target, project, store, network, network.rejoin(card),
        rejoining=True, previous=str(card.get("path") or ""), made=made,
    )


def _card_points_at(share: str, card: dict, target: Path) -> None:
    """A rejoin into a whole copy: the card follows it there."""
    from server.collab.peers import Share

    held = Share(target / ".nexttex" / "collab", card_dir=shares_home(),
                 project_root=target)
    held.save_card()
    previous = str(card.get("path") or "")
    old_root = Path(previous) if previous else None
    if (
        old_root is not None and REGISTRY.path_for(id_for(old_root)) is not None
        and old_root.resolve() != target.resolve()
    ):
        REGISTRY.relocate(old_root, target)


def _folder_for_joining(path: str) -> tuple[Path, "JoinMade | None"]:
    """The folder a join or a rejoin arrives in, and what the join made.

    Three kinds of folder. An empty or new one is the ordinary case, and
    the join owns everything in it. One that already has files is a copy:
    a git clone, a backup, a copy made before sharing. The join then owns
    only `.nexttex/collab`, or all of `.nexttex/` if that was not there,
    and the files are reconciled against the shared document at accept.
    A copy that carries its own `.nexttex/collab/docs` was a project of
    its own with ids of its own, so that directory is moved aside before
    the store is built, or the store would load its manifest. A copy that
    already holds `share.json` is answered elsewhere: see `_whole_copy`.
    """
    target = Path(path).expanduser()
    if not target.exists() or not any(target.iterdir()):
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HTTPException(400, f"Could not make that folder: {error}")
        return target, None
    state = target / ".nexttex"
    collab = state / "collab"
    made = JoinMade(state_dir=not state.exists())
    if (collab / "docs").exists() or (collab / "share.json").exists():
        aside = state / "collab.before-rejoin"
        if aside.exists():
            aside = state / f"collab.before-rejoin-{int(time.time())}"
        try:
            collab.rename(aside)
        except OSError as error:
            raise HTTPException(400, f"Could not set aside that folder's own records: {error}")
        made.aside = aside
    return target, made


def _whole_copy(target: Path, share: str) -> dict | None:
    """A folder that already holds this share's record and document logs.

    The `.y` logs are the sync state, so such a copy reconnects with
    nothing to reconcile: it is registered and opened, and the answer is
    the project rather than an offer. A copy of a different share is
    refused, since two shares' documents must never be merged.
    """
    target = Path(target).expanduser()
    record = target / ".nexttex" / "collab" / "share.json"
    if not record.is_file():
        return None
    from server.collab.peers import Share

    held = Share(target / ".nexttex" / "collab")
    if held.share_id != share:
        raise HTTPException(
            409, "That folder holds a copy of a different shared project.",
        )
    if not (target / ".nexttex" / "collab" / "docs").is_dir():
        return None
    # Only a copy somebody said yes to. A join that ended without an
    # answer, the server stopped while the offer was up, leaves its
    # `share.json` and part of the documents; opened as a whole copy, a
    # second invite into that folder answered "opened" in under a second
    # with ten of fifty files and no link (12 November 2026). A folder
    # this install already lists is its own project whatever the record
    # says, as every copy accepted before `accepted_at` existed is.
    if not held.accepted_at and REGISTRY.path_for(id_for(target)) is None:
        return None
    project = REGISTRY.add(str(target))
    session_for(project.id)
    _restart_watch()
    return {"ok": True, "opened": True, "project": {"id": project.id, "path": str(target)}}


async def _hold_join(target: Path, project: Project, store, network, opening,
                     *, rejoining: bool = False, previous: str = "",
                     made: "JoinMade | None" = None) -> dict:
    """Let a project arrive into memory, and hold it for an answer.

    `opening` is the coroutine that dials: a join with an invite or a
    rejoin from the card.  Whatever fails on the way leaves nothing of
    the join's behind, and nothing of the writer's touched.

    Into a folder that already has files, the store must build no
    document from the disk: those documents exist elsewhere and are on
    their way, and one built here from the same text merges into every
    line twice.  So seeding is off for the whole hold, every text
    document is opened from what arrived, and the plan for the disk is
    made read-only, for the offer card.
    """
    if made is not None:
        store.seed_from_disk = False
    store.holding = True
    plan: list = []
    try:
        reason = await opening
        if not reason:
            reason = await _wait_for_the_project(store)
            if reason and network.last_error:
                # Why nothing came, when a peer said: being refused as not
                # a member is the case worth naming.
                reason = f"{reason} The other end said: {network.last_error}."
        if not reason and made is not None:
            for file_id, record in list(store.files.items()):
                if record.get("kind") == "text" and not record.get("trashed"):
                    store.body(file_id)
            plan = store.reconcile_plan()
    except Exception:
        await network.close()
        store.close()
        _undo_join(target, made)
        raise

    if reason:
        await network.close()
        store.close()
        _undo_join(target, made)
        raise HTTPException(400, reason)

    # Nothing is written here, which is what the card below says. It used
    # to flush every document to disk and then close the store, which
    # flushes again, so by the time the offer was built the folder held the
    # whole project: the Windows laptop found `main.tex` complete and
    # readable while the card saying "Nothing has been written yet" was
    # still on screen, and two other files carrying an mtime a minute
    # older. Discard then had to delete real files rather than decline to
    # create them, which is the opposite of what the writer was promised.
    #
    # The store and its connection stay open until the answer, and
    # `PendingJoin.release` closes them either way.

    # Held open rather than written and registered. Accepting an invite is
    # downloading somebody else's files, and until now the first moment a
    # person could look at what they had accepted was after all of it was on
    # their disk. The documents are in memory here and the manifest names
    # every one of them, so the answer is offered before anything is written.
    token = secrets.token_urlsafe(16)
    PENDING_JOINS[token] = PendingJoin(
        token=token, target=target, project=project, store=store,
        network=network, at=time.monotonic(), rejoining=rejoining,
        previous=previous, made=made, plan=plan,
    )
    return {
        "ok": True,
        "token": token,
        "path": str(target),
        "existing": made is not None,
        "files": _offered_files(store, project, plan),
    }


@dataclass
class PendingJoin:
    """A join that has arrived and has not been accepted."""

    token: str
    target: Path
    project: Project
    store: object
    network: object
    at: float
    #: A rejoin from the share card rather than a join from an invite, and
    #: the folder the card pointed at before, so accepting can point the
    #: registry's entry for it at the new folder rather than add a second.
    rejoining: bool = False
    previous: str = ""
    #: What the join made in a folder that already had files, so that a
    #: discard, a timeout or a failure removes exactly that and nothing
    #: the writer had. `None` for the empty folder a join makes itself.
    made: "JoinMade | None" = None
    #: The reconciliation, for a folder that already had files.
    plan: list = field(default_factory=list)

    async def release(self, keep: bool) -> None:
        """Close the connection, and remove what the join made unless kept."""
        with contextlib.suppress(Exception):
            await self.network.close()
        with contextlib.suppress(Exception):
            self.store.close()
        if not keep:
            _undo_join(self.target, self.made)
            if not self.rejoining:
                # A join that was declined wrote a card for a folder that
                # no longer exists.  A rejoin never wrote one: the share's
                # card is the one it read, and it stays as it was.
                with contextlib.suppress(Exception):
                    self.network.share.drop_card()


@dataclass
class JoinMade:
    """What a join into a folder that already had files created there."""

    #: `.nexttex/` did not exist before, so all of it is the join's.
    state_dir: bool = False
    #: Where the folder's own `.nexttex/collab` was moved, if it had one.
    aside: Path | None = None


def _undo_join(target: Path, made: "JoinMade | None") -> None:
    """Remove what a join made, and only that.

    Every path that took a join down used to `rmtree` the folder, which
    was right for the empty folder the join had made and would have been
    the writer's whole copy for a join into one that already had files.
    """
    if made is None:
        shutil.rmtree(target, ignore_errors=True)
        return
    state = target / ".nexttex"
    if made.state_dir:
        shutil.rmtree(state, ignore_errors=True)
        return
    shutil.rmtree(state / "collab", ignore_errors=True)
    if made.aside is not None and made.aside.exists():
        with contextlib.suppress(OSError):
            made.aside.rename(state / "collab")


#: Whether the watcher's failure has already been logged. It retries every
#: second, and a fault that persists would otherwise write a stack trace a
#: second for as long as the server runs.
_WATCHER_COMPLAINED = False

#: Projects whose session is being closed right now, each with the event
#: its close sets when it is over. `session_for` refuses while an id is in
#: here rather than building a second session beside the one going away:
#: `close()` awaits, so between popping a session and finishing with it
#: there was a window in which any request built a fresh one over the same
#: project, and the two then flushed the same documents to the same files
#: from two sets of state. The event is what lets a request arriving in
#: that window wait for it to pass rather than be told to try again.
CLOSING: dict[str, asyncio.Event] = {}

#: How long a request arriving during a close waits for it before it is
#: told 503 after all. A close is a flush and a few socket closes, so the
#: wait is nearly always a few milliseconds; the ceiling exists so that a
#: close stuck on a disk cannot hold every request to the project for ever.
CLOSE_WAIT_SECONDS = 3.0


async def _close_session(project_id: str, session) -> None:
    """Take a session down with nothing able to replace it halfway.

    Two closes of one project can overlap, the reaper's and a provider
    change's, and the second reuses the first's event rather than
    replacing it: a replaced event is never set, so whoever was waiting on
    it would sleep out the whole ceiling and then be refused.
    """
    over = CLOSING.setdefault(project_id, asyncio.Event())
    try:
        await session.close()
    finally:
        SESSIONS.pop(project_id, None)
        if CLOSING.get(project_id) is over:
            del CLOSING[project_id]
        over.set()


async def _wait_for_close(project_id: str) -> None:
    """Let a close that is under way finish, for up to the ceiling."""
    over = CLOSING.get(project_id)
    if over is None:
        return
    try:
        await asyncio.wait_for(over.wait(), CLOSE_WAIT_SECONDS)
    except asyncio.TimeoutError:
        pass

#: Joins waiting for somebody to look at them. Bounded by the reaper below,
#: because each one holds a peer connection and a set of documents open.
PENDING_JOINS: dict[str, PendingJoin] = {}

#: How long a join may sit unanswered. Long enough to read a list of files
#: and short enough that a tab closed on the question does not hold a peer
#: connection open for the life of the server.
JOIN_DECISION_TIMEOUT = 10 * 60


async def _ingest_on_loop(session, relative: str, text: str) -> None:
    """Fold text into a shared document, from the loop it belongs to."""
    session.collab.ingest(relative, text)


def _offered_files(store, project: Project, plan: list | None = None) -> list[dict]:
    """What the other end has sent, as a person would want to see it.

    `refused` rather than silently absent: a joiner is better served by
    being told that a `latexmkrc` was offered and will not be written than
    by a list that quietly omits it. What was offered is the more
    interesting fact of the two.

    With a `plan`, for a folder that already had files, each file carries
    what accepting would do to it, and files that exist only here are
    listed as well, since they are about to reach everybody.
    """
    outcomes = {item["path"]: item["outcome"] for item in plan or []}
    offered = []
    for item in plan or []:
        if item["outcome"] in ("new here", "deleted elsewhere"):
            relative = item["path"]
            try:
                size = project.resolve(relative).stat().st_size
            except (OSError, ValueError):
                size = 0
            offered.append({
                "path": relative, "kind": item["kind"], "size": size,
                "refused": is_control_path(Path(relative)),
                "outcome": item["outcome"],
            })
    for file_id, record in store.files.items():
        if record.get("trashed"):
            continue
        relative = str(record.get("path") or "")
        if not relative:
            continue
        # Measured here, from what actually arrived, rather than taken from
        # the record. That number is written once, when the sharer first
        # adopts a file, and is never refreshed as the document is edited,
        # so the card was quoting a size from whenever the project was
        # first shared: the laptop was shown 3 kB for a file that landed at
        # 957 bytes.
        #
        # It is still the sender's line endings. A joiner on Windows writes
        # CRLF and gets a file a byte or two longer per line, which is why
        # the card says these are the sizes as sent.
        kind = str(record.get("kind") or "binary")
        body = store.body(file_id) if kind == "text" else None
        size = (
            len(str(body).encode("utf-8")) if body is not None
            else int(record.get("size") or 0)
        )
        offered.append({
            "path": relative,
            "kind": kind,
            "size": size,
            "refused": is_control_path(Path(relative)),
            "outcome": outcomes.get(relative, "new from peers"),
        })
    offered.sort(key=lambda item: item["path"])
    return offered


@app.post("/api/collab/join/accept")
async def accept_join(token: str = Body(..., embed=True)):
    """Write what arrived, and make it a project."""
    pending = PENDING_JOINS.pop(token, None)
    if pending is None:
        raise HTTPException(404, "That invite is no longer waiting to be answered.")
    try:
        # Every record, not only the ones an observer happened to mark
        # dirty. `_dirty` is filled by the watcher on a document that
        # changed, and a document that arrived empty produces no change to
        # observe, so a zero-length file was named in the manifest, listed
        # on the offer card, accepted, and never written: the writer got a
        # project with a file missing and nothing saying which.
        pending.store.holding = False
        if pending.made is not None:
            # A copy that had files: the plan the card showed, done now,
            # with a history and a trash of this folder's own to keep what
            # loses, since there is no session yet to hold them.
            state_dir = pending.project.state_dir
            history = History(state_dir / "history")
            me = collab_identity.peer_id()
            who = SETTINGS.display_name or ""
            trash = Trash(
                state_dir / "trash", history, pending.target,
                identity=lambda: {"peer": me, "who": who},
            )
            pending.store.reconcile_apply(
                pending.plan, history=history, trash=trash, peer=me, who=who,
            )
        pending.store.project_everything()
        pending.store.flush()
        if pending.rejoining:
            # Only now does the card point at the new folder.
            pending.network.share.card_dir = shares_home()
        # Said yes to: from here `_whole_copy` may open this folder as the
        # share's copy. Before it, the folder is a join waiting on its
        # answer, or one that never had one.
        share = getattr(pending.network, "share", None)
        if share is not None:
            share.accepted_at = time.time()
            share.save()
    finally:
        await pending.release(keep=True)
    # Registered only now: a join that was never accepted leaves nothing
    # behind for somebody to find later and wonder about.  A rejoin whose
    # old folder is still a registry entry takes that entry's place, so
    # the list does not show the missing folder beside the new one.
    old_root = Path(pending.previous) if pending.previous else None
    if (
        pending.rejoining and old_root is not None
        and REGISTRY.path_for(id_for(old_root)) is not None
        and old_root.resolve() != pending.target.resolve()
    ):
        project = REGISTRY.relocate(old_root, pending.target)
    else:
        project = REGISTRY.add(str(pending.target))
    # Opened now, so its peers reach it at once. The browser opens it
    # itself on accepting; a script using the routes alone did not, and
    # the cross-machine check found the desktop unable to connect to a
    # freshly rejoined laptop until somebody opened the project there.
    session_for(project.id, quiet=_is_kept(pending.target))
    _restart_watch()
    return {
        "ok": True,
        "project": {"id": pending.project.id, "path": str(pending.target)},
    }


@app.post("/api/collab/join/discard")
async def discard_join(token: str = Body(..., embed=True)):
    """Say no, and leave nothing behind."""
    pending = PENDING_JOINS.pop(token, None)
    if pending is None:
        raise HTTPException(404, "That invite is no longer waiting to be answered.")
    await pending.release(keep=False)
    return {"ok": True}


#: The most a join waits for the project while it is still arriving.
JOIN_CEILING = 600.0


async def _wait_for_the_project(store, seconds: float = 30.0,
                                ceiling: float = JOIN_CEILING) -> str:
    """Wait until the other peer has sent us a project, or say why not.

    A join is the one moment a person is watching a progress indicator, so
    it waits rather than returning an empty folder and leaving them to
    wonder. Thirty seconds is generous for a paper and mean for a thesis
    full of figures; the files that have arrived are kept either way.

    The manifest is not the project. It named every file and arrived first,
    and `send_documents` pipelines the bodies behind it without waiting for
    a reply, so "any text record exists" was true well before the text did:
    the wait ended, half a second was slept for luck, and whatever had not
    landed by then was written to disk as an empty file. This waits for the
    bodies, and only stops early when every text document has one.

    Or has been answered for. A recorded size is not a promise of text:
    it is written once, at adoption, and the sharer may hold a document
    that is empty because the file has since been emptied, because it is
    a link that leads out of the project and is never read, or because it
    is not UTF-8. Waiting for those to fill waited the whole deadline on
    every attempt, so a sync answer for the document counts as its
    arrival, since after it the document holds what the sharer's does.

    The deadline is `seconds` of quiet, not `seconds` in all. A paper
    whose manifest holds thousands of records, most of them deleted
    files, sends a sync step and a history ask for each before the
    answers that fill its text. A Windows laptop never got through them
    in thirty seconds, so every join of two such papers was abandoned
    before a single text document had been answered, while a copy of
    the same join on Linux finished in two. So the wait
    runs while frames keep being handled, as `CollabStore.heard` records,
    up to `ceiling` in all.
    """
    loop = asyncio.get_running_loop()
    began = loop.time()

    def quiet_for() -> float:
        return loop.time() - max(began, float(getattr(store, "heard", 0.0) or 0.0))

    def wanted() -> list[str]:
        return [
            file_id for file_id, record in store.files.items()
            if record.get("kind") == "text" and not record.get("trashed")
        ]

    answered = getattr(store, "answered", set())

    def still_waiting(listed: list[str]) -> list[str]:
        # A record with a size of zero really is empty, and waiting for
        # it to have contents would wait for ever.
        return [
            file_id for file_id in listed
            if int(store.files[file_id].get("size") or 0) > 0
            and f"text/{file_id}" not in answered
            and not str(store.body(file_id) or "")
        ]

    def noted(reason: str, waiting: int) -> str:
        # One line in the diagnostics log for every join, so a slow one on
        # a machine nobody here can watch says where its time went.
        frames = getattr(store, "frames_in", {}) or {}
        diag.event(
            "join", seconds=round(loop.time() - began, 1), arrived=not reason,
            texts=len(wanted()), answered=len(answered), waiting=waiting,
            frames={str(kind): [n, round(total, 2), round(longest, 3)]
                    for kind, (n, total, longest) in sorted(frames.items())},
        )
        return reason

    while quiet_for() < seconds and loop.time() - began < ceiling:
        listed = wanted()
        if listed and not still_waiting(listed):
            return noted("", 0)
        await asyncio.sleep(0.1)

    listed = wanted()
    if listed:
        # Something arrived and not all of it. Better to say so than to
        # write the half that came as though it were the project, and to
        # name what is missing, which is what tells a slow link from a
        # file the other end cannot send.
        missing = sorted(str(store.files[f].get("path")) for f in still_waiting(listed))
        named = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
        return noted("Only part of that project arrived in time. Still waiting "
                     f"for {named}. Nothing has been written; try joining again.",
                     len(missing))
    return noted("Nothing arrived from that peer. They may be offline, or the "
                 "invite may already have been used.", 0)


@app.delete("/api/projects/{project_id}/collab/member/{peer}")
async def remove_member(project_id: str, peer: str):
    """Disconnect a peer. Not revocation -- they keep what they have."""
    session = session_for(project_id)
    session.peers.remove(peer)
    return session.peers.state()


@app.post("/api/projects/{project_id}/collab/leave")
async def leave_share(project_id: str, delete: bool = Body(False, embed=True)):
    """Take this install out of the share, and optionally delete its copy.

    Without `delete` the folder stays, as a project of this install's own
    with the same documents and history, which is also the answer for an
    install that was removed and wants to keep working. With it the
    session is closed, the entry forgotten and the folder removed, after
    the tombstone has gone out, because the folder going away first is
    the bug that used to publish a deletion of everything to everybody.

    The folder is removed only when it is the registered root of a project
    NextTex has been working in, which `.nexttex/` inside it says; the
    registry can hold any directory somebody once pointed it at, and this
    must not be the route that empties a home directory.
    """
    session = session_for(project_id)
    root = session.project.root
    resolved = root.resolve()
    if delete and (
        resolved == Path.home().resolve()
        or resolved.parent == resolved
        or not (resolved / ".nexttex").is_dir()
        or REGISTRY.path_for(project_id) is None
    ):
        # Decided before leaving, since leaving writes under `.nexttex/`
        # and would make the marker true of any folder.
        raise HTTPException(400, "That folder is not one NextTex can remove.")
    await session.peers.leave()
    if not delete:
        return {"ok": True, "deleted": False, **session.peers.state()}
    await _close_session(project_id, session)
    REGISTRY.remove(root)
    await asyncio.to_thread(shutil.rmtree, resolved, True)
    _restart_watch()
    return {"ok": True, "deleted": True}


# ---------------------------------------------------------------------------
# The shared documents


@app.websocket("/api/projects/{project_id}/sync/{doc_id:path}")
async def sync_socket(websocket: WebSocket, project_id: str, doc_id: str):
    """One browser, one shared document.

    **The authentication here is not decoration.**  Starlette's HTTP
    middleware is not called for the websocket scope, so the check that
    guards the other ninety routes does not guard this one.  Without the
    line below, anyone who can reach the port can read and write every
    document in every open project, and nothing on screen would say so.

    A cookie is what a browser has -- the same one the event stream uses,
    and for the same reason: neither a WebSocket nor an EventSource can send
    an Authorization header from the page.
    """
    principal = authorise_socket_principal(websocket)
    if principal is None:
        await websocket.close(code=1008)
        return

    read_only = False
    if principal.is_agent:
        if not principal.can_agent_access(project_id, "read"):
            await websocket.close(code=1008)
            return
        read_only = not principal.can_agent_access(project_id, "write")
    elif not principal.is_admin:
        role = get_context().projects.role_for(project_id, principal.id)
        if role is None:
            await websocket.close(code=1008)
            return
        read_only = role == "viewer"

    # The wait below is what the HTTP middleware does for every other
    # route and cannot do for this one. Without it a socket arriving while
    # the project was closing found the session still in the table and was
    # served by it, on documents that were being flushed and closed.
    await _wait_for_close(project_id)
    try:
        session = session_for(project_id)
    except HTTPException:
        await websocket.close(code=1003)
        return

    await session.sync.serve(
        websocket,
        doc_id,
        read_only=read_only,
        actor=principal.actor_dict(),
    )


def _ensure_project_in_db(project_id: str) -> None:
    """Backfill legacy Registry projects into SQLite on demand."""
    ctx = get_context()
    if ctx.projects.get_project(project_id) is not None:
        return
    root = REGISTRY.path_for(project_id)
    if root is None:
        raise HTTPException(404, "unknown project")
    cfg = ProjectConfig.load(root) if root.is_dir() else ProjectConfig(name=root.name)
    kind = "ssh" if sshpaths.origin(root) else "local"
    ctx.projects.register_project(project_id, cfg.name or root.name, root, source_kind=kind)


def _publish_members_changed(project_id: str) -> None:
    session = SESSIONS.get(project_id)
    if session is not None:
        spawn(session.events.publish({"type": "members_changed"}), "announce lab members changed")


# ---------------------------------------------------------------------------
# Modular authentication, admin & project sharing routers (server/routers/)

app.include_router(
    build_auth_router(
        cookie_name=COOKIE,
        get_settings=lambda: SETTINGS,
        save_settings=_save_settings,
        supplied_token=_supplied_token,
        issue_legacy_session=_issue_session,
    )
)
app.include_router(build_admin_router())
app.include_router(
    build_projects_router(
        ensure_project_registered=_ensure_project_in_db,
        publish_members_changed=_publish_members_changed,
    )
)
app.include_router(build_ssh_config_router())
app.include_router(
    build_agent_api_router(
        session_for=lambda pid: session_for(pid),
        safe_resolve=lambda sess, p: _safe(sess, p),
        save_text=lambda *a, **kw: _save_text(*a, **kw),
        comments_for=lambda sess, pr=None: _comments(sess, pr),
        wake_ssh_sync=SSH_PROJECTS.wake,
        ensure_project_registered=_ensure_project_in_db,
    )
)
app.include_router(
    build_web_agent_router(
        session_for=lambda pid: session_for(pid),
        get_settings=lambda: SETTINGS,
    )
)


# ---------------------------------------------------------------------------
# Helpers


async def _fetch_missing_blob(session, sha: str, seconds: float = 6.0) -> None:
    """Ask this project's peers for a version's contents, and wait a little.

    A collaborator's version arrives as a line in the log; its contents come
    on demand.  Almost nobody opens almost any old version, so pulling a
    peer's whole history down before the first keystroke would be the wrong
    trade -- but the moment somebody does open one, the bytes have to come
    from somewhere.

    Silent when there is nobody to ask, or when nobody has it: the caller's
    own 404 already says something a person can act on, and saying it again
    in protocol terms would not help.
    """
    if not sha or session.history.blobs.get(sha) is not None:
        return
    peers = getattr(session, "peers", None)
    if peers is None or not peers.links:
        return
    await peers.fetch_blob(sha)
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.1)
        if session.history.blobs.get(sha) is not None:
            return


def _open_session(project: Project, quiet: bool = False) -> ProjectSession:
    """Build a session for a project and put it in service."""
    effective_llm = get_context().web_agent.resolve_llm_config(None, SETTINGS)
    session = ProjectSession(
        project,
        model=effective_llm.model or SETTINGS.model,
        provider=effective_llm.provider,
        api_key=effective_llm.api_key,
        base_url=effective_llm.base_url,
        # The live object rather than a fresh read, so a permission given
        # through a route reaches the next build without a restart.
        settings=lambda: SETTINGS,
        run_remote=lambda cmd: asyncio.to_thread(
            get_context().web_agent.run_remote_ssh_command, project.id, cmd
        ),
        remote_allowed=lambda: bool(
            get_context().web_agent.remote_exec_status(project.id).get("allowed")
        ),
    )
    session.quiet = quiet
    SESSIONS[project.id] = session
    SSH_PROJECTS.start(project.id, project.root)
    session.start_agent_pump()

    async def lost() -> None:
        # The folder is gone from this disk.  The session is closed so
        # nothing more is written under a path that is not there, and the
        # watcher is restarted so it stops asking after it.
        if SESSIONS.get(project.id) is session:
            await _close_session(project.id, session)
            _restart_watch()

    session.on_root_lost = lost
    session.on_renamed = lambda name: REGISTRY.rename(project.root, name)
    # A project that has been shared picks its peers back up when it opens.
    # Nothing is contacted for a project that has not been.
    if session.peers.share.shared:
        spawn(session.peers.start(), "reconnecting to this project's peers")
    _restart_watch()
    return session


def session_for(project_id: str, quiet: bool = False) -> ProjectSession:
    """The session for a project, opening it if it is not open yet.

    `quiet` is for the server's own openings of a project an always-on host
    keeps; any other asking, which is somebody here looking, wakes it.

    "Open" is a thing the user does to a window, not a precondition the
    server keeps.  While it was one, restarting the server 404'd every route
    a tab was using -- including its event stream, which then retried a 404
    every two seconds forever with nothing on screen to say so.  A tab that
    was open before the restart now simply carries on.

    Construction is synchronous, so two requests arriving together cannot
    build two sessions for one project.
    """
    if project_id in CLOSING:
        # Asked before the lookup, because the session is still in the
        # dictionary while it is closing: handing it out would give work to
        # a session whose documents are being flushed and whose watcher is
        # going away, and popping it first instead would let the next
        # request build a second one beside it, so that one project had two
        # sets of documents flushing to the same files. A moment is all
        # this ever is.
        raise HTTPException(503, "That project is closing; try again in a moment.")
    session = SESSIONS.get(project_id)
    if session is not None:
        session.touched = time.monotonic()
        if not quiet:
            session.wake()
        return session
    project = REGISTRY.find(project_id)
    if project is None:
        raise HTTPException(404, "unknown project")
    return _open_session(project, quiet=quiet)


def _tag(text: str | None) -> str:
    """What a file said, for a browser to hand back on its next save.

    A hash of the contents, not a timestamp.  Modification time was tried
    twice: a float second was far too coarse, and even `st_mtime_ns` is only
    as fine as the filesystem chooses to record -- two saves a millisecond
    apart share one on plenty of them, which is exactly the interval this
    has to tell apart.  Content answers the real question anyway: does this
    file still say what the browser last agreed it said.
    """
    if text is None:
        return ""
    return hashlib.blake2b(text.encode("utf-8"), digest_size=8).hexdigest()


def _ingest(session: ProjectSession, target: Path, text: str) -> None:
    """Fold a write that has already landed on disk into the shared document.

    Two things this fixes, both of which showed as "my save did nothing".

    **The path is normalised first.**  `CollabStore.ingest` finds a file by
    matching its manifest on the exact string, so a path that is safe but not
    canonical -- `./main.tex`, `chapters//03.tex` -- missed, triggered a full
    `adopt()` walk of the project on every save looking for it, and then
    returned False.  The file was on disk and the shared document never heard.
    Three of the eight callers were already normalising and three were not.

    **A failure here no longer eats the write.**  This used to be called bare,
    after the file had been written and its version recorded, and before the
    `files_changed` that tells every other tab to reload.  So a raise meant a
    500 whose body said nothing, no announcement, no rebuild, and every other
    window still showing the old text over a file that had already changed.
    In `upload` it was inside the loop, which made it a silently partial
    upload: files one to k on disk, nothing announced, no rebuild.

    The write is the thing the writer asked for and it has already succeeded.
    A collaboration layer that cannot keep up is worth a line in the log, not
    worth throwing their save away.
    """
    try:
        session.collab.ingest(session.project.relative(target), text)
    except Exception:
        log.warning("could not fold %s into the shared document",
                    target.name, exc_info=True)


def _safe(session: ProjectSession, relative: str) -> Path:
    try:
        return session.project.resolve(relative)
    except PermissionError:
        raise HTTPException(403, "path is outside the project")
    except (OSError, ValueError):
        # ValueError is what a NUL byte in the path raises out of resolve();
        # a mistyped URL is a bad request, not a server error.
        raise HTTPException(400, "bad path")


def _document(session: ProjectSession, name: str = "", *, pinned: bool = False) -> DocumentState:
    """The named document, or the one on screen, or a 404 that says why.

    Every route that once meant "the main document" goes through here. A
    project with no document yet is a real state now, a folder before its
    template is loaded, and the honest answer to a request about its PDF is
    that there is nothing to typeset rather than a 500.
    """
    if pinned and name:
        state = session.documents.get(name)
        if state is None or not state.paths.main.is_file():
            raise HTTPException(404, "This document is no longer being previewed.")
        return state
    try:
        return session.document_for(name or None)
    except LookupError as error:
        raise HTTPException(404, str(error))


def _safe_rel(session: ProjectSession, relative: str) -> tuple[Path, str]:
    """The resolved path, and the canonical name the history files it under.

    `slug_for` hashes the exact string it is handed, so `./main.tex` and
    `main.tex` are two different files as far as a version log is concerned
    and only one of them is ever real.  Everything that *writes* history goes
    through `Project.relative` first.  The routes that read it, name it,
    clear it and rename it did not: they called `_safe` for the fence, threw
    away the path it resolved, and passed the raw query string on.

    So asking for the history of `./main.tex` returned an empty list with a
    200, clearing it reported that nothing had been cleared, and -- the one
    that cost something -- renaming through a dotted path moved the file on
    disk, left its entire past filed under a name nothing would ever look up
    again, and answered `{"ok": true}`.
    """
    target = _safe(session, relative)
    try:
        return target, session.project.relative(target)
    except (OSError, ValueError):
        raise HTTPException(400, "bad path")


# ---------------------------------------------------------------------------
# Projects


def _share_cards() -> dict[str, dict]:
    """The shares this install is in, by project path, from the cards.

    Read from the state directory rather than from inside each project,
    which is the point of the cards: a project whose folder is gone still
    has one, and the row for it can say it was shared and offer a way
    back in.  A card names a share this install was removed from when its
    own member record carries a tombstone.
    """
    cards: dict[str, dict] = {}
    home = shares_home()
    try:
        entries = list(home.iterdir())
    except OSError:
        return cards
    me = ""
    for entry in entries:
        if entry.suffix != ".json" or not WELL_FORMED_SHARE_ID.fullmatch(entry.stem):
            continue
        try:
            card = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(card, dict) or card.get("share_id") != entry.stem:
            continue
        path = str(card.get("path") or "")
        if not path:
            continue
        if not me:
            try:
                me = collab_identity.peer_id()
            except Exception:
                me = ""
        members = card.get("members") or {}
        if not isinstance(members, dict):
            members = {}
        mine = members.get(me)
        cards[path] = {
            "shareId": entry.stem,
            "removed": bool(isinstance(mine, dict) and mine.get("removed_at")),
            # The others still in the share, for the row's "shared with two
            # people": everyone on the card but this install and anyone
            # with a tombstone.
            "people": sum(
                1 for peer, record in members.items()
                if peer != me and isinstance(record, dict) and not record.get("removed_at")
            ),
        }
    return cards


@app.get("/api/projects")
async def list_projects(request: Request):
    projects = REGISTRY.list()
    cards = _share_cards()
    for entry in projects:
        card = cards.get(str(entry.get("path") or ""))
        entry["shared"] = card is not None
        entry["shareId"] = card["shareId"] if card else ""
        entry["removed"] = bool(card and card["removed"])
        entry["people"] = card["people"] if card else 0
    principal = current_principal(request)
    if principal is not None:
        projects = get_context().projects.filter_and_enrich_projects(principal, projects)
    visible_ids = {str(p.get("id") or "") for p in projects}
    return {
        "projects": projects,
        "open": [pid for pid in SESSIONS if pid in visible_ids],
        "watched": [pid for pid, s in SESSIONS.items() if s.events.watchers and pid in visible_ids],
        "home": str(Path.home()) if (principal is None or principal.is_admin) else "",
    }


@app.post("/api/projects")
async def add_project(request: Request, path: str = Body(..., embed=True)):
    try:
        project = REGISTRY.add(path)
    except FileNotFoundError:
        raise HTTPException(400, f"no such directory: {path}")
    principal = current_principal(request)
    owner_id = principal.id if (principal and principal.is_user) else None
    get_context().projects.register_project(
        project.id, project.config.name or project.root.name, project.root,
        owner_id=owner_id, source_kind="local",
    )
    return project.as_dict()


# A new project is empty on purpose.  Templates are not guesses NextTex
# should make: a journal class, a university handbook and a lab report have
# nothing in common, and the way to get one is to upload the real document
# and let the agent read it.
BLANK_DOCUMENT = """\\documentclass[12pt]{article}

\\begin{document}

\\end{document}
"""


@app.post("/api/projects/create")
async def create_project(
    request: Request,
    path: str = Body(""),
    name: str = Body(""),
    template: str = Body("basic"),
):
    """An empty folder with a blank document in it, ready for a template."""
    principal = current_principal(request)
    is_regular_member = bool(principal and principal.is_user and not principal.is_admin)
    if is_regular_member and path.strip():
        raise HTTPException(403, "Only administrators can create projects at custom server paths.")
    managed = not path.strip()
    if managed:
        title = name.strip()
        if not title or title in {".", ".."} or "/" in title or "\\" in title or title.startswith("."):
            raise HTTPException(400, "Enter a project name without a directory separator.")
        if principal and principal.is_user:
            root = unique_managed_dir(webbuild.managed_root(), title)
        else:
            root = webbuild.managed_root() / title
    else:
        root = Path(path).expanduser()
    if not root.is_absolute():
        root = Path.home() / root
    if not managed and root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise HTTPException(400, f"{root} already has files in it")
    try:
        root.mkdir(parents=True, exist_ok=not managed)
    except FileExistsError:
        raise HTTPException(409, "A project folder with that name already exists.")
    except OSError as error:
        raise HTTPException(400, f"could not make that folder: {error}")

    if template_scaffolds(template):
        (root / "main.tex").write_text(BLANK_DOCUMENT, encoding="utf-8")
        (root / "references.bib").write_text("", encoding="utf-8")
        (root / "figures").mkdir(exist_ok=True)
    title = name.strip() or root.name
    ProjectConfig(name=title, build_dir="build").save(root)
    project = REGISTRY.add(root)
    owner_id = principal.id if (principal and principal.is_user) else None
    get_context().projects.register_project(
        project.id, title, project.root,
        owner_id=owner_id, source_kind="managed" if managed else "local",
    )
    _restart_watch()
    return {**project.as_dict(), "myRole": "owner"}


@app.post("/api/projects/arrive")
async def arrive_project(
    request: Request,
    path: str = Form(""),
    source: str = Form(""),
    file: UploadFile | None = File(None),
):
    """A project from somewhere else, into a new folder: zip, arXiv id or git URL."""
    principal = current_principal(request)
    is_regular_member = bool(principal and principal.is_user and not principal.is_admin)
    typed = source.strip()
    if file is not None and (file.filename or "").strip():
        way = "zip"
    elif arrive.arxiv_id(typed):
        way = "arxiv"
    elif arrive.is_git_url(typed):
        way = "git"
    else:
        raise HTTPException(400, "Type an arXiv id or a git URL, or choose a zip.")
    if is_regular_member:
        base_name = Path(path.strip()).name if path.strip() else ""
        if not base_name or base_name in (".", ".."):
            base_name = (
                Path(file.filename).stem if (way == "zip" and file and file.filename)
                else (arrive.arxiv_id(typed) or Path(typed.rstrip("/")).stem or "imported-project")
            )
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", base_name).strip(".-") or "imported-project"
        root = unique_managed_dir(webbuild.managed_root(), safe_name)
        root.mkdir(parents=True, exist_ok=False)
    else:
        if not path.strip():
            raise HTTPException(400, "Enter a destination folder.")
        try:
            root = arrive.empty_folder(path)
        except arrive.ArriveError as error:
            raise HTTPException(400, str(error))

    def bring() -> arrive.Unpacked:
        if way == "zip":
            data = file.file.read(MAX_UPLOAD_BYTES + 1)
            if len(data) > MAX_UPLOAD_BYTES:
                raise arrive.ArriveError("the zip is over 256 MB")
            try:
                return arrive.unpack_zip(data, root)
            except zipfile.BadZipFile:
                raise arrive.ArriveError("that is not a zip file")
        if way == "arxiv":
            identifier = arrive.arxiv_id(typed) or ""
            return arrive.unpack_arxiv(arrive.fetch_arxiv(identifier), identifier, root)
        gitrepo.clone(typed, root)
        return arrive.Unpacked()

    try:
        unpacked = await asyncio.to_thread(bring)
    except (arrive.ArriveError, gitrepo.GitError) as error:
        await asyncio.to_thread(arrive.discard, root)
        raise HTTPException(400, str(error))
    except Exception:
        await asyncio.to_thread(arrive.discard, root)
        raise
    project = REGISTRY.add(root)
    owner_id = principal.id if (principal and principal.is_user) else None
    get_context().projects.register_project(
        project.id, project.config.name or project.root.name, project.root,
        owner_id=owner_id, source_kind="managed" if is_regular_member else "local",
    )
    _restart_watch()
    return {**project.as_dict(), "skipped": unpacked.skipped, "way": way, "myRole": "owner"}


@app.delete("/api/projects/{project_id}")
async def forget_project(project_id: str):
    """Take a project out of the list. The files are not touched."""
    session = SESSIONS.get(project_id)
    project = session.project if session else REGISTRY.find(project_id)
    if session:
        await _close_session(project_id, session)
        _restart_watch()
    root = project.root if project else REGISTRY.path_for(project_id)
    if root is None:
        raise HTTPException(404, "unknown project")
    await SSH_PROJECTS.forget(project_id)
    REGISTRY.remove(root)
    get_context().projects.delete_project(project_id)
    return {"ok": True}


@app.post("/api/projects/{project_id}/duplicate")
async def duplicate_project(request: Request, project_id: str):
    """A copy of the project's folder beside it, registered, to start the
    next one from: a writer who keeps a project per job application copied
    the folder by hand to begin the next letter from the last (Q-047).

    The copy is named "<name> copy", or "<name> copy (2)" when that is
    taken, by the rule the tree's duplicate uses. It is the writer's work
    and nothing else: the build folder, `.git`, `.nexttex` with its history
    and comments, links and NextTex's own files stay behind, as the Files
    drawer's folder copy leaves them, and `nexttex.toml` goes with it."""
    root = REGISTRY.path_for(project_id)
    if root is None:
        raise HTTPException(404, "unknown project")
    if not root.is_dir():
        raise HTTPException(400, "the project's folder is not there to copy")
    session = SESSIONS.get(project_id)
    if session:
        # What is typed trails the disk by the debounce.
        session.collab.flush()
    target = unique_name(root.parent / f"{root.name} copy", directory=True)
    inner = _copy_tree_skips()

    def skip(directory: str, names: list[str]) -> set[str]:
        left = inner(directory, names)
        if Path(directory) == root:
            left |= {name for name in names if name == "build"}
        return left

    try:
        await asyncio.to_thread(shutil.copytree, root, target, ignore=skip, symlinks=False)
    except OSError as error:
        shutil.rmtree(target, ignore_errors=True)
        raise HTTPException(400, f"could not copy the project: {error}")
    copied = REGISTRY.add(str(target))
    principal = current_principal(request)
    owner_id = principal.id if (principal and principal.is_user) else None
    get_context().projects.register_project(
        copied.id, copied.config.name or copied.root.name, copied.root,
        owner_id=owner_id, source_kind="managed",
    )
    return copied.as_dict()


@app.post("/api/projects/{project_id}/state")
async def set_project_state(project_id: str, state: str = Body(..., embed=True)):
    """Archive a project, put it in the trash, or make it active again.

    Both are reversible and neither touches the folder, so neither asks
    first.  Trashing closes a live session the way forgetting does: the
    project is on its way out, and a window still holding it would go on
    listing it as open.  Opening a project from either state makes it
    active again, which the open route does.
    """
    if state not in PROJECT_STATES:
        raise HTTPException(400, f"not a project state: {state}")
    root = REGISTRY.path_for(project_id)
    if root is None:
        raise HTTPException(404, "unknown project")
    if state == "trashed":
        session = SESSIONS.get(project_id)
        if session:
            await _close_session(project_id, session)
            _restart_watch()
    REGISTRY.set_state(root, state)
    get_context().projects.update_project_meta(project_id, state=state)
    return {"ok": True, "state": state}


PROJECT_NAME_LIMIT = 80


@app.post("/api/projects/{project_id}/name")
async def rename_project(project_id: str, name: str = Body(..., embed=True)):
    """Rename a project: the name the projects screen and the window show.

    The name is the project's own, the `name` in its `nexttex.toml`, so it
    travels with the folder; the registry keeps a copy for the list, which
    is read without opening every project.  The folder keeps its name, so
    nothing outside NextTex moves.  A missing folder has no file to write
    the name into and is refused.  Whitespace runs, line breaks included,
    become one space; an empty name and one past the limit are refused
    rather than cut, since the field says what it will keep.
    """
    root = REGISTRY.path_for(project_id)
    if root is None:
        raise HTTPException(404, "unknown project")
    if not root.is_dir():
        raise HTTPException(409, "the project's folder is missing")
    clean = " ".join(name.split())
    if not clean:
        raise HTTPException(400, "a project needs a name")
    if len(clean) > PROJECT_NAME_LIMIT:
        raise HTTPException(400, f"a project's name is at most {PROJECT_NAME_LIMIT} characters")
    session = SESSIONS.get(project_id)
    config = session.project.config if session else await asyncio.to_thread(ProjectConfig.load, root)
    config.name = clean
    try:
        await asyncio.to_thread(config.save, root)
    except OSError as error:
        raise HTTPException(500, f"could not save the project's name: {error}")
    REGISTRY.rename(root, clean)
    get_context().projects.update_project_meta(project_id, name=clean)
    if session:
        await session.events.publish({"type": "project_changed", **_project_settings(session)})
    return {"ok": True, "name": clean}


@app.post("/api/projects/{project_id}/relocate")
async def relocate_project(project_id: str, path: str = Body(..., embed=True)):
    """Say where a project's folder went.

    Moving a folder outside NextTex leaves an entry pointing at nothing, and
    the only alternative to this was to remove the entry and add the new
    path -- which works, but loses the place in the list and reads like
    throwing the project away to get it back.

    A project is identified by where it is, so repointing one gives it a new
    id: this is a removal and an addition, done together and keeping the
    entry's position. Any session on the old id is closed, because the root
    it was built around is gone.
    """
    old_root = REGISTRY.path_for(project_id)
    if old_root is None:
        raise HTTPException(404, "unknown project")
    if sshpaths.container(old_root):
        raise HTTPException(400, "Select the new remote directory from the SSH project browser.")

    root = Path(path).expanduser()
    if not root.is_absolute():
        root = Path.home() / root
    root = root.resolve()
    if not root.is_dir():
        raise HTTPException(400, f"no such directory: {root}")

    # Pointing one project at another's folder would leave two entries
    # sharing an id, and the second would shadow the first everywhere.
    other = REGISTRY.path_for(id_for(root))
    if other is not None and other.resolve() != old_root.resolve():
        raise HTTPException(409, f"another project is already at {root}")

    session = SESSIONS.get(project_id)
    if session:
        await _close_session(project_id, session)

    try:
        project = REGISTRY.relocate(old_root, root)
    except (FileNotFoundError, OSError) as error:
        raise HTTPException(400, f"could not open {root}: {error}")
    relocated = get_context().projects.relocate_project(
        project_id,
        project.id,
        root,
        name=project.config.name or root.name,
    )
    if relocated is None:
        get_context().projects.register_project(
            project.id, project.config.name or root.name, root, source_kind="local"
        )
    # A shared project is opened here and now, so its peers reconnect to
    # it at its new home without waiting for the next open or the next
    # server start. `.nexttex/` moved with the folder, and the document
    # logs in it are the sync state, so nothing needs reconciling.
    if (root / ".nexttex" / "collab" / "share.json").is_file():
        session_for(project.id)
    _restart_watch()
    return project.as_dict()


@app.post("/api/projects/{project_id}/open")
async def open_project(request: Request, project_id: str):
    """Open a project in a window, and hand back everything it needs.

    Other routes open a session on demand; this one is what the *user*
    means by opening a project, so it is the only place that marks the
    project as recently opened, and it marks it on every open.  It used
    to mark only an open that built the session, which was every open
    when the touch lived in the session's construction and stopped being
    so once sessions outlived the tab: a session stays for half an hour
    after its last request and for as long as a tab holds its stream, so
    a project opened twice in one sitting kept the time of the first, and
    the list sorted by last opened put it below projects opened since.
    """
    # Construction stays synchronous, and the docstring on `session_for` says
    # why: two requests arriving together must not build two sessions for one
    # project.  What was never necessary is doing the *filesystem* work on the
    # loop as well.  The bench measured it at 125 ms on a thesis, every open,
    # during which no other request could be served and no autosave, event
    # stream or collaborator socket could make progress.
    session = session_for(project_id)
    REGISTRY.touch(session.project.root)
    # Opening is the one rule and the way back: an archived project that
    # turns out to be live, or one fished out of the trash, is active
    # again the moment it is opened.  Written only when the state moves.
    REGISTRY.set_state(session.project.root, "active")
    get_context().projects.update_project_meta(project_id, state="active")

    def gather() -> dict:
        # None of this touches a CRDT object, which is what makes it safe to
        # move: the constraint recorded in `docs/architecture.md` is about
        # pycrdt documents and the thread that built them, and these are a
        # directory walk, a transcript read and a dependency scan.
        return {
            "tree": session.project.tree(),
            "context": [d.as_dict() for d in session.context.documents()],
            "transcript": session.transcript.items(),
            # So a window reloaded mid-turn reads the transcript's open end
            # as a turn still going rather than one a restart cut off.
            "agentBusy": bool(session.agent.busy),
            # Which documents are previewed, which others could be, and who
            # reads what -- in the same payload rather than a second round
            # trip, because the preview strip is drawn on the first frame.
            **session.documents_payload(),
        }

    principal = current_principal(request)
    ctx = get_context()
    my_role = "owner"
    if principal is not None and principal.is_user:
        found_role = ctx.projects.role_for(project_id, principal.id)
        if found_role is not None:
            my_role = found_role
        elif not principal.is_admin:
            my_role = "viewer"
    gathered = await asyncio.to_thread(gather)
    if principal is not None and principal.is_user:
        pref = ctx.auth.get_preference(principal.id, f"project:{project_id}", "previews")
        if isinstance(pref, dict):
            available = set(gathered.get("previews") or [])
            wanted_visible = str(pref.get("visible") or "")
            if wanted_visible and wanted_visible in available:
                gathered["visible"] = wanted_visible
    return {
        **session.project.as_dict(),
        "shellEscape": session.shell_escape_state(),
        "myRole": my_role,
        "canEdit": principal is None or principal.is_admin or my_role in ("owner", "editor"),
        **gathered,
    }


@app.get("/api/projects/{project_id}/tree")
async def project_tree(project_id: str):
    # In a thread: a project with a few thousand data files takes tens of
    # milliseconds to walk, and the browser asks after every change to the
    # project's shape.
    return await asyncio.to_thread(session_for(project_id).project.tree)


# ---------------------------------------------------------------------------
# Files
#
# What one request may put into a project, and what the editor will open.
# There was no limit of any kind on either.
#
# The numbers are meant to sit well past anything a document needs and well
# short of anything that hurts.  A high resolution figure is a few megabytes
# and a scanned hundred page appendix is tens of them, so a quarter of a
# gigabyte for one file is generous.  A `.tex` file is kilobytes, and the
# editor is unusable long before ten megabytes of it: refusing to open one
# that large is kinder than freezing the browser that asked.

MAX_UPLOAD_BYTES = 256 * 1024 * 1024
# The same number the length gate uses, deliberately: one drop of files is
# the largest thing anybody sends this server, so the two limits are the one
# limit seen from either end of the request.
MAX_UPLOAD_TOTAL = MAX_BODY_BYTES
MAX_UPLOAD_FILES = 200
MAX_TEXT_BYTES = 10 * 1024 * 1024
#: The tail of a latexmk log, for the drawer. A run with a package looping
#: writes tens of megabytes and the interesting part is always the end.
MAX_LOG_BYTES = 2 * 1024 * 1024


def _size(count: int) -> str:
    """A size a person reads, for a message a person is shown."""
    if count >= 1 << 20:
        return f"{count / (1 << 20):.0f} MB"
    if count >= 1 << 10:
        return f"{count / (1 << 10):.0f} kB"
    return f"{count} bytes"


@app.get("/api/projects/{project_id}/file")
async def read_file(project_id: str, path: str):
    session = session_for(project_id)
    target = _safe(session, path)
    if not target.is_file():
        raise HTTPException(404, "no such file")
    stat = target.stat()
    if stat.st_size > MAX_TEXT_BYTES:
        # Read and encoded on the event loop, so a big enough file does not
        # merely fail slowly: it stalls every other browser on the install
        # while it is read, and then again while it is turned into JSON.
        raise HTTPException(
            413,
            f"That file is {_size(stat.st_size)}, and the editor opens files "
            f"up to {_size(MAX_TEXT_BYTES)}.",
        )
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Said plainly, because the tree calls a file text from its first
        # eight kilobytes: an old program's output with one Latin-1 letter
        # further down is the case that reaches here.
        raise HTTPException(
            415, "That file is not UTF-8 text, so the editor cannot open it."
        )
    return {
        "path": path, "text": text,
        "mtime": stat.st_mtime, "size": stat.st_size,
        "tag": _tag(text),
    }



async def _save_text(session: ProjectSession, target: Path, text: str, *,
                     source: str = "", why: str = "",
                     principal: Principal | None = None) -> str | None:
    """Write one file, record a version of it, and fold it into the share."""
    previous = await asyncio.to_thread(read_text, target)
    try:
        await asyncio.to_thread(write_atomically, target, text)
    except NotAFile as error:
        raise HTTPException(400, str(error))
    except OSError as error:
        raise HTTPException(500, f"could not save: {error}")
    session.mark_written(target)
    peer = None
    who = None
    by = "you"
    agent = None
    if principal is not None and principal.is_user:
        peer = principal.id
        who = principal.display_name
        if not source:
            source = f"user:{principal.id}"
    elif principal is not None and principal.is_agent:
        by = "claude"
        peer = principal.id
        who = principal.display_name
        agent = principal.display_name
        if not source:
            source = f"agent:{principal.id}"
    await asyncio.to_thread(
        session.record_version, target, text,
        by=by, previous=previous, source=source, why=why,
        peer=peer, who=who, agent=agent,
    )
    # And into the shared document, so anybody with this file open sees it
    # arrive rather than finding out at their next reload.
    _ingest(session, target, text)
    await asyncio.to_thread(session.note_edit, target, text, previous)
    return previous


@app.put("/api/projects/{project_id}/file")
async def write_file(
    request: Request,
    project_id: str,
    path: str = Body(...),
    text: str = Body(...),
    compile: bool = Body(True),
    base: str = Body(""),
    origin: str = Body(""),
    create: bool = Body(False),
):
    """Save one file.

    Not the editor's path any more -- the editor writes into the shared
    document and the server projects that onto disk.  This is what everything
    *else* uses: an upload, a template, a script, a test.

    `base` used to carry the tag the browser last agreed with, and a save
    whose tag had moved on was refused.  That machinery existed because this
    route was whole-file last-writer-wins with nothing watching, and it is
    gone: the text is folded into the shared document instead, so a
    concurrent edit merges rather than being turned away.  The parameter is
    still accepted and ignored, so an older caller does not fail.

    `origin` names the tab that saved, so the broadcast below can tell every
    *other* tab without the saving tab hearing its own echo.
    """
    session = session_for(project_id)
    target = _safe(session, path)
    # The same ceiling the read has, at the same place in the request.
    # There was none at all: `text: str` with no length, written, hashed,
    # compressed into a version and scanned three times, all on the loop.
    # A 40 MB body measured at 1.61 seconds during which nothing else on
    # this install was answered, against a 9 to 11 millisecond baseline,
    # and the file it wrote could not then be opened by the editor.
    size = len(text.encode("utf-8"))
    if size > MAX_TEXT_BYTES:
        raise HTTPException(
            413,
            f"That is {_size(size)}, and the editor opens files up to "
            f"{_size(MAX_TEXT_BYTES)}, so it was not written.",
        )
    if not target.exists() and not create:
        # A save must not bring a file back.  Renaming or deleting one that
        # was open left the tab pointing at the old name, and this route's
        # mkdir-and-write then recreated it -- so the writer went on editing
        # an orphan nothing includes.
        raise HTTPException(404, "no such file")
    previous = await _save_text(
        session, target, text, source=origin, principal=current_principal(request)
    )
    created = previous is None
    if compile:
        session.schedule_compile()
    tag = _tag(text)
    if previous != text:
        await session.events.publish({
            "type": "files_changed", "paths": [path], "origin": origin,
            # An ordinary save changes no names, so the other tabs need to
            # reload this file and nothing else.  Without this every
            # keystroke burst in one window cost every other one a full
            # tree request.  Creating a file is the exception: the name is
            # new, and a tree that does not show it leaves the writer with
            # a file they cannot reach until they reload the page.
            "structural": created,
        })
    return {"ok": True, "tag": tag, "mtime": target.stat().st_mtime}


def _project_texts(session: ProjectSession) -> dict[str, str]:
    """Every text file in the project, by relative path, newest first.

    Two sources, and the order matters. Disk is the whole project and is
    behind by the projection debounce; the open documents are only the
    files somebody has in front of them and are exactly up to date. The
    open ones win, so a search finds the sentence typed a moment ago
    rather than reporting that it is not there.

    The disk half is a walk and a read per file and belongs off the loop;
    the document half touches pycrdt and cannot leave it. So the caller
    gathers the documents first, on the loop, and hands them in.
    """
    texts: dict[str, str] = {}
    project = session.project
    for path in walk_project(project.root, build_dir=project.build_dir):
        if kind_of_file(path) != "text" or is_ours(path.name):
            continue
        try:
            if path.stat().st_size > MAX_TEXT_BYTES:
                continue
        except OSError:
            continue
        try:
            relative = project.relative(path)
        except ValueError:
            # A symlink to a file outside the project. `Project.resolve`
            # refuses to open one, so a search hit or a lint mark in it
            # would name a file the editor cannot show; and naming it here
            # raised, which took the lint, headings and search routes down
            # with a 500 for every project holding such a link.
            continue
        body = read_text(path)
        if body is not None:
            texts[relative] = body
    return texts


@app.get("/api/projects/{project_id}/search")
async def search_project(
    project_id: str, q: str = "", regex: bool = False, case: bool = False
):
    """Every place a string appears in the project.

    The editor has always had find and replace inside one file and nothing
    at all across the project, so renaming a label meant opening every
    chapter and pressing Ctrl-F in each of them.

    The matching happens in a thread, and a pattern is held to
    `search.TIME_LIMIT` by a matcher that lets go of the interpreter lock,
    because a pattern that backtracks exponentially once stopped the whole
    install from inside its thread.
    """
    session = session_for(project_id)
    try:
        pattern = search.compile_pattern(q, regex=regex, case=case)
    except search.SearchError as error:
        raise HTTPException(400, str(error))
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    try:
        hits, capped = await asyncio.to_thread(search.find, texts, pattern)
    except search.SearchError as error:
        raise HTTPException(400, str(error))
    return {
        "hits": [hit.as_dict() for hit in hits],
        "capped": capped,
        "files": len({hit.path for hit in hits}),
        "searched": len(texts),
    }


@app.post("/api/projects/{project_id}/search/replace")
async def replace_in_project(
    project_id: str,
    q: str = Body(...),
    to: str = Body("", alias="with"),
    regex: bool = Body(False),
    case: bool = Body(False),
    paths: list[str] | None = Body(None),
    origin: str = Body(""),
):
    """Replace every match, through the ordinary save path.

    Every file that changes gets a version in its history, because that is
    the undo: a replace across a thesis is the one edit nobody can take
    back by pressing Mod-Z, and the confirmation in front of it says so.

    `with` is the field name on the wire, because that is what it is
    called on screen, and it is a keyword in Python.
    """
    session = session_for(project_id)
    try:
        pattern = search.compile_pattern(q, regex=regex, case=case)
    except search.SearchError as error:
        raise HTTPException(400, str(error))
    wanted = set(paths) if paths else None
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})

    def every_replacement() -> dict[str, tuple[str, int]]:
        # All of them before any is saved, under one time limit, so a
        # pattern that runs out of time, or a replacement that does not fit
        # the pattern, leaves every file as it was.
        deadline = time.monotonic() + search.TIME_LIMIT
        return {
            relative: search.replace(
                before, pattern, to, regex=regex, deadline=deadline,
            )
            for relative, before in texts.items()
            if wanted is None or relative in wanted
        }

    try:
        replacements = await asyncio.to_thread(every_replacement)
    except search.SearchError as error:
        raise HTTPException(400, str(error))

    # One stamp for every version this replace records, so the History
    # drawer shows it as one row with its files under it (Q-025).
    stamp = f"{history_replace}{secrets.token_hex(6)}"
    def short(text: str) -> str:
        return text if len(text) <= 40 else text[:39] + "…"

    # The timeline adds "in N files" from the versions recorded, so a file
    # this replace could not save is not counted in it.
    why = f"Replaced {short(q)} with {short(to)}"
    changed: list[str] = []
    failed: list[dict] = []
    replaced = 0
    for relative, (after, count) in replacements.items():
        if not count or after == texts[relative]:
            continue
        # One file that cannot be saved, renamed a moment before or
        # refused, no longer ends the replace with a bare error and no word
        # about the files already changed (Q-025): it is named, and the
        # rest go on.
        try:
            await _save_text(session, _safe(session, relative), after,
                             source=stamp, why=why)
        except HTTPException as error:
            # A refusal says why in words already; a disk that said no
            # gives an errno, which is not a sentence for a notice.
            reason = (str(error.detail) if error.status_code < 500
                      else "it could not be written")
            failed.append({"path": relative, "reason": reason})
            continue
        changed.append(relative)
        replaced += count

    if changed:
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": changed, "origin": origin,
            "structural": False,
        })
    return {"files": len(changed), "replaced": replaced, "paths": changed, "failed": failed}


@app.get("/api/projects/{project_id}/references")
async def references_to(project_id: str, kind: str, name: str):
    """Every use of a label, a citation key or a macro, by the syntax.

    The same texts the project search reads, the open documents first;
    each hit says whether it sits in a comment, which the rename leaves
    alone unless asked.
    """
    session = session_for(project_id)
    if not rename.valid(kind, name):
        raise HTTPException(400, "not a label, a citation key, a macro name or a file")
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    hits = await asyncio.to_thread(rename.references_to, texts, kind, name)
    return {
        "kind": kind, "name": name,
        "hits": [hit.as_dict() for hit in hits],
        "commented": sum(1 for hit in hits if hit.commented),
    }


@app.post("/api/projects/{project_id}/rename")
async def rename_everywhere(
    project_id: str,
    kind: str = Body(...),
    name: str = Body(...),
    to: str = Body(...),
    comments: bool = Body(False),
    origin: str = Body(""),
):
    """Rename a label, a citation key or a macro in every file, through
    the ordinary save path, so every changed file gets a version and the
    shared document is folded.  `fig:a` leaves `fig:ab` alone, and a hit
    in a comment is rewritten only when `comments` is set."""
    session = session_for(project_id)
    if not rename.valid(kind, name) or not rename.valid(kind, to):
        raise HTTPException(400, "not a label, a citation key, a macro name or a file")
    if name == to:
        return {"files": 0, "paths": []}
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    changed = await asyncio.to_thread(rename.rename, texts, kind, name, to, comments=comments)
    for relative, after in changed.items():
        await _save_text(session, _safe(session, relative), after, source=origin)
    if changed:
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": list(changed), "origin": origin,
            "structural": False,
        })
    return {"files": len(changed), "paths": list(changed)}


@app.post("/api/projects/{project_id}/bib/fix")
async def fix_bibliography(
    project_id: str,
    path: str = Body(...),
    kind: str = Body(...),
    key: str = Body(""),
    origin: str = Body(""),
):
    """A `.bib` row's mechanical repair: `bibfix.repair` over the project's
    texts, the open ones winning, each changed file written through the
    ordinary save so it is a version in History. 409 when the row's repair
    no longer applies, as when two windows press it at once."""
    session = session_for(project_id)
    target = _safe(session, path)
    if target.suffix.lower() != ".bib":
        raise HTTPException(400, "a bibliography repair is for a .bib file")
    if kind not in bibfix.FIX_KINDS:
        raise HTTPException(400, f"no repair for {kind!r}")
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({name: body for name, body in live.items() if name in texts})
    relative = session.project.relative(target)
    try:
        changed = await asyncio.to_thread(bibfix.repair, texts, relative, kind, key)
    except bibfix.NotApplicable as error:
        raise HTTPException(409, str(error))
    changed = {name: body for name, body in changed.items() if texts.get(name) != body}
    for name, after in changed.items():
        await _save_text(session, _safe(session, name), after, source=origin)
    if changed:
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": list(changed), "origin": origin,
            "structural": False,
        })
    return {"files": len(changed), "paths": list(changed)}


@app.post("/api/projects/{project_id}/flush")
async def flush_documents(project_id: str):
    """Write every shared document out now, rather than on its debounce.

    This replaces the beacon a closing tab used to send.  That existed
    because the browser held the only copy of the last quarter second of
    typing; it does not any more -- the server has every keystroke as it is
    made -- so the last-gasp save has nothing left to rescue.

    What is still worth having is a way to say "now": the projection waits
    a moment to coalesce a burst, and a manual build clicked inside that
    window would otherwise typeset the previous text and look like the
    button had not worked.
    """
    session = session_for(project_id)
    session.collab.flush()
    return {"ok": True}


@app.post("/api/projects/{project_id}/file/new")
async def create_entry(
    project_id: str, path: str = Body(...), directory: bool = Body(False)
):
    session = session_for(project_id)
    target = _safe(session, path)
    if target.exists():
        raise HTTPException(409, "already exists")
    if directory:
        target.mkdir(parents=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        # Into the shared document now, not when the watcher gets round to
        # it.  The browser opens the file it just made the moment this
        # answers, and waits eight seconds for the manifest to name it; on
        # a busy machine the watcher's poll, its debounce and the socket
        # round trip were exceeding that, and the writer was handed their
        # new file read-only with a toast telling them to reload.  The
        # watcher's own ingest, when it comes, diffs and finds nothing.
        relative = session.relative_or_none(str(target))
        if relative:
            session.collab.ingest(relative, "", by="create")
    return {"ok": True}


@app.post("/api/projects/{project_id}/file/rename")
async def rename_entry(project_id: str, path: str = Body(...), to: str = Body(...)):
    session = session_for(project_id)
    source, path = _safe_rel(session, path)
    target, to = _safe_rel(session, to)
    if not source.exists():
        raise HTTPException(404, "no such file")
    if target.exists():
        raise HTTPException(409, "a file of that name already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Announced before the file moves, so a pass over the strip that runs
    # while this route awaits reads the old name as moving, not gone.
    session.moving[path] = to
    try:
        source.rename(target)
    except OSError as error:
        session.moving.pop(path, None)
        raise HTTPException(400, f"could not rename: {error}")
    # The shared document first, or the manifest goes on naming the old
    # path: the watcher then sees one file vanish and another appear,
    # trashes the first and adopts the second, and every browser editing
    # it carries on looking normal while nothing it types reaches disk
    # again.  And before the history, whose key is the record's id: asked
    # about the new name while the record still carried the old one, it
    # would adopt the renamed file as a new record and file the past under
    # a second id.
    session.collab.rename(path, to)
    session.history.note_move(path, to)
    # The strip before the tabs.  A previewed document that moves is
    # re-registered under its new name and `previews_changed` carries the
    # mapping, and the browser moves its tabs and the strip in one store
    # write when it reads that event, so the effect that makes the page
    # follow the file never sees the two disagree.  Published first for
    # that reason: with the tabs moved first the effect asked the server
    # about the new name before the server had reconciled.
    try:
        await session.reconcile_documents(moved={path: to})
    finally:
        session.moving.pop(path, None)
    # A second tab has the file open under its old name, and the watcher
    # only tells it the tree changed -- not that this path became that one.
    # Every tab gets this, the originating one included, which is safe
    # because the remap is idempotent: after the first pass nothing matches
    # the old path any more.
    await session.events.publish({"type": "renamed", "from": path, "to": to})
    await session.events.publish(
        {"type": "files_changed", "paths": [to], "structural": True}
    )
    return {"ok": True}


def _copy_tree_skips():
    """What `shutil.copytree` leaves out of a folder's copy.

    Machinery rather than the writer's work: the ignored directories
    (`.git`, a virtual environment, `.nexttex`), NextTex's own files and
    the scratch suffixes a write in flight leaves.  The build directory
    needs no rule, since it sits in the root and the root is refused.  And
    every symlink, outright: a link copied as a link still points where it
    pointed, which may be outside the project, and the tree would list it
    as a file of the copy that the fence then refuses to open.
    """
    def skip(directory: str, names: list[str]) -> set[str]:
        here = Path(directory)
        left: set[str] = set()
        for name in names:
            path = here / name
            if path.is_symlink() or is_ours(name):
                left.add(name)
            elif name.endswith((".nexttex-tmp", ".part")):
                left.add(name)
            elif path.is_dir() and ignored_directory(path):
                left.add(name)
        return left

    return skip


@app.post("/api/projects/{project_id}/file/duplicate")
async def duplicate_entry(project_id: str, path: str = Body(..., embed=True)):
    """Copy a file, or a folder, beside itself.

    The name is chosen here rather than by the caller, for the reason
    `unique_name` exists at all: it is one rule in one place, and the
    interface quotes the answer back rather than guessing at it.

    A folder is copied off the loop, since a folder of figures is as many
    megabytes as it is, with links and machinery left out (see
    `_copy_tree_skips`), and each text file in the copy gets a first
    version saying where it came from, recorded in the same thread rather
    than on the loop forty times over.  The root itself is refused: a copy
    of the project inside the project would carry `.nexttex/` and the
    build directory into a child, and nothing good follows from that.
    """
    session = session_for(project_id)
    source, path = _safe_rel(session, path)
    if not source.exists():
        raise HTTPException(404, "no such file")
    if source == session.project.root:
        raise HTTPException(400, "the project itself cannot be duplicated")
    # Every keystroke goes into the shared document and the file on disk
    # trails it by the debounce, so a copy taken without this would be a copy
    # of the chapter as it was a moment ago rather than as it is -- and the
    # writer would have no way of telling which they had got.
    session.collab.flush()
    target = unique_name(source, "copy")
    if source.is_dir():
        def copy_tree() -> list[str]:
            shutil.copytree(
                source, target, symlinks=False, copy_function=shutil.copy2,
                ignore=_copy_tree_skips(),
            )
            copied: list[str] = []
            for copy in sorted(target.rglob("*")):
                if not copy.is_file():
                    continue
                relative = session.project.relative(copy)
                copied.append(relative)
                text = read_text(copy)
                if text is not None and kind_of_file(copy) == "text":
                    origin = source / copy.relative_to(target)
                    session.record_version(
                        copy, text, by="you", op="create",
                        why=f"copied from {session.project.relative(origin)}",
                    )
            return copied
        try:
            copied = await asyncio.to_thread(copy_tree)
        except OSError as error:
            shutil.rmtree(target, ignore_errors=True)
            raise HTTPException(400, f"could not duplicate: {error}")
        to = session.project.relative(target)
        await session.events.publish(
            {"type": "files_changed", "paths": copied or [to], "structural": True}
        )
        return {"ok": True, "path": to}
    try:
        # The bytes, not the text.  A figure that has been through a UTF-8
        # decode is not that figure any more.
        shutil.copy2(source, target)
    except OSError as error:
        raise HTTPException(400, f"could not duplicate: {error}")
    to = session.project.relative(target)
    # The watcher would find this on its own, eventually and in a batch.
    # Saying so here is what makes the copy appear in the same beat the menu
    # item was clicked in, for this tab and for everybody else's.
    await session.events.publish(
        {"type": "files_changed", "paths": [to], "structural": True}
    )
    return {"ok": True, "path": to}


@app.delete("/api/projects/{project_id}/file")
async def delete_file(project_id: str, path: str):
    """Move a file or folder to the trash. Nothing is destroyed here."""
    session = session_for(project_id)
    target = _safe(session, path)
    if target == session.project.root:
        raise HTTPException(400, "refusing to delete the project root")
    if not target.exists():
        raise HTTPException(404, "no such file")
    # A folder is walked twice and every text file's log rewritten, which
    # on the loop stopped the whole install while a figures folder moved
    # (Q-022); duplicating a folder already ran in a thread.
    entry = await asyncio.to_thread(session.trash.delete, target)
    # The shared manifest hears it now rather than from the watcher, so a
    # file made under the same name in the next moment is a new file with
    # a new id rather than the old record and the old past.
    for file in entry.files:
        session.collab.note_gone(file.path)
    # A previewed document, or a folder holding one, leaves the strip.
    await session.reconcile_documents(gone=[session.project.relative(target)])
    await session.events.publish({"type": "trash_changed"})
    # Structural: a name has gone from the tree, which every open tab has
    # to redraw, and the document re-scan behind `files_changed` has to
    # learn that a `.tex` nothing reads any more is not a candidate.  Until
    # this the tree learned of a deletion only from `trash_changed`, which
    # the trash panel reads and nothing else does, and the strip's `+`
    # offered a file that was in the trash until the watcher caught up.
    # `gone` is what closes the tabs: `renamed` moves a tab, and nothing
    # said a path had gone, so a deleted file's tab stayed on the strip
    # bound to a document the manifest had trashed.
    await session.events.publish(
        {"type": "files_changed", "paths": [path], "structural": True, "gone": [path]}
    )
    return {"ok": True, "entry": entry.as_dict()}


# ---------------------------------------------------------------------------
# Scripts, run from the source pane
#
# The agent's plot tool and the writer's Run button are the same run,
# through `ScriptRuns` on the session, which announces it on the event
# stream and keeps its result.  Every route takes the script's path and
# goes through the same fence every path does.


def _script(session: ProjectSession, relative: str) -> str:
    target, name = _safe_rel(session, relative)
    if target.suffix.lower() != ".py" or not target.is_file():
        raise HTTPException(400, "only a Python script in the project can be run")
    return name


@app.post("/api/projects/{project_id}/scripts/run")
async def run_script(project_id: str, path: str = Body(..., embed=True)):
    """Run a script and answer with what it printed, drew and wrote.

    The answer is the same shape the `script_done` event carries, so a
    window that asked and one that only listened hold the same thing.
    A run already in flight for this script is stopped first.
    """
    session = session_for(project_id)
    name = _script(session, path)
    try:
        return await session.scripts.run(name)
    except asyncio.CancelledError:
        # Superseded by a later run of the same script; that run answers
        # its own request, and this one is told what happened to it.
        return {"ok": False, "code": -1, "out": "", "err": "Stopped.",
                "stopped": True, "script": name, "figures": [], "saved": []}


@app.post("/api/projects/{project_id}/scripts/stop")
async def stop_script(project_id: str, path: str = Body(..., embed=True)):
    """End a run in flight.  200 whether or not one was, since the writer
    pressing Stop after the run has finished has what they wanted."""
    session = session_for(project_id)
    _target, name = _safe_rel(session, path)
    stopped = await session.scripts.stop(name)
    return {"ok": True, "stopped": stopped}


@app.get("/api/projects/{project_id}/scripts/last")
async def last_script_run(project_id: str, path: str):
    """What the script did the last time it ran here, for a pane that has
    just opened it; 404 when it never has."""
    session = session_for(project_id)
    _target, name = _safe_rel(session, path)
    last = session.scripts.last(name)
    if last is None:
        raise HTTPException(404, "this script has not been run here")
    return last


@app.get("/api/projects/{project_id}/scripts/figure")
async def script_figure(project_id: str, path: str, name: str):
    """One figure the last run drew, as the PNG the runner captured."""
    session = session_for(project_id)
    _target, relative = _safe_rel(session, path)
    figure = session.scripts.figure(relative, name)
    if figure is None:
        raise HTTPException(404, "no such figure")
    # Never cached: the next run writes the same name.
    return FileResponse(
        figure, media_type="image/png", headers={"Cache-Control": "no-store"},
    )


@app.get("/api/projects/{project_id}/tex/package")
async def tex_package_for(project_id: str, file: str):
    """Which package provides a file a build said was missing.

    Asked when the drawer's row opens, so the button can say "Install
    algorithm2e" before anything is pressed.  The answer comes from
    tlmgr's own file search, off the loop, and is remembered per file.
    """
    session_for(project_id)
    if not texpkg.MISSING_FILE.match(file or ""):
        raise HTTPException(400, "not a file a package could provide")
    return await texpkg.package_for_file(file)


@app.get("/api/tex/installing")
async def tex_installing():
    """Which package this computer is installing now, "" when none: a
    second project's Install waits for it, and says so while it does."""
    return {"package": texpkg.CURRENT}


@app.post("/api/projects/{project_id}/tex/install")
async def tex_install(
    project_id: str,
    package: str = Body("", embed=True),
    packages: list[str] = Body(default_factory=list, embed=True),
):
    """Install the package the drawer's row named, or a template's
    `packages` in one run, then build again.

    The row asks the writer first and says what this reaches: tlmgr
    downloads from a CTAN mirror and unpacks what it downloads.  Nothing
    about the project goes with the request.  A successful install is
    followed by a full build of every document, since the build the
    writer is looking at is the one that failed for want of the file;
    a template's list is followed by one even when it failed.
    """
    session = session_for(project_id)
    names = packages or [package]
    if len(names) > texpkg.MAX_AT_ONCE:
        raise HTTPException(400, f"at most {texpkg.MAX_AT_ONCE} packages at a time")
    for name in names:
        if not texpkg.PACKAGE.match(name or ""):
            raise HTTPException(400, f"{name!r} is not a package name")
    result = await texpkg.install(names)
    if result["ok"]:
        # A template that needed this package no longer does.
        venues.forget()
    if result["ok"] or packages:
        # A template's list builds either way: the template route left its
        # first build to this, so the drawer can say what is still missing.
        for state in list(session.documents.values()):
            spawn(
                session.compile(force_full=True, document=state.path, cause="install"),
                "the first build after a package was installed",
            )
    return result


@app.post("/api/projects/{project_id}/scripts/install")
async def install_for_script(project_id: str, name: str = Body(..., embed=True)):
    """Install the package a failed run said was missing.

    The pane asks the writer first and says what this reaches: pip
    downloads from PyPI and runs what it downloads, which is the same
    reason the agent's `install_package` is fenced.  Nothing about the
    project goes with the request.
    """
    session_for(project_id)
    result = await plots.install(name)
    if not result["ok"] and "not a package name" in (result.get("err") or ""):
        raise HTTPException(400, result["err"])
    return result


# ---------------------------------------------------------------------------
# The trash


@app.get("/api/projects/{project_id}/trash")
async def list_trash(project_id: str):
    session = session_for(project_id)
    return {"entries": [entry.as_dict() for entry in session.trash.entries()]}


@app.post("/api/projects/{project_id}/trash/{entry_id}/restore")
async def restore_trash(project_id: str, entry_id: str):
    session = session_for(project_id)
    try:
        result = await asyncio.to_thread(session.trash.restore, entry_id)
    except FileNotFoundError as error:
        raise HTTPException(404, str(error))
    await session.events.publish({"type": "trash_changed"})
    await session.events.publish({"type": "files_changed", "paths": result["restored"]})
    # Which build path a restore needs depends on what came back.  Without
    # this the scheduler reused whatever the last edit left set, so
    # restoring a .bib skipped the biber pass its citations needed.
    for was, relative, file_id in zip(result["was"], result["restored"], result["ids"]):
        restored = session.project.root / relative
        # A file coming back out of the trash is a file coming back into the
        # project: it has to reach the shared document, and its record has to
        # stop being marked trashed or nothing will ever write it again.
        #
        # Told what it *was* called as well as what it is called now.  Those
        # differ when the old name had been taken, and matching on the new
        # one alone found no trashed record at all.
        session.collab.untrash(was, relative, read_text(restored), file_id)
        session.note_edit(restored, read_text(restored), None)
    session.schedule_compile()
    # A document coming back comes back onto the strip.  A chapter does not
    # need to: its document was never taken off.  Read with the graph fresh,
    # because the restore has just changed who reads what.
    session.deps.invalidate()
    for relative in result["restored"]:
        if not relative.lower().endswith((".tex", ".ltx")):
            continue
        if session.deps.root_of(relative) != relative:
            continue
        try:
            state = await session.register_preview(relative)
        except (ValueError, OSError):
            continue
        spawn(session.compile(document=state.path, cause="restore"),
              "the first build of a restored document")
    return {"ok": True, **result}


@app.delete("/api/projects/{project_id}/trash/{entry_id}")
async def purge_trash(project_id: str, entry_id: str):
    """Delete one entry for good, along with the history of what it held."""
    session = session_for(project_id)
    if session.trash.find(entry_id) is None:
        raise HTTPException(404, "no such trash entry")
    # Off the loop: an `rmtree` over a deleted chapter's figures, then a
    # walk of the version ledger. Neither is anybody's keystroke.
    if not await asyncio.to_thread(session.trash.purge, entry_id):
        # The payload would not come off the disk. The entry stays where it
        # is, because it is the only way back to those files, and saying so
        # is the difference between "delete for good" being a promise and
        # being a claim.
        raise HTTPException(
            500,
            "That could not be deleted for good, so it has been left in the "
            "trash. Something else may have the file open.",
        )
    await asyncio.to_thread(session.history.collect)
    await session.events.publish({"type": "trash_changed"})
    return {"ok": True}


@app.delete("/api/projects/{project_id}/trash")
async def empty_trash(project_id: str):
    session = session_for(project_id)
    removed, kept = await asyncio.to_thread(session.trash.empty)
    await asyncio.to_thread(session.history.collect)
    await session.events.publish({"type": "trash_changed"})
    return {"ok": True, "removed": removed, "kept": kept}


# ---------------------------------------------------------------------------
# Version history



# --- comments -----------------------------------------------------------------

#: What a thread id looks like, so one off a URL is checked before it is used.
_THREAD_ID = re.compile(r"c[0-9a-f]{12}")


def _thread_id(thread_id: str) -> str:
    if not _THREAD_ID.fullmatch(thread_id or ""):
        raise HTTPException(404, "there is no such thread")
    return thread_id


def _comment_call(action):
    """Run a comment action, turning its refusal into a sentence."""
    from server.collab.comments import CommentError

    try:
        return action()
    except CommentError as error:
        raise HTTPException(400, str(error))


@functools.lru_cache(maxsize=1)
def _install_peer() -> str:
    from server.collab.identity import peer_id

    return peer_id()


def _comments(session: ProjectSession, principal: Principal | None = None):
    """A project's threads, stamped with the authenticated lab user/agent or install identity."""
    from server.collab.comments import Comments

    if principal is not None and (principal.is_user or principal.is_agent):
        return Comments(session.collab, lambda: {
            "name": principal.display_name or principal.email or "Unnamed",
            "peer": principal.id,
        })
    return Comments(session.collab, lambda: {
        "name": session._peer_name() or SETTINGS.display_name or "",
        "peer": _install_peer(),
    })


@app.get("/api/projects/{project_id}/comments")
async def comments_list(request: Request, project_id: str):
    """Every thread in the project, where each one is now."""
    session = session_for(project_id)
    return {"threads": _comments(session, current_principal(request)).listing()}


@app.post("/api/projects/{project_id}/comments")
async def comments_create(
    request: Request,
    project_id: str,
    path: str = Body(...),
    start: str = Body(...),
    end: str = Body(...),
    quote: str = Body(""),
    line: int = Body(1),
    body: str = Body(...),
    suggestion: str = Body(""),
):
    """A new thread on a range of one file, anchored by the browser that made
    it. The path goes through the same fence as every other route's.
    `suggestion` is the words it proposes in place of the quote (Q-046)."""
    session = session_for(project_id)
    _target, relative = _safe_rel(session, path)
    principal = current_principal(request)
    made = _comment_call(
        lambda: _comments(session, principal).create(relative, start, end, quote, line, body, suggestion)
    )
    return {"id": made}


@app.post("/api/projects/{project_id}/comments/{thread_id}/accept")
async def comments_accept(request: Request, project_id: str, thread_id: str):
    """Take a thread's suggestion: its words go in place of the text it was
    written on, through the ordinary save, so the change is a version like
    any edit and reaches everybody, and the thread is resolved as accepted.
    Refused when the text has changed since the suggestion was made."""
    session = session_for(project_id)
    principal = current_principal(request)
    comments = _comments(session, principal)
    relative, at, to, words = _comment_call(
        lambda: comments.suggested_change(_thread_id(thread_id))
    )
    target = _safe(session, relative)
    live = session.collab.open_texts().get(relative)
    current = live if live is not None else read_text(target)
    raw = current.encode("utf-8")
    after = (raw[:at] + words.encode("utf-8") + raw[to:]).decode("utf-8")
    await _save_text(session, target, after, why="Accepted a suggested change", principal=principal)
    _comment_call(lambda: comments.accepted(thread_id))
    session.schedule_compile()
    await session.events.publish({
        "type": "files_changed", "paths": [relative], "origin": "", "structural": False,
    })
    return {"ok": True, "path": relative}


@app.post("/api/projects/{project_id}/comments/{thread_id}/reply")
async def comments_reply(request: Request, project_id: str, thread_id: str, body: str = Body(..., embed=True)):
    session = session_for(project_id)
    principal = current_principal(request)
    _comment_call(
        lambda: _comments(session, principal).reply(
            _thread_id(thread_id), body, agent=bool(principal and principal.is_agent)
        )
    )
    return {"ok": True}


@app.post("/api/projects/{project_id}/comments/{thread_id}/resolve")
async def comments_resolve(request: Request, project_id: str, thread_id: str, resolved: bool = Body(..., embed=True)):
    session = session_for(project_id)
    principal = current_principal(request)
    _comment_call(lambda: _comments(session, principal).resolve(_thread_id(thread_id), resolved))
    return {"ok": True}


@app.delete("/api/projects/{project_id}/comments/{thread_id}")
async def comments_delete(request: Request, project_id: str, thread_id: str):
    session = session_for(project_id)
    principal = current_principal(request)
    comments = _comments(session, principal)
    if principal is not None and principal.is_user and not principal.is_admin:
        role = get_context().projects.role_for(project_id, principal.id)
        if role != "owner":
            threads = comments.listing()
            target_thread = next((t for t in threads if t.get("id") == thread_id), None)
            if target_thread is not None and not target_thread.get("mine"):
                raise HTTPException(403, "Only the thread author or a project owner can delete this comment.")
    _comment_call(lambda: comments.delete(_thread_id(thread_id)))
    return {"ok": True}

@app.get("/api/projects/{project_id}/history")
async def file_history(project_id: str, path: str):
    session = session_for(project_id)
    # The fence, and the name the history files this under.
    _, path = _safe_rel(session, path)
    # And which of them can actually be opened.  A collaborator's version
    # arrives as a line, and its contents come when somebody asks for them,
    # so the panel has to be able to tell "here" from "not here yet" -- and,
    # when nobody is connected, from "nobody left to ask".
    here = session.history.have(path)
    versions = []
    for version in session.history.versions(path):
        entry = version.as_dict()
        entry["here"] = version.sha in here
        versions.append(entry)
    versions.reverse()     # newest first, as the panel reads it
    return {"path": path, "versions": versions}


@app.get("/api/projects/{project_id}/history/blob")
async def history_blob(
    project_id: str, path: str, sha: str, raw: bool = False, download: bool = False
):
    """One version, as text for the editor or as bytes for everything else.

    A figure's history is unreachable through the text form: `content`
    decodes with errors="replace", so an old PNG comes back as a string of
    replacement characters.  `raw=1` serves the stored bytes with the
    file's own media type, which is what the History panel's thumbnails
    and its Download both ask for.
    """
    session = session_for(project_id)
    _, path = _safe_rel(session, path)
    await _fetch_missing_blob(session, sha)
    if raw or download:
        data = session.history.bytes_of(path, sha)
        if data is None:
            raise HTTPException(404, "that version is no longer stored")
        name = Path(path).name
        # Always an attachment, and never a guessed type.
        #
        # `inline` plus `mimetypes.guess_type` meant a project file called
        # `x.html` came back as `text/html`, rendered on this app's own
        # origin, carrying the HttpOnly session cookie: stored cross-site
        # scripting, from a file that a template, a clone or a collaborator
        # can put in a project.  The two sibling routes never had this
        # because they hand `filename=` to `FileResponse`, which forces an
        # attachment; this one built its own headers and lost that.
        #
        # The `raw` parameter still means what it meant, which is "the bytes
        # rather than the JSON".
        #
        # It used to say the panel fetched this and made its own object URL.
        # It does not, and never did: there is no createObjectURL anywhere in
        # the frontend.  The URL goes straight into an `img` src, and now
        # also into pdf.js for an old version of a figure.  That is the
        # better arrangement rather than an oversight -- the response is
        # immutable and keyed by sha, so the browser caches it and there is
        # nothing to revoke -- but the comment had been describing a
        # mechanism nobody built.
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={
                "content-disposition": f'attachment; filename="{name}"',
                # The URL names a sha, so these bytes can never be different
                # bytes.  Twenty thumbnails in the panel cost one fetch each,
                # once, however often the panel is reopened.
                "cache-control": "private, max-age=31536000, immutable",
            },
        )
    text = session.history.content(path, sha)
    if text is None:
        raise HTTPException(404, "that version is no longer stored")
    return {"path": path, "sha": sha, "text": text}


@app.post("/api/projects/{project_id}/history/restore")
async def restore_version(
    project_id: str, path: str = Body(...), sha: str = Body(...)
):
    """Put an old version back, as a new version. Nothing is overwritten."""
    session = session_for(project_id)
    target, path = _safe_rel(session, path)
    # Bytes rather than text, so restoring a figure gives back the figure.
    text = session.history.bytes_of(path, sha)
    if text is None:
        raise HTTPException(404, "that version is no longer stored")
    previous = read_bytes(target)
    try:
        write_atomically(target, text)
    except (NotAFile, OSError) as error:
        raise HTTPException(400, str(error))
    session.mark_written(target)
    session.record_version(
        target, text, by="you", why="restored an earlier version",
        op="restore", previous=previous,
    )
    # Into the document too. Without this the restore was silently undone:
    # the file held the old text, the shared document still held the new
    # text, and the next keystroke anywhere projected the document back over
    # the restored file.
    #
    # As text. `bytes_of` hands back bytes so a figure comes back whole, and
    # `CollabStore.ingest` takes anything that is not a `str` for a binary
    # with no shared text, so for a while every restore of a `.tex` folded
    # nothing in and the open editor went on showing what had been undone.
    try:
        restored = text.decode("utf-8") if isinstance(text, bytes) else text
    except UnicodeDecodeError:
        restored = text
    _ingest(session, target, restored)
    session.note_edit(target, text, previous)
    session.schedule_compile()
    await session.events.publish({"type": "files_changed", "paths": [path]})
    return {"ok": True}


@app.post("/api/projects/{project_id}/history/label")
async def label_version(
    project_id: str,
    path: str = Body(...),
    sha: str = Body(...),
    label: str = Body(""),
):
    session = session_for(project_id)
    _, path = _safe_rel(session, path)
    if not session.history.set_label(path, sha, label.strip() or None):
        raise HTTPException(404, "no such version")
    return {"ok": True}


@app.get("/api/projects/{project_id}/history/timeline")
async def history_timeline(project_id: str, limit: int = 80):
    session = session_for(project_id)
    # Every file's log read and parsed, which grows with the project; in a
    # thread, as the size and purge routes beside it are (Q-021).
    versions = await asyncio.to_thread(session.history.timeline, max(1, min(limit, 500)))
    return {"versions": versions}


@app.get("/api/projects/{project_id}/history/export")
async def history_export(project_id: str, path: str):
    """One file's whole history as a ZIP, an audit trail; see `nexttex.audit`.

    Built when asked, into a temporary file that goes once it is sent, as
    the project's own ZIP is: nothing is kept for it.  A collaborator's
    versions whose contents are not here are asked for all at once under
    one budget, rather than through `_fetch_missing_blob` one at a time,
    which waits six seconds for each; what has not arrived by then is
    listed in the log as not on this machine.
    """
    session = session_for(project_id)
    target, path = _safe_rel(session, path)
    history = session.history
    missing = {v.sha for v in history.versions(path)} - history.have(path)
    peers = getattr(session, "peers", None)
    if missing and peers is not None and peers.links:
        for sha in missing:
            await peers.fetch_blob(sha)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + EXPORT_FETCH_SECONDS
        while missing and loop.time() < deadline:
            await asyncio.sleep(0.1)
            missing = {sha for sha in missing if not history.blobs.has(sha)}

    def build() -> Path:
        handle = tempfile.NamedTemporaryFile(
            prefix="nexttex-history-", suffix=".zip", delete=False,
        )
        handle.close()
        archive_path = Path(handle.name)
        try:
            audit.build(
                history, path, archive_path,
                keep_all=session.project.config.keep_all_versions,
                me=history.me, my_name=SETTINGS.display_name, program=VERSION,
            )
        except BaseException:
            archive_path.unlink(missing_ok=True)
            raise
        return archive_path

    archive_path = await asyncio.to_thread(build)
    name = target.name.replace('"', "")
    return FileResponse(
        archive_path, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}-history.zip"'},
        background=BackgroundTask(lambda: archive_path.unlink(missing_ok=True)),
    )


#: How long a history export waits for a collaborator's versions to arrive.
EXPORT_FETCH_SECONDS = 4.0


@app.get("/api/projects/{project_id}/history/size")
async def history_size(project_id: str):
    """What the stored history costs on disk.

    So the writer deciding whether to clear a file's history is told what
    they would get back rather than asked to guess.  `History.size` has
    existed since the store was written and had no caller.
    """
    session = session_for(project_id)
    return {"bytes": await asyncio.to_thread(session.history.size)}


@app.delete("/api/projects/{project_id}/history")
async def purge_history(project_id: str, path: str):
    """Delete every stored version of one file.  The file is not touched.

    Nothing here unlinks a blob by name, and that is the whole safety of it.
    Blobs are content-addressed and therefore shared -- with this file's own
    past, with any other file that happens to hold identical bytes, and with
    the final version recorded for a file now sitting in the trash -- so the
    only correct way to free them is to drop this file's log and then let
    `collect` sweep whatever no *remaining* log still points at.  Its one
    hour grace is what stops it racing a `record` that has written a blob
    and not yet its line -- and it is keyed on the blob's own mtime, which
    is why `put` touches a blob it finds already there rather than leaving
    it alone.  A version made in the last hour survives this call and goes
    on the next one.  The copy in the interface says "within the hour" for
    that reason and must not promise sooner.

    **On a shared project this clears one disk.**  A collaborator's copy of
    this file's past is on their machine and stays there, which §22 already
    treats as correct rather than as a fault, and nothing is sent to say
    otherwise: one person's decision about their own disk space must not
    reach into somebody else's copy.  What stops it coming straight back is
    the floor `History.forget` leaves behind, which refuses those records on
    the way in.  The confirmation says so, on a shared project only.

    The order matters.  Forget, then re-seed, then collect: collecting first
    would unlink the blob holding the file's current contents and the
    re-seed would immediately write it back, which is harmless but makes the
    freed figure a lie.

    The re-seed is a floor, and not optional.  Without it the file has no
    past at all, the panel is empty, and the next edit has nothing to diff
    against; `create` is in PERMANENT_OPS so the marker is never thinned
    away.  It used to be switchable through a `reseed` query parameter that
    no document mentioned, no test exercised, and nothing in the interface
    could reach -- an undocumented way to turn off the one safety property
    this route claims.
    """
    session = session_for(project_id)
    target, path = _safe_rel(session, path)
    before = await asyncio.to_thread(session.history.size)
    removed = len(session.history.versions(path))
    session.history.forget(path)
    seeded = False
    if target.is_file():
        session.record_version(
            target, read_bytes(target), by="you",
            why="history was cleared", op="create",
        )
        seeded = True
    # Off the event loop: both of these walk the whole store, and the store
    # is as big as the project's editing history.  The trash routes above
    # call `collect` inline, which is a wart rather than a precedent.
    await asyncio.to_thread(session.history.collect)
    after = await asyncio.to_thread(session.history.size)
    await session.events.publish({"type": "files_changed", "paths": [path]})
    # A peer's copy of this file's history is on their disk and stays there.
    # That is consistent with two collaborators being allowed to keep
    # different depths of the same file, which this project already treats
    # as correct rather than as a fault.
    return {
        "ok": True,
        "path": path,
        "removed": removed,
        "seeded": seeded,
        "freed": max(0, before - after),
    }


@app.post("/api/projects/{project_id}/upload")
async def upload(
    project_id: str,
    directory: str = Form(""),
    policy: str = Form(""),
    files: list[UploadFile] = File(...),
):
    """Put files into the project, saying what happened to each.

    `policy` is a JSON object naming what to do about a file that is
    already there: {"plot.png": "replace" | "keep-both" | "skip"}.  The
    browser decides from the tree it already has, so the common upload
    costs no round trip to find out there is nothing to ask about -- but
    the tree can be stale, so the decision travels with the request and
    this is where it is enforced.  Anything unlisted replaces, which is
    what dropping a file on a folder has always done.
    """
    session = session_for(project_id)
    destination = _safe(session, directory) if directory else session.project.root
    if destination.exists() and not destination.is_dir():
        raise HTTPException(400, "that is a file, not a folder")
    destination.mkdir(parents=True, exist_ok=True)

    try:
        wanted = json.loads(policy) if policy else {}
    except json.JSONDecodeError:
        wanted = {}
    if not isinstance(wanted, dict):
        wanted = {}

    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(
            413,
            f"That is {len(files)} files, and one upload carries up to "
            f"{MAX_UPLOAD_FILES}.",
        )

    written: list[str] = []
    results: list[dict] = []
    accepted = 0
    for item in files:
        # The name is taken apart, never trusted: an upload called
        # "../../.bashrc" lands in this directory like anything else.
        name = Path(item.filename or "upload").name
        target = destination / name
        choice = str(wanted.get(name, "replace"))

        # Landing in the project was never the whole question.  `latexmkrc`
        # in the project root is arbitrary Perl on the next full build, and
        # an upload is a form post, which needs no preflight, which is how a
        # page on a neighbouring port could reach this route at all.  The
        # same-origin check now refuses that page; this refuses the file, so
        # neither is the only thing standing there.
        if is_control_path(target.relative_to(session.project.root)):
            results.append({"name": name, "path": "", "outcome": "refused"})
            continue

        # Starlette has already spooled the whole body before this route is
        # called, so `size` is known and reliable here.  That also means this
        # check is about what lands in the project rather than about what the
        # server absorbed; what bounds *that* is the length gate in
        # `authenticate`.  Refused per file, like a control file, so the rest
        # of a drop still lands.
        size = item.size or 0
        if size > MAX_UPLOAD_BYTES or accepted + size > MAX_UPLOAD_TOTAL:
            results.append({"name": name, "path": "", "outcome": "too-big"})
            continue

        if target.exists() and choice == "skip":
            results.append({"name": name, "path": "", "outcome": "skipped"})
            continue

        outcome = "written"
        renamed_to = ""
        if target.is_file():
            if choice == "keep-both":
                target = unique_name(target)
                renamed_to = target.name
                outcome = "renamed"
            else:
                # An upload of the same name is a replacement; the old one
                # is still worth being able to get back.  Bytes, not text:
                # this read the file as UTF-8 and swallowed the
                # UnicodeDecodeError, so replacing a figure -- which is
                # most of what gets uploaded -- destroyed the previous one
                # with no version, no trash entry and nothing said.  The
                # blob store never had trouble with arbitrary bytes; only
                # this line did.  `op="replace"` keeps two exports a minute
                # apart from collapsing into one version and losing the
                # original, which is the version this is all for.
                try:
                    session.record_version(
                        target, target.read_bytes(),
                        by="you", why="replaced by an upload", op="replace",
                    )
                except OSError:
                    pass
                outcome = "replaced"
        elif target.exists():
            raise HTTPException(409, f"{name} is a folder")

        temp = target.with_name(target.name + ".part")
        # One file that cannot be written, because its folder was moved to
        # the trash in another tab a moment ago or the disk said no, is a
        # file that did not arrive. It raised out of the route, a 500, and
        # the report of the files already written went with it, so the
        # writer did not know which had arrived (Q-027).
        try:
            with temp.open("wb") as handle:
                while chunk := await item.read(1 << 20):
                    handle.write(chunk)
            temp.replace(target)
        except OSError:
            temp.unlink(missing_ok=True)
            gone = not target.parent.exists()
            results.append({
                "name": name, "path": "", "outcome": "failed",
                "reason": "the folder was moved to the trash during the upload"
                if gone else "it could not be written",
            })
            continue
        accepted += size
        session.mark_written(target)
        relative = session.project.relative(target)
        # Uploads suppress the watcher, so this is the only way an uploaded
        # file reaches anybody else's copy -- or this browser's own editor.
        _ingest(session, target, read_text(target))
        written.append(relative)
        results.append({
            "name": name, "path": relative, "outcome": outcome,
            **({"renamedTo": renamed_to} if renamed_to else {}),
        })

    if written:
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": written, "structural": True,
        })
    return {"written": written, "results": results}


# ---------------------------------------------------------------------------
# The writer's own library: a folder of papers, turned into a bibliography
#
# The one feature here that reaches outside a project, deliberately and
# with its own rules.  A Zotero folder is not in the project and never
# will be, so `Project.resolve` -- which answers one question, can this
# client-supplied relative path escape the project it names -- is not
# involved.  What guards this instead: it is read-only, it returns folder
# names and PDF counts and never file contents, it does not follow
# symlinks, and no tool the agent can call reaches it at all.


@app.get("/api/browse")
async def browse(path: str = "", count: bool = False, pdfs: bool = True):
    """Folders on the machine running NextTex, for picking one.

    Not scoped to a project, because it is not about one: a project is
    already a server-side absolute path typed into a box on the projects
    screen, so this is the app's existing model finally given a control.

    `pdfs` is whether each folder's PDFs are counted, which the papers
    chooser wants and the projects screen's folder picker does not: that
    count opens every child of the folder being looked at, and home has
    a lot of children.  Off, the answer carries 0 for every folder and
    for `pdfsHere`, and the walk `count` asks for is unaffected.
    """
    home = Path.home()
    where = Path(path).expanduser() if path else home
    try:
        where = where.resolve()
    except (OSError, ValueError):
        raise HTTPException(400, "There is no folder at that path.")
    if not where.exists():
        raise HTTPException(400, "There is no folder at that path.")
    if not where.is_dir():
        raise HTTPException(400, "That is a file, not a folder.")

    def listing() -> dict:
        folders = []
        here = 0
        try:
            for item in sorted(os.scandir(where), key=lambda e: e.name.lower()):
                if item.name.startswith("."):
                    continue
                if item.is_dir(follow_symlinks=False):
                    found = 0
                    if pdfs:
                        try:
                            found = sum(
                                1 for child in os.scandir(item.path)
                                if child.is_file() and child.name.lower().endswith(".pdf")
                            )
                        except OSError:
                            found = 0
                    folders.append({"name": item.name, "path": item.path, "pdfs": found})
                elif pdfs and item.is_file() and item.name.lower().endswith(".pdf"):
                    here += 1
        except PermissionError:
            raise HTTPException(403, "NextTex cannot read that folder.")
        except OSError as error:
            raise HTTPException(400, str(error))
        return {"folders": folders, "pdfsHere": here}

    body = await asyncio.to_thread(listing)
    deep = None
    if count:
        found, unreadable = await asyncio.to_thread(library_walk, where)
        deep = {"pdfs": len(found), "unreadable": unreadable,
                "capped": len(found) > LIBRARY_MAX}
    return {
        "path": str(where),
        "parent": str(where.parent) if where.parent != where else None,
        "home": str(home),
        **body,
        "deep": deep,
    }


def _library(session: ProjectSession) -> Library:
    return Library(session.project.state_dir / "library")


def _bib_for(session: ProjectSession) -> Path | None:
    """The bibliography the library adds to, or None when there is none.

    The one the document names in `\\bibliography` or `\\addbibresource`,
    found through the dependency graph that already knows it, the document
    on the strip first. It used to be whichever `.bib` sorted first in a
    walk of the whole project, so a project with `refs.bib` for the paper
    and an exported `library.bib` beside it had references added to the
    file the document never reads (Q-029). A project whose documents name
    none falls back to that walk, which skips `.git` and the other folders
    that are not the writer's. Called off the loop: both read files.
    """
    root = session.project.root
    order = [session.visible, *(name for name in session.documents if name != session.visible)]
    for document in filter(None, order):
        named = sorted(
            name for name in session.deps.reachable([document])
            if name.lower().endswith(".bib")
        )
        for name in named:
            if (root / name).is_file():
                return root / name
    skip = {".git", ".nexttex", "build", "node_modules", ".venv", "__pycache__"}
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        found.extend(Path(folder) / f for f in files if f.lower().endswith(".bib"))
    return min(found) if found else None


@app.get("/api/projects/{project_id}/library")
async def library_state(project_id: str):
    session = session_for(project_id)
    shelf = _library(session)
    papers = shelf.papers()
    running = LIBRARY_JOBS.get(project_id)
    # How many entries the bibliography holds, however they got there, so
    # the drawer says "nothing yet" only when that is true of the file
    # and not only of what NextTex added to it.
    bib = await asyncio.to_thread(_bib_for, session)
    entries = 0
    if bib is not None:
        try:
            # An entry, not a @string, @comment or @preamble block, which
            # are BibTeX's own furniture and cite nothing.
            entries = len(re.findall(
                r"^\s*@(?!string\b|comment\b|preamble\b)\w+\s*[{(]",
                bib.read_text(encoding="utf-8", errors="replace"), re.M | re.I,
            ))
        except OSError:
            entries = 0
    return {
        "count": sum(1 for paper in papers if paper.state == "added"),
        "entries": entries,
        "sources": shelf.sources(),
        "lastRun": shelf.last_run(),
        "running": running.progress.as_dict() if running else None,
        "unidentified": [
            paper.as_dict() for paper in papers if paper.state == "unidentified"
        ],
        "haveReader": have_pdftotext(),
    }


@app.post("/api/projects/{project_id}/library/scan")
async def library_scan(project_id: str, path: str = Body(..., embed=True)):
    """Read a folder of papers into the bibliography.

    Answers as soon as it knows there is work to do, and does the work in
    the background: a hundred papers is a hundred network lookups, and the
    writer goes on writing throughout.
    """
    session = session_for(project_id)
    if project_id in LIBRARY_JOBS:
        raise HTTPException(409, "A folder is already being read.")
    if not have_pdftotext():
        raise HTTPException(
            503,
            "NextTex needs pdftotext to read a PDF. It comes with poppler-utils.",
        )
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(
            400,
            "There is no .bib file in this project. Make one first, "
            "New file, references.bib.",
        )

    folder = Path(path).expanduser()
    try:
        folder = folder.resolve()
    except (OSError, ValueError):
        raise HTTPException(400, "There is no folder at that path.")
    if not folder.is_dir():
        raise HTTPException(400, "There is no folder at that path.")

    fetch = references._load("bib_from_doi")
    fold = references._load("verify_bib").fold
    loop = asyncio.get_running_loop()

    def announce(progress) -> None:
        asyncio.run_coroutine_threadsafe(
            session.events.publish({"type": "library_scan", **progress.as_dict()}),
            loop,
        )

    def read_bib() -> str:
        return read_text(bib) or ""

    def write_bib(text: str) -> None:
        write_atomically(bib, text)
        session.mark_written(bib)
        # Back onto the loop for the fold, the way `announce` above already
        # goes. This whole function runs inside `to_thread(scan.run)`, and
        # `ingest` applies a transaction to a pycrdt document: the
        # constraint recorded in `docs/architecture.md` is that a document
        # belongs to the thread that built it, and this one was built on
        # the loop. Every reference the importer added was folded in from
        # a worker thread.
        asyncio.run_coroutine_threadsafe(
            _ingest_on_loop(session, session.project.relative(bib), text), loop,
        ).result()

    scan = Scan(
        _library(session), bib,
        read_bib=read_bib, write_bib=write_bib,
        entry_for=lambda doi, existing: references.entry_for(doi, existing),
        appended=references.appended,
        fetch_metadata=fetch.fetch_metadata,
        fold=fold,
        on_progress=announce,
    )
    LIBRARY_JOBS[project_id] = scan

    # A version on each side of the run, so both the bibliography as it was
    # and as it ended up stay reachable.  `op="import"` rather than "edit"
    # for the reason a replacement is not one either: the coalescer merges
    # same-author edits inside ninety seconds, and a two-hundred-entry
    # append is the largest change this file will ever take.
    session.record_version(bib, read_bib(), by="you", op="import",
                           why="before papers were imported")

    async def work() -> None:
        try:
            await asyncio.to_thread(scan.run, folder)
            session.record_version(
                bib, read_bib(), by="you", op="import",
                why=f"papers imported from {folder.name}",
            )
            session.note_edit(bib)
            session.schedule_compile()
        except Exception as error:                      # network, disk, anything
            scan.progress.phase = "failed"
            scan.progress.message = str(error)
            await session.events.publish(
                {"type": "library_scan", **scan.progress.as_dict()}
            )
        finally:
            LIBRARY_JOBS.pop(project_id, None)

    spawn(work(), "the library scan")
    return JSONResponse({"started": True}, status_code=202)


@app.post("/api/projects/{project_id}/library/stop")
async def library_stop(project_id: str):
    scan = LIBRARY_JOBS.get(project_id)
    if scan is None:
        return {"stopped": False}
    scan.stop()
    return {"stopped": True}


@app.post("/api/projects/{project_id}/library/resolve")
async def library_resolve(
    project_id: str, sha: str = Body(...), doi: str = Body(...)
):
    """A DOI the writer supplied for a paper that could not be identified.

    The title check still runs, but a human pasting a DOI is a human making
    the claim, so a mismatch is reported rather than refused.
    """
    session = session_for(project_id)
    shelf = _library(session)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")

    papers = shelf.papers()
    paper = next((p for p in papers if p.sha == sha), None)
    if paper is None:
        raise HTTPException(404, "no such paper")

    existing = read_text(bib) or ""
    try:
        found = await asyncio.to_thread(references.entry_for, doi.strip(), existing)
    except Exception as error:
        return {"added": False, "reason": str(error)}
    if not found.get("added"):
        return {"added": False, "reason": str(found.get("reason") or "not added")}

    write_atomically(bib, references.appended(read_text(bib) or "", found["entry"]))
    session.mark_written(bib)
    session.collab.ingest(session.project.relative(bib), read_text(bib))
    session.record_version(bib, read_text(bib), by="you", op="import",
                           why=f"added {found['key']} by hand")

    fold = references._load("verify_bib").fold
    body = shelf.text_for(sha)
    warning = ""
    if body and not title_is_on_the_page(found.get("title", ""), body, fold):
        warning = ("Added, though that paper's title is not on the first page "
                   "of this PDF.")

    paper.state = "added"
    paper.doi = doi.strip()
    paper.key = found["key"]
    paper.reason = ""
    shelf.save(papers, shelf.sources(), shelf.last_run())
    await session.events.publish({"type": "files_changed",
                                  "paths": [session.project.relative(bib)]})
    return {"added": True, "key": found["key"], "warning": warning}


@app.get("/api/projects/{project_id}/log")
async def build_log(project_id: str, document: str = ""):
    """The engine's own log, for the row in the drawer that came from it.

    `build/` is excluded from the file tree, deliberately, so this file was
    unreachable from the app: no route, and no way to open it even though
    `.log` is a text kind the editor would draw. Section 7 of the design
    document rejects a bottom console with Problems, Output and Terminal
    tabs, and this is what keeping the log reachable looks like without
    one: it opens inside the diagnostic it belongs to.

    A missing log is an empty answer rather than a 404: a project that has
    never built has no log, and that is an ordinary state of affairs the
    drawer should not have to translate from an error.
    """
    session = session_for(project_id)
    # Named explicitly rather than through `document_for`, which falls back
    # to the main document for a name it does not know. That fallback is
    # right for callers written before several documents existed and wrong
    # here: a client asking for one document's log and being handed
    # another's would be told nothing about the substitution.
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = _document(session, document)

    def read() -> str:
        path = state.paths.log
        if not path.is_file():
            return ""
        # Capped, because a run with a package looping can write tens of
        # megabytes and the interesting part is the end.
        raw = path.read_bytes()[-MAX_LOG_BYTES:]
        return raw.decode("utf-8", errors="replace")

    last = state.last_result
    return {
        "document": state.path,
        "text": await asyncio.to_thread(read),
        # Which TeX wrote it, from the build that wrote it.
        "engine": last.engine if last else "",
        "engineVersion": last.engine_version if last else "",
    }


@app.get("/api/projects/{project_id}/submit")
async def submit_check(project_id: str, document: str = ""):
    """What a venue would send back, for one document: the last build's
    log and PDF read for what a log cannot say, and the sources read for
    what a build does not care about.

    The sources are the same texts the rename route reads, the open
    documents winning over the disk, so a `\\today` deleted a moment ago
    is gone from the list without waiting for the flush.  The log and the
    PDF are the last build's, whatever the sources say now; a document
    with no build yet is a 409 rather than an empty report, because an
    empty report reads as a clean one.
    """
    session = session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = _document(session, document)
    paths = state.paths
    if not paths.log.is_file():
        raise HTTPException(409, "build the document first; the check reads the build")
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    config = session.project.config
    last = state.last_result

    def run() -> dict:
        log_text = paths.log.read_bytes()[-MAX_LOG_BYTES:].decode("utf-8", errors="replace")
        report = submit.check(
            document=state.path,
            log_text=log_text,
            project_root=session.project.root,
            main=paths.main,
            pdf=paths.pdf,
            engine=last.engine if last else "",
            texts=texts,
            relative=lambda path: session.relative_or_none(str(path) if path else None),
            blind=config.blind,
            page_limit=config.page_limit,
            pdfa=config.pdfa,
        )
        return report.as_dict()

    return await asyncio.to_thread(run)


@app.get("/api/projects/{project_id}/figures")
async def figures_list(project_id: str, document: str = ""):
    """Every figure and table one document reaches, in reading order, for
    the Sections drawer's Figures list: the source's file, line, caption
    and labels, with the last build's number and page and the last PDF's
    resolution where there is one. Answers before any build, without the
    numbers, since the list is the source's."""
    session = session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = _document(session, document)
    paths = state.paths
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})

    def run() -> list[dict]:
        numbers = auxlabels.read(paths.build_dir, paths.jobname)
        rows: list[dict[str, str]] = []
        if paths.pdf.is_file():
            rows = _PDF_MEMO.get(paths.pdf, "images", lambda: _picture_rows(paths.pdf)) or []
        return figures.listing(texts, state.path, numbers, rows)

    return {"document": state.path, "entries": await asyncio.to_thread(run)}


@app.get("/api/projects/{project_id}/headings")
async def headings_list(project_id: str, document: str = ""):
    """Every heading one document reaches, in reading order, for the
    Sections drawer's Typeset list: the source's file, line, kind, level
    and title, with the last build's number and page from its `.toc`.
    Answers before any build, without the numbers."""
    session = session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = _document(session, document)
    paths = state.paths
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})

    def run() -> list[dict]:
        entries = headings.listing(texts, state.path, headings.read_toc(paths.build_dir, paths.jobname))
        # A starred heading with no contents line of its own has no page
        # there, and the forward search knows it: at most a few dozen of
        # them are asked, so a document of nothing but starred headings
        # does not hold the list up.
        # Each answer is kept until the next build, and the ones not yet
        # kept are asked side by side, since each is a process of its own.
        if paths.pdf.is_file():
            unpaged = [entry for entry in entries if entry["page"] is None][:HEADING_PAGE_LOOKUPS]

            def page_of(entry: dict) -> int | None:
                places = _PDF_MEMO.get(
                    paths.pdf, ("forward", entry["file"], entry["line"]),
                    lambda: synctex.source_to_pdf(
                        paths.pdf, session.project.root / entry["file"], entry["line"],
                        session.project.root, base=paths.workdir,
                    ),
                )
                return places[0].page if places else None

            if unpaged:
                with ThreadPoolExecutor(max_workers=min(8, len(unpaged))) as pool:
                    for entry, page in zip(unpaged, pool.map(page_of, unpaged)):
                        if page is not None:
                            entry["page"] = page
        return entries

    return {"document": state.path, "entries": await asyncio.to_thread(run)}


#: How many headings without a contents line the Typeset list asks the
#: forward search for a page.
HEADING_PAGE_LOOKUPS = 40

#: What the drawer's lists asked about the last build's PDF: its pictures'
#: resolutions and its starred headings' pages, kept until it is rebuilt.
_PDF_MEMO = PdfMemo()


def _picture_rows(pdf: Path) -> list[dict[str, str]] | None:
    """`pdfimages -list` for the Figures list, parsed; `None` when the
    tool could not answer, which the memo does not keep."""
    listed = submit.run_pdfimages(pdf)
    return submit._image_rows(listed) if listed is not None else None


def _cited_entries(texts: dict[str, str]) -> list[dict]:
    """Every `.bib` entry the project's documents cite, with its DOI and
    place; every entry when a `\\nocite{*}` cites them all."""
    sources = {name: body for name, body in texts.items() if name.lower().endswith(".tex")}
    cited = usage.cited_keys(sources)
    found: list[dict] = []
    for name, body in texts.items():
        if not name.lower().endswith(".bib"):
            continue
        for entry in bibfix.entries(body):
            if entry.kind in bibfix.DIRECTIVES or (cited is not None and entry.key not in cited):
                continue
            doi = entry.get("doi")
            if doi and doi.value.strip():
                found.append({"key": entry.key, "doi": doi.value, "file": name, "line": entry.line})
    return found


@app.get("/api/projects/{project_id}/submit/records")
async def submit_records_count(project_id: str):
    """How many distinct DOIs the documents cite: what the record check
    would ask about, said before it is asked."""
    session = session_for(project_id)
    texts = await asyncio.to_thread(_project_texts, session)
    entries = await asyncio.to_thread(_cited_entries, texts)
    return {"dois": len({published.normal(entry["doi"]) for entry in entries})}


@app.post("/api/projects/{project_id}/submit/records")
async def submit_records(project_id: str):
    """Ask the publishers' records about every cited DOI: a retraction and
    a journal version, from Crossref, on the writer's press and never on a
    build, since it is the submission check's one network call. Answers
    are kept a day (`nexttex/published.py`)."""
    session = session_for(project_id)
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(_project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    entries = await asyncio.to_thread(_cited_entries, texts)
    return await asyncio.to_thread(published.ask, entries)


#: Where Write the reply letter puts the letter.
REPLY_LETTER = "reply.tex"


@app.post("/api/projects/{project_id}/reply")
async def write_reply_letter(project_id: str, origin: str = Body("", embed=True)):
    """Write the reply to the reviewers from the open comment threads, one
    point each, into `reply.tex`: from the reply template when there is no
    letter yet, and added before its `\\end{document}` when there is, so a
    letter already answered is never rewritten (`nexttex/reply.py`)."""
    session = session_for(project_id)
    threads = [
        thread for thread in _comments(session).listing()
        if not thread.get("resolved") and not thread.get("detached")
    ]
    if not threads:
        raise HTTPException(409, "there are no open comments to answer")
    target = _safe(session, REPLY_LETTER)
    live = session.collab.open_texts()
    existing = live.get(REPLY_LETTER)
    if existing is None and target.is_file():
        existing = await asyncio.to_thread(read_text, target)
    template = (TEMPLATES / "reply" / "main.tex").read_text(encoding="utf-8")
    text = reply.letter(existing, template, threads)
    await _save_text(session, target, text, source=origin, why="the reply to the reviewers")
    await session.events.publish({
        "type": "files_changed", "paths": [REPLY_LETTER], "origin": origin,
        "structural": existing is None,
    })
    return {"path": REPLY_LETTER, "points": len(threads), "created": existing is None}


class EquationRequest(BaseModel):
    body: str = Field(max_length=equation.MAX_BODY)
    format: str = "svg"
    document: str = ""


@app.post("/api/projects/{project_id}/equation")
async def equation_image(project_id: str, request: EquationRequest):
    """An equation typeset on its own, with the document's own preamble and
    engine, as an SVG or a PNG: the formula card's Copy as SVG and Save as
    PNG.

    The preamble is the main file's text as it is now, the open document
    winning over the disk, so a macro defined a moment ago is set. Built
    in a scratch directory under the build directory, from the document's
    own directory so its `\\input`s resolve, never with shell escape. A
    refusal is a 400 whose sentence names the missing tool or quotes what
    TeX said.
    """
    session = session_for(project_id)
    if request.document and request.document not in session.documents:
        raise HTTPException(404, "no such document")
    if request.format not in equation.FORMATS:
        raise HTTPException(400, f"{request.format!r} is not svg or png")
    state = _document(session, request.document)
    paths = state.paths
    live = session.collab.open_texts()
    main_source = live.get(state.path)
    if main_source is None:
        try:
            main_source = await asyncio.to_thread(paths.main.read_text, encoding="utf-8", errors="replace")
        except OSError as error:
            raise HTTPException(404, f"could not read {state.path}: {error}")
    engine = engine_for(main_source, session.project.config.engine)

    def run() -> equation.Image:
        return equation.render(
            main_source=main_source, body=request.body, engine=engine, fmt=request.format,
            cwd=paths.workdir, env=paths.search_env(), scratch_parent=paths.build_dir,
        )

    try:
        made = await asyncio.to_thread(run)
    except equation.EquationError as error:
        raise HTTPException(400, str(error))
    return Response(made.data, media_type=made.media_type, headers={"cache-control": "no-store"})


@app.get("/api/dictionaries")
async def spelling_languages():
    """The word lists NextTex can fetch, whether this machine already
    has each, and how big it is, so the status line can say once that a
    first fetch is on its way."""
    return {
        "languages": [
            {"code": l.code, "name": l.name, "size": l.size, "cached": dictionaries.cached(l.code)}
            for l in dictionaries.LANGUAGES.values()
        ]
    }


@app.get("/api/dictionaries/{code}/{name}")
async def spelling_list(code: str, name: str):
    """One of a language's two Hunspell files, fetched and verified the
    first time any project on this machine asks, and kept."""
    if code not in dictionaries.LANGUAGES or name not in dictionaries.FILES:
        raise HTTPException(404, "there is no such word list")
    try:
        path = await asyncio.to_thread(dictionaries.path_of, code, name)
    except dictionaries.DictionaryError as error:
        raise HTTPException(502, str(error))
    # Pinned by version and hash, so it never changes under this URL.
    return FileResponse(path, media_type="text/plain; charset=utf-8",
                        headers={"cache-control": "private, max-age=31536000, immutable"})


@app.get("/api/tools")
async def optional_tools():
    """Which optional tools this machine has, so the interface can offer
    only what will work: the download menu lists Word, HTML and Markdown
    when pandoc is here and nothing when it is not, and the submission
    panel says which of its checks could not run.

    Answered on each request rather than cached, since a tool installed
    while NextTex runs should be seen without a restart; `which` is a
    handful of stats.
    """
    ensure_tex_on_path()
    found = {
        name: bool(shutil.which(name))
        for name in ("pdffonts", "pdfimages", "pdftotext", "chktex")
    }
    # pandoc through its own resolver, which honours `NEXTTEX_PANDOC`.
    found["pandoc"] = bool(export.pandoc_here())
    return found


#: The publishers the search box offers, in the order the agent's tool
#: tries them.  Named here so a source the route does not know is a 400
#: rather than a KeyError inside the vendored script.
SEARCH_SOURCES = ("crossref", "openalex", "semanticscholar")
SEARCH_QUERY_MAX = 200


@app.get("/api/projects/{project_id}/library/search")
async def library_search(project_id: str, q: str, source: str = "crossref"):
    """Papers matching a query, from a publisher's own record.

    The agent has had this search since the literature tool landed; the
    writer without an agent did not.  The same vendored script, on a
    worker thread since it is a blocking request, capped at ten rows: the
    box beside the file list is for finding one paper, and the DOI on
    each row goes through the add-by-DOI path the section already has.
    A publisher that will not answer is a 502 with its words, not a 500.
    """
    session_for(project_id)
    query = (q or "").strip()
    if not query:
        raise HTTPException(400, "type something to search for")
    if len(query) > SEARCH_QUERY_MAX:
        raise HTTPException(400, f"a search is at most {SEARCH_QUERY_MAX} characters")
    if source not in SEARCH_SOURCES:
        raise HTTPException(400, f"source must be one of {', '.join(SEARCH_SOURCES)}")
    # One box for all three: a string that is a DOI goes to the resolver
    # and an ISBN to the library catalogues, each coming back as one row;
    # anything else goes to the chosen publisher.
    doi = references.doi_in(query)
    isbn = "" if doi else references.isbn_in(query)
    try:
        if doi:
            record = await asyncio.to_thread(references.record_for, doi)
            found = [record] if record else []
            source = "doi"
        elif isbn:
            record = await asyncio.to_thread(references.book_for, isbn)
            found = [record] if record else []
            source = "isbn"
        else:
            found = await asyncio.to_thread(references.search, query, source=source, limit=10)
    except Exception as error:
        raise HTTPException(502, f"{source} did not answer: {error}")
    return {
        "source": source,
        "results": [
            {
                "doi": str(item.get("doi") or ""),
                "isbn": str(item.get("isbn") or ""),
                "title": str(item.get("title") or ""),
                "first": str(item.get("first") or ""),
                "authors": int(item.get("n_authors") or 0),
                "year": str(item.get("year") or ""),
                "journal": str(item.get("journal") or ""),
                # The full author list and the abstract, where the record
                # carries them, for the row's hover card.
                "names": [str(name) for name in (item.get("authors") or [])],
                "abstract": str(item.get("abstract") or ""),
            }
            for item in found
        ],
    }


class LibraryAdd(BaseModel):
    """A DOI, or a book's ISBN: whichever the writer has."""
    doi: str = Field(default="", max_length=300)
    isbn: str = Field(default="", max_length=40)


@app.post("/api/projects/{project_id}/library/add")
async def library_add(project_id: str, body: LibraryAdd):
    """One reference, from a DOI the writer has in front of them, or a
    book from its ISBN.

    A book comes from a library catalogue, which drops co-authors and
    lower-cases titles, so its answer carries `check`, the sentence that
    says to compare the entry with the title page, and is never silent.

    The resolve route above does this too, and cannot be used for it: it
    needs an unidentified PDF from a folder scan to hang the DOI on, so a
    writer who simply has a DOI has to acquire a paper first. This is that
    route with the paper taken out, which is what the README already
    promises when it calls working without an agent a real option.
    """
    session = session_for(project_id)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")

    identifier = (body.isbn or body.doi).strip()
    if not identifier:
        raise HTTPException(400, "Give a DOI or an ISBN.")
    existing = read_text(bib) or ""
    try:
        found = await asyncio.to_thread(references.entry_for, identifier, existing)
    except Exception as error:      # noqa: BLE001 -- any failure is a reason
        # A DOI nobody has is an ordinary answer rather than a fault, and
        # the one thing that must never happen here is an invented entry.
        return {"added": False, "reason": str(error)}
    if not found.get("added"):
        return {"added": False, "reason": str(found.get("reason") or "not added")}

    await asyncio.to_thread(
        write_atomically, bib, references.appended(existing, found["entry"])
    )
    session.mark_written(bib)
    text = read_text(bib)
    session.collab.ingest(session.project.relative(bib), text)
    session.record_version(bib, text, by="you", op="import",
                           why=f"added {found['key']} by {'ISBN' if found.get('isbn') else 'DOI'}")
    await session.events.publish({"type": "files_changed",
                                  "paths": [session.project.relative(bib)]})
    return {
        "added": True,
        "key": found["key"],
        "title": found.get("title", ""),
        "author": found.get("author", ""),
        "year": found.get("year", ""),
        "check": found.get("check", ""),
    }


@app.post("/api/projects/{project_id}/library/checked-by-hand")
async def library_checked_by_hand(project_id: str, key: str = Body(..., embed=True)):
    """Mark one entry `verified = {manual}`: the writer has checked a source
    that has nothing to look it up by, a thesis, an early paper, a program.

    The writer's word, from the check's own button. The agent proposes it
    and never writes it. An entry that carries a DOI, an ISBN or an arXiv ID
    is refused: it is checked against that instead.
    """
    session = session_for(project_id)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")
    existing = read_text(bib) or ""
    marked = references.checked_by_hand(existing, key.strip())
    if marked is None:
        raise HTTPException(
            400, f"{key} is not an entry without a DOI, ISBN or arXiv ID in {bib.name}.")
    if marked != existing:
        await asyncio.to_thread(write_atomically, bib, marked)
        session.mark_written(bib)
        session.collab.ingest(session.project.relative(bib), marked)
        session.record_version(bib, marked, by="you", op="edit",
                               why=f"marked {key} checked by hand")
        await session.events.publish({"type": "files_changed",
                                      "paths": [session.project.relative(bib)]})
    return {"key": key, "marked": True}


@app.post("/api/projects/{project_id}/library/verify")
async def library_verify(project_id: str):
    """Check every entry against the record it claims to come from.

    Called from the agent's tool and from the Papers panel's Check button,
    which the backlog run added; this docstring said the interface could
    not reach it until the second roadmap run read it. Nothing is
    written: this reports.
    """
    session = session_for(project_id)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")
    return await asyncio.to_thread(references.verify, bib)


@app.delete("/api/projects/{project_id}/library/unidentified")
async def library_forget(project_id: str):
    """Dismiss the list of papers that could not be identified.

    Nothing is destroyed -- the papers are where they always were -- so
    this is not a delete and does not ask."""
    session = session_for(project_id)
    shelf = _library(session)
    papers = [p for p in shelf.papers() if p.state != "unidentified"]
    shelf.save(papers, shelf.sources(), shelf.last_run())
    return {"cleared": True}


@app.get("/api/projects/{project_id}/papers/pdfs")
async def paper_pdfs(project_id: str):
    """Each citation key whose paper is a PDF on disk: where it is, inside
    the project or outside it, and how it was found. See
    `nexttex/paperpdfs.py`; `paper_pdfs_changed` carries the same answer
    whenever the watcher changes it."""
    session = session_for(project_id)
    links = await session.paper_pdfs()
    return {"links": links, "version": session.papers_version}


@app.get("/api/projects/{project_id}/papers/pdf")
async def paper_pdf(project_id: str, key: str):
    """The paper a citation key names, for a PDF outside the project.

    The browser names a key and never a path: the file served is the one
    the index found for that key, which only ever holds a file in the
    project, under the writer's home or in a folder the References drawer
    has read. Served inline, so the browser's own viewer opens it."""
    session = session_for(project_id)
    await session.paper_pdfs()
    path = session.papers.path_for(key)
    if path is None:
        raise HTTPException(404, "There is no PDF for that citation.")
    return FileResponse(
        path, media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{url_quote(path.name)}"},
    )


# ---------------------------------------------------------------------------
# Project context: the template, the voice samples, the background reading
#
# These documents are not part of the manuscript and must not land in the
# project directory: they are what the agent reads *about* the writing, and
# they live under .nexttex/context/ instead.


@app.get("/api/projects/{project_id}/context")
async def list_context(project_id: str):
    session = session_for(project_id)
    return {
        "documents": [d.as_dict() for d in session.context.documents()],
        "stale": session.context.needs_distillation(),
    }


@app.post("/api/projects/{project_id}/context")
async def add_context(
    project_id: str,
    kind: str = Form(...),
    note: str = Form(""),
    files: list[UploadFile] = File(...),
):
    session = session_for(project_id)
    if kind not in KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
    added = []
    for item in files:
        if (item.size or 0) > MAX_UPLOAD_BYTES:
            # This one reads the whole file into memory in a single call,
            # with nothing in front of it, which is why it is capped even
            # though the upload route streams.
            raise HTTPException(
                413,
                f"{Path(item.filename or 'that file').name} is "
                f"{_size(item.size or 0)}, and one file may be up to "
                f"{_size(MAX_UPLOAD_BYTES)}.",
            )
        data = await item.read()
        # `context.add` runs pdftotext and then pdfinfo, as subprocesses,
        # inline. Measured at 1.00 second of blocked loop for one ordinary
        # paper, against a 9 to 11 millisecond baseline, and it is on the
        # path of something nobody can see, which is why it was never
        # reported. It is the outlier in a file where everything
        # comparable is already threaded.
        document = await asyncio.to_thread(
            session.context.add,
            kind, Path(item.filename or "upload").name, data, note,
        )
        added.append(document.as_dict())
    await session.events.publish({"type": "context_changed"})
    return {"added": added, "stale": session.context.needs_distillation()}


@app.get("/api/projects/{project_id}/context/memory")
async def read_memory(project_id: str):
    session = session_for(project_id)
    return {
        # The text is what a hand edit works on; the notes are what the
        # panel shows, because the file's own heading is scaffolding rather
        # than something the writer asked to be remembered.
        "text": session.context.memory_text(),
        "notes": session.context.memory_notes(),
        "limit": MEMORY_MAX_CHARS,
    }


@app.put("/api/projects/{project_id}/context/memory")
async def write_memory(project_id: str, text: str = Body(..., embed=True)):
    """Edit by hand what the agent was asked to remember.

    The distilled summaries beside it are meant to be corrected rather than
    regenerated, and memory is more so: it is the one thing here the writer
    dictated in the first place.
    """
    session = session_for(project_id)
    # Refused rather than cut. `set_memory` truncates at the cap and
    # answers with what it kept, so a writer who pasted more than fits got
    # a success, a panel that redrew with the end of their paragraph gone,
    # and nothing saying which. The agent's own path already refuses and
    # says the memory is full; this is the hand-edited one.
    body = text.strip()
    if len(body) > MEMORY_MAX_CHARS:
        raise HTTPException(
            400,
            f"Memory is limited to {MEMORY_MAX_CHARS} characters and that is "
            f"{len(body)}. Shorten it and it will be kept exactly.",
        )
    saved = session.context.set_memory(text)
    notes = session.context.memory_notes()
    # The system prompt is fixed for a Claude client's lifetime, so the
    # agent has to be told the ground moved under it.
    changed = getattr(session.agent, "memory_changed", None)
    if callable(changed):
        changed()
    await session.events.publish({"type": "context_changed"})
    return {"text": saved, "notes": notes, "limit": MEMORY_MAX_CHARS}


@app.get("/api/projects/{project_id}/dictionary")
async def read_dictionary(project_id: str):
    """The words this writer has said are spelled correctly.

    Per project rather than per machine: the vocabulary of a dissertation on
    excited-state dynamics has nothing to say about the next document, and a
    shared list would slowly stop flagging anything.
    """
    return {"words": session_for(project_id).dictionary.words()}


@app.post("/api/projects/{project_id}/dictionary")
async def add_to_dictionary(project_id: str, word: str = Body(..., embed=True)):
    return {"words": session_for(project_id).dictionary.add(word)}


@app.get("/api/projects/{project_id}/grammar-ignored")
async def read_grammar_ignored(project_id: str):
    """The grammar findings this project says to leave alone, one key each:
    the rule's kind and the words it found."""
    return {"keys": session_for(project_id).grammar_ignores.words()}


@app.post("/api/projects/{project_id}/grammar-ignored")
async def ignore_grammar(project_id: str, key: str = Body(..., embed=True)):
    return {"keys": session_for(project_id).grammar_ignores.add(key)}


@app.delete("/api/projects/{project_id}/grammar-ignored")
async def unignore_grammar(project_id: str, key: str):
    return {"keys": session_for(project_id).grammar_ignores.remove(key)}


@app.delete("/api/projects/{project_id}/dictionary")
async def remove_from_dictionary(project_id: str, word: str):
    """Undo an addition.

    Here because the alternative to a mistaken click is editing
    `.nexttex/dictionary.txt` by hand, and a writer should not have to know
    that file exists to take back one word.
    """
    return {"words": session_for(project_id).dictionary.remove(word)}


@app.delete("/api/projects/{project_id}/context/{document_id}")
async def remove_context(project_id: str, document_id: str):
    session = session_for(project_id)
    removed = session.context.remove(document_id)
    if not removed:
        raise HTTPException(404, "no such document")
    await session.events.publish({"type": "context_changed"})
    return {"ok": True}


@app.get("/api/projects/{project_id}/context/{document_id}/file")
async def context_file(project_id: str, document_id: str, text: bool = False):
    session = session_for(project_id)
    documents = {d.id: d for d in session.context.documents()}
    document = documents.get(document_id)
    if document is None:
        raise HTTPException(404, "no such document")
    if text:
        return {"text": session.context.extracted_text(document)}
    path = session.context.stored_path(document)
    if path is None or not path.is_file():
        raise HTTPException(404, "the stored file is missing")
    return FileResponse(
        path, filename=document.filename,
        media_type=mimetypes.guess_type(document.filename)[0]
        or "application/octet-stream",
    )


@app.post("/api/projects/{project_id}/context/distill")
async def distill_context(project_id: str, kind: str = Body(..., embed=True)):
    """Turn uploaded documents into the short summary the agent actually reads.

    The documents themselves are far too long to sit in every prompt: a
    handbook is ninety pages. The agent reads them once, here, and writes a
    page of rules that goes into the system prompt from then on.
    """
    session = session_for(project_id)
    if kind not in {"style", "voice"}:
        raise HTTPException(400, "kind must be style or voice")
    request = session.context.distillation_request(kind)
    if request is None:
        raise HTTPException(400, f"no {kind} documents to read")
    prompt, output = request
    session.start_agent_pump()
    try:
        await session.agent.ask(prompt)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return {"started": True, "writes": str(output)}


@app.get("/api/projects/{project_id}/prompts")
async def list_prompts(project_id: str):
    """The reusable prompts a `/` in the composer can name: the four that
    ship with NextTex, and the project's own under `prompts/`, which
    replace a built-in of the same name."""
    session = session_for(project_id)
    found = await asyncio.to_thread(prompts.available, session.project.root)
    return {"prompts": [prompt.as_dict() for prompt in found]}


@app.post("/api/projects/{project_id}/prompts/copy")
async def copy_prompt(project_id: str, name: str = Body(..., embed=True), origin: str = Body("")):
    """Put a built-in prompt into the project as `prompts/<name>.md`, so a
    group can edit it and commit it; the copy then replaces the built-in.
    Through the ordinary save, so the file gets a version and the tree
    hears about it.  A name that is already the project's own is refused
    rather than overwritten."""
    session = session_for(project_id)
    if not prompts.NAME.match(name or ""):
        raise HTTPException(400, "not a prompt name")
    found = {prompt.name: prompt for prompt in prompts.available(session.project.root)}.get(name.lower())
    if found is None:
        raise HTTPException(404, "no such prompt")
    if found.source == "project":
        raise HTTPException(409, f"prompts/{found.name}.md is already the project's own")
    relative = f"{prompts.PROMPTS_DIR}/{found.name}.md"
    target = _safe(session, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    await _save_text(session, target, found.text + "\n", source=origin)
    await session.events.publish({
        "type": "files_changed", "paths": [relative], "origin": origin, "structural": True,
    })
    return {"path": relative}



# Folders a download leaves out, by name anywhere in the path.
ARCHIVE_SKIPS = {".git", ".nexttex", "__pycache__"}

# Files whose bytes are already compressed. Deflating them again spent
# 1.1 s on 40 MB of figures to make the archive 13 kB larger; stored, the
# same 40 MB takes 59 ms.
ALREADY_COMPRESSED = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip", ".gz",
    ".bz2", ".xz", ".7z", ".mp4", ".mov", ".woff2", ".docx", ".xlsx",
    ".pptx",
}


def _archive_walk(top: Path, build_dir: Path):
    """Every file under `top`, never descending into what the archive
    leaves out. `rglob` listed every object under `.git` and every file
    of the build only for the loop to skip them one by one.

    A linked folder is followed, as `rglob` followed it, so a figures
    folder that is a link to elsewhere still arrives; a link back to a
    folder already walked is not, or a loop would never end."""
    seen: set[str] = set()
    for parent, dirnames, filenames in os.walk(top, followlinks=True):
        here = Path(parent)
        real = os.path.realpath(parent)
        if real in seen:
            dirnames[:] = []
            continue
        seen.add(real)
        dirnames[:] = [
            name for name in dirnames
            if name not in ARCHIVE_SKIPS and here / name != build_dir
        ]
        for name in filenames:
            yield here / name


def _web_document(session, document: str) -> str:
    main = _safe(session, document)
    if not main.is_file() or main.suffix.lower() not in {".tex", ".ltx"}:
        raise HTTPException(404, "No such TeX document.")
    return session.project.relative(main)


app.include_router(pdf_split_routes(session_for, _safe))


@app.get("/api/projects/{project_id}/submission-text")
async def project_submission_text(project_id: str, document: str, field: submission_text.Field):
    session = session_for(project_id)
    name = _web_document(session, document)
    live = session.collab.open_texts()
    try:
        result = await asyncio.to_thread(submission_text.extract, session.project, name, field, live)
    except submission_text.ConverterUnavailable as error:
        raise HTTPException(503, str(error)) from error
    except submission_text.ConversionError as error:
        raise HTTPException(422, str(error)) from error
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/projects/{project_id}/web-build")
async def build_project_website(project_id: str, document: str = Body(..., embed=True)):
    session = session_for(project_id)
    name = _web_document(session, document)
    try:
        return await session.web_previews.request(name)
    except webbuild.SourceChanged as error:
        raise HTTPException(409, str(error))
    except webbuild.BuildError as error:
        raise HTTPException(422, str(error))


@app.get("/api/projects/{project_id}/web-preview/events")
async def website_preview_events(project_id: str, document: str, request: Request):
    session = session_for(project_id)
    name = _web_document(session, document)

    async def stream():
        with session.web_previews.watch(name) as updates:
            yield "retry: 2000\n\n"
            while not await request.is_disconnected():
                item = await _next_or_stop(updates, 15)
                if item is STOPPED:
                    return
                yield ": keepalive\n\n" if item is None else f"data: {json.dumps(item)}\n\n"
                if session.web_previews.closed:
                    return

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/projects/{project_id}/web-source-map/{build_id}")
async def website_source_map(project_id: str, build_id: str, document: str):
    project_root = REGISTRY.path_for(project_id)
    if project_root is None or not re.fullmatch(r"[0-9a-f]{64}", build_id):
        raise HTTPException(404)
    file = webmap.private_map(webbuild.store(project_id) / build_id, document)
    if not file.is_file():
        raise HTTPException(404, "Source locations are unavailable for this HTML build.")
    # The sidecar key already pins the exact original main. A removed or
    # redirected main must not reconnect a detached reader to another project.
    try:
        source = (project_root / document).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(404, "This document is no longer available.")
    if not source.is_relative_to(project_root) or not source.is_file():
        raise HTTPException(404, "This document is no longer available.")
    return FileResponse(file, media_type="application/json", headers={"Cache-Control": "private, no-store"})


@app.get("/api/projects/{project_id}/web-builds/{build_id}/{asset:path}")
async def project_website_asset(project_id: str, build_id: str, asset: str,
                                embed: bool = False, theme: paperhtml.Theme = "auto"):
    if REGISTRY.path_for(project_id) is None or not re.fullmatch(r"[0-9a-f]{64}", build_id):
        raise HTTPException(404)
    root = webbuild.store(project_id) / build_id
    if asset == "website.zip" and (root / asset).is_file():
        archive = await asyncio.to_thread(paperhtml.archive, root, theme)
        return FileResponse(archive, filename="website.zip", media_type="application/zip",
                            headers=webbuild.READER_CACHE)
    site = (root / "site").resolve()
    file = (root / asset).resolve()
    if not file.is_relative_to(site) or not file.is_file():
        raise HTTPException(404)
    if file.suffix.lower() == ".html":
        html = await asyncio.to_thread(paperhtml.read_page, file, theme, page=file.relative_to(site).as_posix())
        headers = webbuild.EMBED_HEADERS if embed else webbuild.SITE_HEADERS
        return HTMLResponse(html, headers={**headers, **webbuild.READER_CACHE})
    return FileResponse(file, headers=webbuild.SITE_HEADERS)


@app.get("/api/projects/{project_id}/download")
async def download(
    project_id: str, path: str = "", format: str = "auto", document: str = "",
    comments: str = "keep",
):
    """Take a copy away: one file, a folder, the whole project, or its PDF.

    This works whether or not the project is open, because the moment a user
    most wants a copy is often from the project list -- about to archive
    something, or to send the PDF to a supervisor -- and having to open a
    project first would be a step for nothing.

    `document` names the document whose PDF is wanted, as a project-relative
    path; empty means the one on screen.  A document on the strip builds
    with its own scheduler.  One that is not, a root the writer has never
    previewed, is built on the spot with a scheduler of its own that is
    thrown away afterwards, so downloading every variant of a resume does
    not put every variant on the strip.  The file is named after the
    document, never the project, because a supplementary document sent to a
    supervisor under the thesis's name is the wrong attachment.
    """
    if format == "pdf":
        session = session_for(project_id)
        state = session.documents.get(document) if document else None
        if state is None and document:
            target = _safe(session, document)
            if not target.is_file() or target.suffix.lower() not in {".tex", ".ltx"}:
                raise HTTPException(404, "no such document")
            text = await asyncio.to_thread(read_text, target)
            if not deps.is_standalone(text or ""):
                raise HTTPException(
                    400, f"{document} cannot be built by itself; it has no "
                    "\\documentclass and \\begin{document} of its own",
                )
            paths = ProjectPaths(
                root=session.project.root, main=target,
                build_dir=session.project.build_dir,
            )
            transient = DocumentState(
                path=session.project.relative(target), paths=paths,
                compiler=session.scheduler_for(paths),
            )
            try:
                pdf = await _project_pdf(session, transient)
            finally:
                transient.compiler.cleanup()
        else:
            if state is None:
                state = _document(session)
            pdf = await _project_pdf(session, state)
            transient = state
        name = Path(transient.path).stem
        # Whole, for the reason `_whole_pdf` gives: a build the writer's
        # typing started a moment after `_project_pdf` returned rewrites
        # this inode under a streaming response.  Rarer than the preview
        # route meeting it, and a download that ends short is worse,
        # since it is the copy that leaves the machine.
        data = await _whole_pdf(pdf, pdf.stat())
        if data is None:
            raise HTTPException(
                503, "the PDF is being rebuilt at this moment; try again",
                headers={"Retry-After": "1"},
            )
        return Response(
            content=data, media_type="application/pdf",
            headers={"Content-Disposition": _attachment(f"{name}.pdf")},
        )

    if format == "source":
        # One document's source, as a journal's or a preprint server's
        # upload wants it: `nexttex/bundle.py`. `comments=strip` takes the
        # comments out on the way.
        session = session_for(project_id)
        state = session.documents.get(document) if document else None
        if state is not None:
            main = state.paths.main
        elif document:
            main = _safe(session, document)
            if not main.is_file() or main.suffix.lower() not in {".tex", ".ltx"}:
                raise HTTPException(404, "no such document")
        else:
            main = _document(session).paths.main
        root = session.project.root
        relative = session.project.relative(main)
        live = session.collab.open_texts()
        texts = await asyncio.to_thread(_project_texts, session)
        texts.update({name: body for name, body in live.items() if name in texts})
        stem = Path(relative).stem

        def run() -> bytes:
            reads = session.deps.reachable([relative])
            bbl = session.project.build_dir / f"{stem}.bbl"
            data, _names = bundle.build(
                root, relative, set(reads), texts, bbl, strip=comments == "strip",
            )
            return data

        data = await asyncio.to_thread(run)
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition": _attachment(f"{stem}-source.zip")},
        )

    if format in export.FORMATS:
        # Word, HTML or Markdown through pandoc, for the document named or
        # the one on screen.  A document that is not on the strip is any
        # `.tex` in the project that can build on its own, the same rule
        # the PDF branch applies; nothing is put on the strip for it.
        session = session_for(project_id)
        state = session.documents.get(document) if document else None
        if state is not None:
            main = state.paths.main
        elif document:
            main = _safe(session, document)
            if not main.is_file() or main.suffix.lower() not in {".tex", ".ltx"}:
                raise HTTPException(404, "no such document")
            text = await asyncio.to_thread(read_text, main)
            if not deps.is_standalone(text or ""):
                raise HTTPException(
                    400, f"{document} cannot be converted by itself; it has no "
                    "\\documentclass and \\begin{document} of its own",
                )
        else:
            main = _document(session).paths.main
        if not export.pandoc_here():
            raise HTTPException(409, "pandoc is not installed on the machine running NextTex")
        root = session.project.root

        def run() -> tuple[bytes, str, str]:
            # What the document reads: its bibliographies for citeproc,
            # and its sources for any `\graphicspath` they set.  A
            # document that names no bibliography keeps every `.bib` in
            # the project, as the export always had.
            try:
                relative = main.resolve().relative_to(root.resolve()).as_posix()
                reads = sorted(session.deps.reachable([relative]))
            except ValueError:
                reads = []
            bibs = [root / name for name in reads if name.lower().endswith(".bib")]
            bibs = [bib for bib in bibs if bib.is_file()] or [
                candidate for candidate in walk_project(root, build_dir=session.project.build_dir)
                if candidate.suffix.lower() == ".bib"
            ]
            sources = [root / name for name in reads if name.lower().endswith((".tex", ".ltx"))]
            with tempfile.TemporaryDirectory(prefix="nexttex-export-") as scratch:
                written = export.convert(main, format, Path(scratch), root, bibs, sources)
                said = export.notes_sentence(written.notes, written.path.name)
                return written.path.read_bytes(), written.path.name, said

        try:
            data, name, said = await asyncio.to_thread(run)
        except export.ExportError as error:
            raise HTTPException(422, f"pandoc could not convert it: {error}")
        _writer, _suffix, media = export.FORMATS[format]
        headers = {"Content-Disposition": _attachment(name)}
        if said:
            # What became of the figures, for the download menu to show:
            # quoted, since a header carries no more than Latin-1.
            headers["X-NextTex-Export-Notes"] = url_quote(said)
        return Response(content=data, media_type=media, headers=headers)

    session = SESSIONS.get(project_id)
    project = session.project if session else REGISTRY.find(project_id)
    if project is None:
        raise HTTPException(404, "unknown project")

    try:
        target = project.resolve(path) if path else project.root
    except PermissionError:
        raise HTTPException(403, "path is outside the project")
    except (OSError, ValueError):
        # ValueError is what a NUL byte in the path raises out of resolve();
        # a mistyped URL is a bad request, not a server error.
        raise HTTPException(400, "bad path")

    if target.is_file() and format != "zip":
        return FileResponse(
            target, filename=target.name,
            media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
        )
    if not target.exists():
        raise HTTPException(404, "no such path")

    build_dir = project.build_dir.resolve()

    def build_archive() -> Path:
        """Write the archive to a file, and hand back where it is.

        Not into memory: a project with figures is tens of megabytes, and a
        BytesIO holds all of it while the response is served.  Streaming one
        was worse than it looked -- Starlette iterates a file object by
        *line*, and compressed bytes carry a newline every few hundred, so a
        40 MB archive left as a hundred and fifty thousand chunks.
        """
        handle = tempfile.NamedTemporaryFile(
            prefix="nexttex-download-", suffix=".zip", delete=False,
        )
        archive_path = Path(handle.name)
        base = target.parent if target.is_file() else target
        items = [target] if target.is_file() else _archive_walk(target, build_dir)
        try:
            with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as archive:
                for item in items:
                    if not item.is_file():
                        continue
                    # Build output is regenerated from the source and would
                    # multiply the archive size for nothing.
                    if build_dir == item or build_dir in item.parents:
                        continue
                    if any(p in ARCHIVE_SKIPS for p in item.parts):
                        continue
                    # A write in flight: the shared document is projected
                    # to disk every 120 ms while somebody types, through a
                    # scratch file beside the target that is renamed over
                    # it, and the walk can list the scratch name.
                    if is_ours(item.name) or item.name.endswith(SCRATCH_SUFFIX):
                        continue
                    try:
                        archive.write(
                            item, item.relative_to(base),
                            zipfile.ZIP_STORED
                            if item.suffix.lower() in ALREADY_COMPRESSED else None,
                        )
                    except FileNotFoundError:
                        # Listed, then gone before it was read: that
                        # scratch file renamed away, or a file the writer
                        # deleted under the walk.  One file short beats
                        # no archive at all.
                        log.warning("left out of the archive, gone mid-walk: %s", item)
        finally:
            handle.close()
        return archive_path

    # On a thread: compressing a thesis takes seconds, and on the loop that
    # is seconds in which nothing else in the app answers at all.
    archive_path = await asyncio.to_thread(build_archive)

    def remove_archive() -> None:
        archive_path.unlink(missing_ok=True)

    stem = target.stem if target.is_file() else (target.name or project.config.name)
    return FileResponse(
        archive_path, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{stem}.zip"'},
        background=BackgroundTask(remove_archive),
    )


SOURCE_SUFFIXES = {".tex", ".bib", ".cls", ".sty"}


def _source_newer_than(project: Project, stamp: float) -> bool:
    """Whether any source file has changed since that PDF was made.

    This walked the project with `rglob("*")` and a `stat` per entry, which
    means it walked `.git` and the whole build directory before discarding
    almost everything it had found, on the path a download takes.
    `walk_project` prunes those two rather than filtering their contents
    afterwards, which is the difference between reading a thesis and reading
    its entire history.
    """
    for path in walk_project(project.root, build_dir=project.build_dir):
        if path.suffix.lower() not in SOURCE_SUFFIXES or is_ours(path.name):
            continue
        try:
            if path.stat().st_mtime > stamp:
                return True
        except OSError:
            # It went away between the walk and the question, which is not
            # a reason to rebuild.
            continue
    return False


async def _project_pdf(session: ProjectSession, document: DocumentState) -> Path:
    """A document's rendered PDF, built first if it is missing or stale.

    A download has to be the current document.  The preview PDF on disk may
    have been produced by a scoped fast build covering one chapter, so any
    build done here is a full one.  Each document builds into its own
    jobname and keeps its own idea of whether the PDF is whole, so its own
    paths and scheduler are the ones to ask.  The build takes a slot in the
    project's queue like any other, because two latexmk runs in one build
    directory write over each other's temporaries.
    """
    project = session.project
    paths = document.paths
    if not paths.main.is_file():
        raise HTTPException(400, f"no document at {document.path}")
    scheduler = document.compiler
    # Only a full build produces a PDF worth handing over; the preview on
    # disk is often one chapter.
    fresh = paths.pdf.is_file() and scheduler.pdf_is_complete()
    if fresh:
        stamp = paths.pdf.stat().st_mtime
        fresh = not await asyncio.to_thread(_source_newer_than, project, stamp)
    if fresh:
        return paths.pdf

    asked = time.time()
    if document.path in session.documents:
        document.newest_cause, document.newest_asked = "download", asked
    async with session.queue.slot(priority=False):
        started = time.time()
        result = await scheduler.build(force_full=True)
    # This build does not pass through `session.compile`, so it logs itself;
    # it supersedes a preview build of the same document like any other.
    diag.event("build", project=project.root.name, document=document.path,
               outcome=result.outcome.value, ms=round((time.time() - started) * 1000),
               waited_ms=round((started - asked) * 1000), scope=result.scope,
               engine_pass=result.engine_pass, engine=result.engine,
               settling=False, errors=len(result.log.errors) if result.log else 0,
               recovered=result.recovered, cause="download")
    if not paths.pdf.is_file():
        message = "compilation produced no PDF"
        # `result.diagnostics` does not exist.  `CompileResult` carries the
        # parsed log, and the diagnostics hang off that -- so this branch,
        # which exists to tell the writer *which error* stopped their
        # download, raised AttributeError instead and the route answered 500.
        # The one path in this app where somebody is told nothing at the
        # exact moment they asked for their thesis as a PDF.
        # `.errors` rather than `.diagnostics`: the writer is being told why
        # their download failed, and a font substitution warning is not why.
        # These are `Diagnostic` dataclasses, not dicts, which is the second
        # half of what the old line got wrong.
        errors = (result.log.errors if result.log else None) or []
        if errors:
            message = f"{message}: {errors[0].message}"
        raise HTTPException(422, message)
    return paths.pdf


# ---------------------------------------------------------------------------
# Git: backing the writing up somewhere that is not this machine


@app.get("/api/projects/{project_id}/git")
async def git_status(project_id: str):
    session = SESSIONS.get(project_id)
    project = session.project if session else REGISTRY.find(project_id)
    if project is None:
        raise HTTPException(404, "unknown project")
    # `git status` on a thesis with a large working tree is not instant, and
    # this route is called after every build.
    ready, reason = await asyncio.to_thread(gitrepo.gh_available)
    state = await asyncio.to_thread(gitrepo.status, project.root)
    # Whether a commit can offer "Changes as PDF" (Q-048).
    latexdiff = bool(await asyncio.to_thread(changes.binary))
    return {**state.as_dict(), "gh": ready, "ghReason": reason, "latexdiff": latexdiff}


@app.get("/api/projects/{project_id}/git/diff")
async def git_diff(project_id: str, path: str):
    """The patch for one changed file, against the last commit.

    "See what changed" is one of the four git buttons the README names,
    and what it showed was a status letter and a path. The path goes
    through the fence first, because a diff is a read of any file git can
    be pointed at.
    """
    session = session_for(project_id)
    target = _safe(session, path)
    relative = session.project.relative(target)
    patch = await asyncio.to_thread(gitrepo.diff, session.project.root, relative)
    return {"path": relative, "patch": patch}


@app.get("/api/projects/{project_id}/git/log")
async def git_log(project_id: str):
    """The newest commits, for the Git drawer's History. Reading history
    is not one of the four operations; nothing here writes."""
    session = session_for(project_id)
    commits = await asyncio.to_thread(gitrepo.log, session.project.root)
    return {"commits": commits}


@app.post("/api/projects/{project_id}/git/changes/{sha}")
async def git_changes_pdf(project_id: str, sha: str, document: str = Body("", embed=True)):
    """A typeset PDF of what changed in a document since a commit, by
    latexdiff, built with the document's own engine (Q-048). Answers the
    address the PDF is served at; a sentence when latexdiff is missing,
    the commit is not one, or the marked-up document does not build."""
    session = session_for(project_id)
    if not gitrepo.SHA.fullmatch(sha):
        raise HTTPException(400, "that is not a commit")
    try:
        state = session.document_for(document or None)
    except LookupError as error:
        raise HTTPException(404, str(error))
    relative = session.project.relative(state.paths.main)
    session.collab.flush()
    try:
        pdf = await asyncio.to_thread(
            changes.marked_up, session.project.root, relative, sha,
            state.paths.build_dir, session.project.config.engine or "pdflatex",
            state.paths.search_env(),
        )
    except changes.ChangesError as error:
        raise HTTPException(400, str(error))
    return {"name": pdf.name, "url": f"/api/projects/{project_id}/git/changes/{pdf.name}"}


@app.post("/api/projects/{project_id}/history/changes")
async def history_changes_pdf(
    project_id: str,
    path: str = Body(...),
    sha: str = Body(...),
    document: str = Body(""),
):
    """A typeset PDF of what changed in a document since a version in
    History, by latexdiff: the project as it stood at that version's
    moment against the project now. Each file stood as its newest version
    then (`History.state_at`); a file History has never seen stood as it
    stands, and one made since stood empty, so a new chapter is marked as
    added. Answers the address the PDF is served at."""
    session = session_for(project_id)
    target = _safe(session, path)
    relative = session.project.relative(target)
    version = next(
        (found for found in session.history.versions(relative) if found.sha == sha), None,
    )
    if version is None:
        # Most often the newest version, folded into the next save made
        # within the burst window, so its row now stands for newer text.
        raise HTTPException(
            404,
            "that version was folded into a newer one as you kept writing; "
            "choose it again from History, or name a version to keep it as it is",
        )
    try:
        state = session.document_for(document or None)
    except LookupError as error:
        raise HTTPException(404, str(error))
    main = session.project.relative(state.paths.main)
    session.collab.flush()
    texts = await asyncio.to_thread(_project_texts, session)

    def run() -> Path:
        old = {name: body.encode("utf-8") for name, body in texts.items() if name.lower().endswith(".tex")}
        for name, data in session.history.state_at(version.at).items():
            if name.lower().endswith(".tex"):
                old[name] = data if data is not None else b""
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(version.at / 1000))
        return changes.marked_up_from(
            session.project.root, main, old, stamp, state.paths.build_dir,
            session.project.config.engine or "pdflatex", state.paths.search_env(),
        )

    try:
        pdf = await asyncio.to_thread(run)
    except changes.ChangesError as error:
        raise HTTPException(400, str(error))
    return {"name": pdf.name, "url": f"/api/projects/{project_id}/git/changes/{pdf.name}"}


@app.get("/api/projects/{project_id}/git/changes/{name}")
async def git_changes_file(project_id: str, name: str):
    """A marked-up PDF built above, by its name and nothing else."""
    session = session_for(project_id)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}-(?:since-[0-9a-f]{7}|at-\d{8}-\d{6})\.pdf", name):
        raise HTTPException(404, "no such file")
    for state in session.documents.values():
        path = state.paths.build_dir / "changes" / name
        if path.is_file():
            return FileResponse(path, media_type="application/pdf",
                                headers={"Cache-Control": "no-store"})
    raise HTTPException(404, "no such file")


@app.get("/api/projects/{project_id}/git/log/{sha}")
async def git_commit_patch(project_id: str, sha: str):
    """One commit's patch, which a History row opens to. The hash is
    checked for its shape before git is asked, so a range or an option
    never reaches the command line."""
    session = session_for(project_id)
    if not gitrepo.SHA.fullmatch(sha):
        raise HTTPException(400, "that is not a commit")
    try:
        patch = await asyncio.to_thread(gitrepo.show, session.project.root, sha)
    except gitrepo.GitError as error:
        raise HTTPException(404, str(error))
    return {"sha": sha, "patch": patch}


@app.get("/api/projects/{project_id}/git/blame")
async def git_blame(project_id: str, path: str, line: int):
    """Which commit last touched one line, for "The line you are on".

    The path goes through the fence, since blame reads a file. The text
    git blames is the editor's, when the file is open, so a line typed a
    moment ago is uncommitted rather than attributed to whatever held that
    line number on disk.
    """
    session = session_for(project_id)
    target = _safe(session, path)
    relative = session.project.relative(target)
    live = session.collab.open_texts().get(relative)
    found = await asyncio.to_thread(gitrepo.blame, session.project.root, relative, line, live)
    return {"path": relative, "blame": found}


@app.post("/api/projects/{project_id}/git/{action}")
async def git_action(
    project_id: str,
    action: str,
    message: str = Body("", embed=True),
    path: str = Body("", embed=True),
):
    session = session_for(project_id)
    root = session.project.root
    if action == "untrack":
        # Only NextTex's own files: Stop tracking is offered for the
        # preview stand-in a project committed by mistake, and a route that
        # untracked any path would be `git rm --cached` for anything.
        target = _safe(session, path)
        if not is_ours(target.name):
            raise HTTPException(400, f"{path} is not one of NextTex's own files")
        try:
            await asyncio.to_thread(
                gitrepo.stop_tracking, root, session.project.relative(target))
        except gitrepo.GitError as error:
            raise HTTPException(400, str(error))
        return {"ok": True}
    # Every one of these is a synchronous `subprocess.run` with a two minute
    # timeout, and `push` and `pull` reach the network.  Called inline they
    # stopped the whole server for as long as they took: every autosave,
    # every event stream, every collaborator's socket, on a push to a remote
    # that was not answering.  `git_status` two functions above already knew
    # this and said so in its own comment.
    try:
        if action == "commit":
            output = await asyncio.to_thread(gitrepo.commit, root, message)
            return {"ok": True, "output": output}
        if action == "push":
            return {"ok": True, "output": await asyncio.to_thread(gitrepo.push, root)}
        if action == "pull":
            output = await asyncio.to_thread(gitrepo.pull, root)
            await session.events.publish({"type": "files_changed", "paths": []})
            return {"ok": True, "output": output}
        if action == "init":
            await asyncio.to_thread(gitrepo.initialise, root)
            return {"ok": True}
    except gitrepo.GitError as error:
        raise HTTPException(400, str(error))
    raise HTTPException(404, "no such action")


@app.post("/api/projects/{project_id}/git/backup/github")
async def git_backup(
    project_id: str,
    name: str = Body(""),
    url: str = Body(""),
    token: str = Body(""),
    private: bool = Body(True),
):
    """Point a project at GitHub, either by making the repository or joining one."""
    session = session_for(project_id)
    root = session.project.root
    # The same reason as the route above, and this one was not in the
    # finding: `create_github` shells out to `gh`, which makes its own
    # network calls, so it is the slowest thing here.
    try:
        if url:
            remote = await asyncio.to_thread(gitrepo.attach_remote, root, url, token)
        else:
            remote = await asyncio.to_thread(
                gitrepo.create_github, root,
                name or session.project.config.name, private,
            )
        return {"ok": True, "remote": remote}
    except gitrepo.GitError as error:
        raise HTTPException(400, str(error))


# ---------------------------------------------------------------------------
# What the project can complete to, and what it can start from


@app.get("/api/projects/{project_id}/symbols")
async def project_symbols(project_id: str):
    """Labels, citation keys, figures and macros, for autocomplete and the
    hover; each label with the number and page its last build gave it.

    The numbers come from the build directory's `.aux` files rather than
    from the source scan, which cannot know them, and are read on every
    ask: the files are small, and the editor asks once per build.
    """
    session = session_for(project_id)
    # In a thread: even a hit walks the project to stamp it, and a miss
    # reads the files that changed. The cache holds its own lock.
    found = await asyncio.to_thread(
        session.symbols.get,
        excluded=session.project._excluded, build_dir=session.project.build_dir,
    )
    answer = found.as_dict()

    def numbers() -> dict[str, dict]:
        known: dict[str, dict] = {}
        for state in session.documents.values():
            known.update(auxlabels.read(state.paths.build_dir, state.paths.jobname))
        return known

    known = await asyncio.to_thread(numbers)
    if known:
        answer["labels"] = [
            {**label, **known[label["name"]]} if label.get("name") in known else label
            for label in answer["labels"]
        ]
    # The bibliography styles this TeX has, for `\bibliographystyle{}`:
    # a property of the machine rather than the project, carried here
    # because this is the one payload the editor already refetches.  The
    # walk is once per process and off the loop the first time.
    answer["styles"] = await asyncio.to_thread(texstyles.installed)
    return answer


TEMPLATES = venues.ROOT


# What a template is beyond its files is in its own `template.toml`, read
# by `nexttex/venues.py`: which file leads, and whether the New button's
# blank `main.tex`, empty `references.bib` and `figures/` belong with it.
def template_lead(name: str) -> str:
    template = venues.get(name)
    return template.lead if template else "main.tex"


def template_scaffolds(name: str) -> bool:
    template = venues.get(name)
    return template.scaffold if template else True


@app.get("/api/templates")
async def list_templates():
    """Every template in the chooser's order, each with the TeX Live
    packages it needs that this TeX lacks (`null` when there is no
    kpsewhich to ask), and the guides to the venues NextTex cannot ship.
    The TeX is asked once, off the loop, and again after an install."""
    def listing() -> dict:
        return {
            "templates": [t.as_dict(venues.missing(t)) for t in venues.templates()],
            "guides": [g.as_dict() for g in venues.guides()],
        }
    return await asyncio.to_thread(listing)


@app.post("/api/projects/{project_id}/template")
async def load_template(project_id: str, name: str = Body("basic", embed=True)):
    """Fill a blank project with something to start writing in.

    Refuses to touch a document that has anything in it: this is for the
    first minute of a project, not a way to lose an afternoon's work.
    """
    session = session_for(project_id)
    source = TEMPLATES / name
    if ".." in name or "/" in name or "\\" in name or venues.get(name) is None:
        raise HTTPException(404, "no such template")
    lead = template_lead(name)

    # Into the document on screen when there is one, and into a fresh file
    # named as the template names its lead when the folder has no document
    # yet, which is the state a project made from the New button is in
    # until this runs.
    document = session.visible_document
    main = document.paths.main if document else session.project.root / lead
    if main.exists():
        body = main.read_text(encoding="utf-8", errors="replace")
        body = body.split("\\begin{document}", 1)[-1]
        body = body.rsplit("\\end{document}", 1)[0]
        if body.strip():
            raise HTTPException(
                400,
                "this document already has something in it; "
                "the template would overwrite it",
            )

    written: list[str] = []
    for path in venues.files(name):
        relative = path.relative_to(source)
        # The template's lead document becomes *this* project's first
        # document, whatever it is called.
        target = main if relative.as_posix() == lead else session.project.root / relative
        if target.exists() and target.stat().st_size > 0 and target != main:
            continue          # never overwrite a file the writer already has
        target.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8")
        if target.exists():
            session.record_version(
                target, target.read_text(encoding="utf-8", errors="replace"),
                by="you", why="before the template was loaded",
            )
        write_atomically(target, text)
        session.mark_written(target)
        session.record_version(target, text, by="you", why=f"loaded the {name} template")
        session.collab.ingest(session.project.relative(target), text)
        written.append(session.project.relative(target))

    if template_scaffolds(name):
        (session.project.root / "figures").mkdir(exist_ok=True)
    if document is None:
        # The file the template wrote is the project's first document.
        await session.register_preview(session.project.relative(main))
    session.note_edit(main, read_text(main), None)
    # What this TeX lacks for it, so a template loaded into an existing
    # project can install them the way the New project sheet does; the
    # empty page's button and the agent column's action did not, and on a
    # fresh TinyTeX the article's first build there stopped on parskip.
    missing = await asyncio.to_thread(venues.missing, venues.get(name))
    # A build now would only say the class is missing, as the laptop's
    # acm project did for a few seconds on 29 October 2026; the install
    # the answer starts builds when it ends, whether or not it worked.
    if not missing:
        session.schedule_compile()
    await session.events.publish({"type": "files_changed", "paths": written})
    return {"ok": True, "written": written, "document": session.project.relative(main),
            "missing": missing or []}


def _project_settings(session) -> dict:
    """Everything `project_changed` carries; see `settings_payload`, which
    the session also publishes on its own when `nexttex.toml` changes."""
    return session.settings_payload()


@app.post("/api/projects/{project_id}/shell-escape")
async def allow_shell_escape(project_id: str, allow: bool = Body(..., embed=True)):
    """This machine's answer to a project that asks for `-shell-escape`.

    The project asks in its own `nexttex.toml`, which travels with it; the
    answer is kept in the install's settings, per project id, where a
    project cannot bring it along.  Allowing schedules a full build, since
    the build the writer is looking at is the one that ran without the
    flag.  Revoking is the same route with `allow: false`.
    """
    session = session_for(project_id)
    allowed = [pid for pid in SETTINGS.shell_escape_allowed if pid != project_id]
    if allow:
        allowed.append(project_id)
    SETTINGS.shell_escape_allowed = allowed
    try:
        SETTINGS.save()
    except OSError as error:
        raise HTTPException(500, f"could not save the settings: {error}")
    settings = _project_settings(session)
    await session.events.publish({"type": "project_changed", **settings})
    if allow and session.project.config.shell_escape:
        for state in list(session.documents.values()):
            spawn(
                session.compile(force_full=True, document=state.path, cause="settings"),
                "the first build with shell escape",
            )
    return settings


@app.post("/api/projects/{project_id}/settings")
async def set_project_settings(
    project_id: str,
    autocompile: bool | None = Body(None),
    markErrors: bool | None = Body(None),
    markWarnings: bool | None = Body(None),
    engine: str | None = Body(None),
    pageLimit: int | None = Body(None),
    blind: bool | None = Body(None),
    pdfa: bool | None = Body(None),
    language: str | None = Body(None),
    wordLimits: dict | None = Body(None),
    keepAllVersions: bool | None = Body(None),
    notShared: list | None = Body(None),
    notSharedDefaults: bool | None = Body(None),
    hiddenWarnings: dict | None = Body(None),
):
    """The three switches and the engine choice on the settings card, the
    two venue facts the submission panel sets, and the word limits the
    Sections drawer sets.

    Any subset: the card sends the one that changed.  The engine is one
    of `compile.ENGINES` or "" for the default; anything else is refused
    rather than written, since the value goes into a file the project
    carries to other machines.  A page limit is a whole number, 0 for
    none, and is refused outside that rather than clamped.  `wordLimits`
    is the whole table, title to words, and replaces the one kept; a table
    with a pair `project.clean_limits` would drop is refused whole.
    `keepAllVersions` is the History drawer's switch that stops the
    project's history thinning its older versions. `notShared` is the
    whole list of what a share leaves out, as `project.clean_not_shared`
    keeps it, refused whole when any entry leaves the project, and
    `notSharedDefaults` whether build folders and TeX's leftovers are left
    out too; either change is applied to the manifest at once.
    `hiddenWarnings` is the whole table of warnings each document's builds
    leave out, document to shapes, as `project.clean_hidden_warnings`
    keeps it, refused whole when a document leaves the project.
    """
    session = session_for(project_id)
    config = session.project.config
    if autocompile is not None:
        config.autocompile = bool(autocompile)
    if markErrors is not None:
        config.mark_errors = bool(markErrors)
    if markWarnings is not None:
        config.mark_warnings = bool(markWarnings)
    if engine is not None:
        if engine and engine not in ENGINES:
            raise HTTPException(400, f"unknown engine: {engine!r}")
        config.engine = engine
    if pageLimit is not None:
        if isinstance(pageLimit, bool) or not 0 <= pageLimit <= 100_000:
            raise HTTPException(400, "a page limit is a whole number, or 0 for none")
        config.page_limit = int(pageLimit)
    if blind is not None:
        config.blind = bool(blind)
    if pdfa is not None:
        config.pdfa = bool(pdfa)
    if language is not None:
        if language and language != "en" and language not in dictionaries.LANGUAGES:
            raise HTTPException(400, f"there is no word list for {language!r}")
        config.language = language
    if wordLimits is not None:
        kept = clean_limits(wordLimits)
        if kept is None or len(kept) != len(wordLimits):
            raise HTTPException(
                400, "a word limit is a heading's title and a whole number of words",
            )
        config.word_limits = kept
    if keepAllVersions is not None:
        config.keep_all_versions = bool(keepAllVersions)
    sharing_moved = False
    if notShared is not None:
        kept = clean_not_shared(notShared)
        if kept is None:
            raise HTTPException(
                400, "an entry is a name, a folder or a pattern inside the project",
            )
        sharing_moved = kept != config.not_shared
        config.not_shared = kept
    if notSharedDefaults is not None:
        sharing_moved = sharing_moved or bool(notSharedDefaults) != config.not_shared_defaults
        config.not_shared_defaults = bool(notSharedDefaults)
    if hiddenWarnings is not None:
        kept = clean_hidden_warnings(hiddenWarnings)
        if kept is None:
            raise HTTPException(
                400, "a hidden warning is a document in the project and the words of a warning",
            )
        config.hide_warnings = kept
        for document in kept:
            session.hide_now(document)
    try:
        config.save(session.project.root)
    except OSError as error:
        raise HTTPException(500, f"could not save the project settings: {error}")
    if sharing_moved:
        # Applied now rather than at the next open: a folder put on the
        # list must stop syncing while the writer is looking at it.
        session.collab.adopt()
        session.collab.flush()
    settings = _project_settings(session)
    await session.events.publish({"type": "project_changed", **settings})
    return settings


# ---------------------------------------------------------------------------
# Compiling and the PDF


#: What a browser may say asked for a build.
BUILD_CAUSES = {"open", "rebuild", "page"}


@app.post("/api/projects/{project_id}/compile")
async def compile_now(
    project_id: str,
    full: bool = Body(False, embed=True),
    document: str = Body("", embed=True),
    clean: bool = Body(False, embed=True),
    cause: str = Body("rebuild", embed=True),
):
    """Build one document now.

    An empty `document` means the main one, which is what every caller
    written before a project could have several sends.  `clean` removes
    the document's build files first; Rebuild everything sends it.
    `cause` is what asked, for the diagnostics log: `open` from opening a
    project, `rebuild` from the button, `page` from a typeset page window.
    """
    if cause not in BUILD_CAUSES:
        raise HTTPException(400, f"{cause!r} is not a build cause")
    session = session_for(project_id)
    try:
        if document and document not in session.documents:
            raise HTTPException(404, "This document is no longer being previewed.")
        if cause == "rebuild":
            session.web_previews.rebuild_if_watched(document or session.visible)
        result = await session.compile(
            force_full=full, document=document or None, clean=clean, cause=cause,
        )
        state = session.document_for(document)
    except LookupError as error:
        # An empty main.tex is a project with no document yet. This was a
        # 500, which every open of such a project sent.
        raise HTTPException(404, str(error))
    # The payload the build already made and published, unless a newer
    # build has replaced it, in which case this one's is made again, off
    # the loop.
    if state.last_payload is not None and state.last_result is result:
        return state.last_payload
    return await session.client_payload(result, state.path)


@app.get("/api/projects/{project_id}/documents")
async def list_documents(project_id: str):
    """What is previewed, what could be, and which document reads what.

    The `owners` map goes to the browser so the editor can mark the right
    preview stale on a keystroke rather than waiting for the server to say
    so a debounce later.
    """
    session = session_for(project_id)
    return {**session.documents_payload(), "autocompile": session.project.config.autocompile}


@app.post("/api/projects/{project_id}/previews")
async def add_preview(request: Request, project_id: str, path: str = Body(..., embed=True)):
    """Preview the document a file belongs to, and bring it in front."""
    session = session_for(project_id)
    target = _safe(session, path)
    if target.suffix.lower() not in (".tex", ".ltx") or not target.is_file():
        raise HTTPException(400, "only a .tex file in the project can be previewed")
    before = set(session.documents)
    try:
        state = await session.follow(path)
    except LookupError as error:
        raise HTTPException(404, str(error))
    except ValueError as error:
        raise HTTPException(409, str(error))
    if state.path not in before:
        spawn(session.compile(document=state.path, cause="preview"),
              "the first build of a new preview")
    principal = current_principal(request)
    payload = session.documents_payload()
    if principal is not None and principal.is_user:
        get_context().auth.set_preference(
            principal.id,
            f"project:{project_id}",
            "previews",
            {"visible": state.path, "previews": payload.get("previews", [])},
        )
        payload["visible"] = state.path
    return {**payload, "document": state.path}


@app.delete("/api/projects/{project_id}/previews")
async def remove_preview(request: Request, project_id: str, path: str):
    session = session_for(project_id)
    try:
        await session.unregister_preview(path)
    except ValueError as error:
        raise HTTPException(409, str(error))
    payload = session.documents_payload()
    principal = current_principal(request)
    if principal is not None and principal.is_user:
        get_context().auth.set_preference(
            principal.id,
            f"project:{project_id}",
            "previews",
            {"visible": payload.get("visible", ""), "previews": payload.get("previews", [])},
        )
    return payload


@app.post("/api/projects/{project_id}/editor")
async def editor_state(project_id: str, state: dict = Body(...)):
    session_for(project_id).set_editor_state(state)
    return {"ok": True}


def _pdf_etag(jobname: str, mtime_ns: int, size: int) -> str:
    # Jobnames distinguish documents behind the same route. Escape them so
    # Unicode, spaces and literal percent signs have distinct ASCII tags.
    return f'W/"{url_quote(jobname, safe="")}-{mtime_ns}-{size}"'


@app.get("/api/projects/{project_id}/pdf")
async def get_pdf(project_id: str, request: Request, document: str = ""):
    session = session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "This document is no longer being previewed.")
    state = _document(session, document)
    # While a build runs, the last one's PDF waits under another name so a
    # fatal error cannot delete it (`ProjectPaths.kept_pdf`), and it is
    # still the page to show.
    pdf = state.paths.shown_pdf()
    if pdf is None:
        raise HTTPException(404, "nothing has been built yet")
    # An ETag from the file's own mtime and size means PDF.js re-fetches
    # only when the document actually changed, which matters when a build
    # runs every time typing pauses.
    stat = pdf.stat()
    etag = _pdf_etag(state.paths.jobname, stat.st_mtime_ns, stat.st_size)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    data = await _whole_pdf(pdf, stat)
    if data is None:
        return Response(status_code=503, headers={"Retry-After": "1"})
    return Response(
        content=data, media_type="application/pdf",
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


def _attachment(filename: str) -> str:
    """A Content-Disposition for a download, spelt the way `FileResponse`
    spells its `filename=`: quoted when it is plain ASCII, and in the
    `filename*` form otherwise, so a document called after its author's
    name survives the header intact."""
    from urllib.parse import quote

    quoted = quote(filename)
    if quoted != filename:
        return f"attachment; filename*=utf-8''{quoted}"
    return f'attachment; filename="{filename}"'


async def _whole_pdf(pdf: Path, stat: os.stat_result) -> bytes | None:
    """The PDF's bytes, or None while a build is writing it.

    Read whole, not streamed.  The engine writes the PDF in place, in the
    build directory, truncating the same inode, so a `FileResponse` that
    took its Content-Length from a stat and then streamed the file could
    be overtaken by a build and end short, which Starlette raises on as
    "Response content shorter than Content-Length" and the browser sees
    as a failed fetch over a document that was fine.

    Three checks, because the engine's writing has two shapes.  A build
    that lands during the read moves the mtime or the size between the
    stat the caller took and the one taken here.  A build that is between
    pages moves nothing: pdfTeX ships pages out in bursts and idles while
    the next one typesets, so all three measurements can agree on a file
    that is half a document.  What every finished PDF has and no
    half-written one does is the `%%EOF` the engine writes last.  Either
    way the honest answer is "not this instant" rather than a fragment;
    the browser fetches again on the build's `compile_done` regardless.

    A thesis is tens of megabytes at most and this runs once per build,
    so the whole file in memory for the length of one response is a price
    worth the certainty.
    """
    data = await asyncio.to_thread(pdf.read_bytes)
    try:
        after = pdf.stat()
    except OSError:
        return None
    if (
        after.st_mtime_ns != stat.st_mtime_ns
        or after.st_size != stat.st_size
        or len(data) != stat.st_size
        or not data.rstrip().endswith(b"%%EOF")
    ):
        return None
    return data


_PDF_VERSION_CHANGED = "The PDF has changed. Try again on the current preview."


def _pdf_map_version(paths: ProjectPaths, pdf: Path, etag: str) -> tuple[list[int], list[int]] | None:
    version = file_stamp(pdf)
    if version is None:
        raise HTTPException(409, _PDF_VERSION_CHANGED)
    _, _, size, mtime_ns, _ = version
    if _pdf_etag(paths.jobname, mtime_ns, size) != etag:
        raise HTTPException(409, _PDF_VERSION_CHANGED)
    mapping = file_stamp(paths.kept_synctex if pdf == paths.kept_pdf else paths.synctex)
    return (version, mapping) if mapping is not None else None


@app.get("/api/projects/{project_id}/synctex/inverse")
async def synctex_inverse(
    project_id: str, page: int, x: float, y: float, document: str = "", pdf_etag: str | None = None,
):
    """PDF click to source position."""
    session = session_for(project_id)
    paths = _document(session, document, pinned=True).paths

    def lookup() -> synctex.SourcePosition | None:
        pdf = paths.mapped_pdf()
        before = _pdf_map_version(paths, pdf, pdf_etag) if pdf_etag is not None else None
        if pdf_etag is not None and before is None:
            return None
        position = synctex.pdf_to_source(
            pdf, page, x, y, session.project.root,
            shadow_main=paths.shadow, main_file=paths.main, base=paths.workdir,
        )
        # Quick input writes at this position. Check the pair again because
        # another build can replace either file while SyncTeX is reading.
        if pdf_etag is not None and (
            paths.mapped_pdf() != pdf or _pdf_map_version(paths, pdf, pdf_etag) != before
        ):
            raise HTTPException(409, _PDF_VERSION_CHANGED)
        return position

    # A synctex query on a thesis-sized .synctex.gz is not free, and this
    # runs on every double-click in the preview.
    position = await asyncio.to_thread(lookup)
    if position is None:
        return {"found": False}
    if position.citation:
        # A bibliography entry: no source to show, but the key, so the
        # preview can open the paper. See `synctex.citation_at`.
        return {"found": False, "citation": position.citation}
    try:
        relative = session.project.relative(position.file)
    except ValueError:
        return {"found": False}
    return {"found": True, "file": relative, "line": position.line,
            "column": position.column}


@app.get("/api/projects/{project_id}/synctex/forward")
async def synctex_forward(
    project_id: str, path: str, line: int, column: int = 0, document: str = ""
):
    """Source position to places on the page."""
    session = session_for(project_id)
    state = _document(session, document, pinned=True)
    target = _safe(session, path)
    pdf = state.paths.mapped_pdf()
    positions = await asyncio.to_thread(
        synctex.source_to_pdf,
        pdf, target, line, session.project.root, column,
        base=state.paths.workdir,
    )
    # A scoped build compiled the stand-in main file, and its .synctex.gz
    # names that and never the real one, so asking about main.tex answered
    # nothing for the whole of a chapter-scoped session.  Asked first and
    # fallen back to rather than decided by the shadow's presence: the
    # shadow stays on disk after a later full build whose map does not
    # know it.  The line moves down past the directive the shadow inserted.
    shadow = state.paths.shadow
    if not positions and target == state.paths.main and shadow.is_file():
        shifted = synctex.to_shadow_line(
            line, synctex.shadow_shift(shadow, state.paths.main)
        )
        positions = await asyncio.to_thread(
            synctex.source_to_pdf,
            pdf, shadow, shifted, session.project.root, column,
            base=state.paths.workdir,
        )
    return {"positions": [
        {"page": p.page, "x": p.x, "y": p.y, "width": p.width, "height": p.height}
        for p in positions
    ]}


@app.get("/api/projects/{project_id}/words")
async def words(
    project_id: str,
    path: str = "",
    scope: str = "file",
    first: int = 0,
    last: int = 0,
):
    """A word count that ignores markup, from texcount.

    Counting words in a .tex file with a regular expression counts control
    sequences and maths as prose, which is wrong by thousands on a thesis.
    texcount complains about a preamble it cannot parse and still counts
    correctly, so its warnings go to stderr and are ignored.

    `first` and `last` are 1-based inclusive lines, and they are how a
    selection and a section are counted. Counting those in the browser
    would have been easy and wrong: a second counter that disagrees with
    this one by a few percent on the same prose is worse than no second
    scope, because the writer has no way to tell which of the two numbers
    is the one their supervisor will get.
    """
    session = session_for(project_id)
    if not _texcount():
        return {"words": None, "scope": scope}
    argv = ["texcount", "-q", "-total", "-1", "-sum"]
    chosen: list[str] | None = None
    if first and last and path:
        source = _safe(session, path)
        try:
            lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return {"words": None, "scope": scope}
        chosen = lines[max(first - 1, 0):max(last, 0)]
        if not chosen:
            return {"words": 0, "scope": scope}
        # A selection or a section is counted from its text, so its text
        # is the key.
        key: tuple = ("text", wordcount.text_key("\n".join(chosen)))
    elif scope == "document":
        state = _document(session)
        main_file = state.paths.main
        argv += ["-inc", str(main_file)]
        read = sorted(session.deps.reachable([state.path]))
        files = [main_file] + [session.project.root / name for name in read]
        key = ("document", str(main_file),
               await asyncio.to_thread(wordcount.stamps, files))
    else:
        if not path:
            return {"words": None, "scope": scope}
        target = _safe(session, path)
        argv.append(str(target))
        key = ("file", str(target), wordcount.stamps([target]))

    def count() -> int | None:
        slice_file: Path | None = None
        if chosen is not None:
            # texcount reads a file, so the range becomes one. In the build
            # directory rather than the project: it is already excluded
            # from the tree, the watcher and every walk, so a temporary
            # file there cannot appear in front of the writer or in a share.
            session.project.build_dir.mkdir(parents=True, exist_ok=True)
            slice_file = session.project.build_dir / f".words-{uuid.uuid4().hex}.tex"
            slice_file.write_text("\n".join(chosen) + "\n", encoding="utf-8")
        try:
            out = subprocess.run(
                argv + ([str(slice_file)] if slice_file is not None else []),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                cwd=session.project.root,
            ).stdout
        finally:
            if slice_file is not None:
                slice_file.unlink(missing_ok=True)
        for line in out.splitlines():
            digits = line.strip()
            if digits.isdigit():
                return int(digits)
        return None

    try:
        # In a thread: texcount over a whole thesis takes seconds, and on
        # the loop it holds up every autosave and every streamed token.
        # Remembered while the files it read are unchanged, and never run
        # twice at once for the same question (`nexttex/wordcount.py`).
        total = await session.word_counts.get(key, lambda: asyncio.to_thread(count))
    except (OSError, subprocess.SubprocessError):
        return {"words": None, "scope": scope}
    return {"words": total, "scope": scope}


@functools.lru_cache(maxsize=1)
def _texcount() -> str | None:
    """Where texcount is, looked for once. The route asked PATH on every
    count, on the loop; a TeX installed while the server runs is found at
    the next start, as the engines are."""
    return shutil.which("texcount")


@app.get("/api/projects/{project_id}/lint")
async def lint(project_id: str, path: str):
    """chktex findings for one `.tex` file, and `bibcheck`'s for a `.bib`:
    what is wrong without a compile.

    The `.bib` case reads the file and the documents from the session, the
    open ones winning over the disk, because the editor asks again after
    the last keystroke settles and the flush is on its own debounce; a
    check that read the disk would keep showing the row the writer just
    fixed.  Which keys the documents cite comes from `usage.cited_keys`,
    None when a `\\nocite{*}` makes every entry cited.
    """
    session = session_for(project_id)
    target = _safe(session, path)
    if target.suffix.lower() == ".bib":
        live = session.collab.open_texts()
        texts = await asyncio.to_thread(_project_texts, session)
        texts.update({name: body for name, body in live.items() if name in texts})
        relative = session.project.relative(target)
        text = texts.get(relative)
        if text is None:
            return {"diagnostics": []}
        sources = {name: body for name, body in texts.items() if name.lower().endswith(".tex")}
        rows = await asyncio.to_thread(
            lambda: bibcheck.check(text, relative, usage.cited_keys(sources)),
        )
        return {"diagnostics": rows}
    # What a copy editor would mark, read over the whole project's prose,
    # whether or not chktex is here: `nexttex/consistency.py`.
    style: list[dict] = []
    if target.suffix.lower() == ".tex":
        live = session.collab.open_texts()
        texts = await asyncio.to_thread(_project_texts, session)
        texts.update({name: body for name, body in live.items() if name in texts})
        relative = session.project.relative(target)
        style = await asyncio.to_thread(consistency.check, texts, relative)
    if not shutil.which("chktex"):
        return {"diagnostics": style}
    rcfile = Path(__file__).resolve().parent.parent / ".chktexrc"
    # `-I0` is the fix and `%f` is the guard.
    #
    # chktex follows \input and \include by default, so asking it about
    # main.tex asked it about the whole dissertation -- and this route then
    # stamped the requested path onto every finding, because the format
    # captured no filename.  A warning at line 34 of a chapter was reported
    # as line 34 of main.tex, which on a real document is a comment banner.
    # That is where the underlined comments came from: chktex does not lint
    # inside comments, so a decorated comment was always misattribution.
    #
    # This route is per-file -- it runs on whichever tab is open -- so `-I0`
    # is the answer that matches it: a chapter's warnings appear when that
    # chapter is open.  `%f` is then read only to discard anything chktex
    # attributes elsewhere, so a future change to these flags cannot quietly
    # bring the bug back.
    argv = ["chktex", "-q", "-I0", "-f", "%f:%l:%c:%k:%n:%m\n"]
    if rcfile.exists():
        argv += ["-l", str(rcfile)]
    argv.append(str(target))
    try:
        out = await asyncio.to_thread(
            lambda: subprocess.run(
                argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                cwd=session.project.root,
            ).stdout
        )
    except (subprocess.SubprocessError, OSError):
        return {"diagnostics": style}
    diagnostics = []
    for row in out.splitlines():
        # Six fields, and the message is whatever is left -- it contains
        # colons routinely.  A filename with a colon in it would split
        # wrongly and then fail the containment check below, which drops the
        # row: the safe direction for a guard to fail in.
        parts = row.split(":", 5)
        if len(parts) != 6:
            continue
        found_in, line, column, kind, number, message = parts
        if not line.isdigit():
            continue
        try:
            where = (session.project.root / found_in).resolve()
            where.relative_to(session.project.root.resolve())
        except (OSError, ValueError):
            continue
        if where != target.resolve():
            continue
        found = {
            "severity": "warning" if kind.strip().lower() == "warning" else "info",
            "message": message.strip(),
            "file": path,
            "line": int(line),
            "column": int(column) if column.isdigit() else None,
            "source": "chktex",
        }
        # The number was parsed and thrown away, and it is the only thing
        # that says which warning this is: chktex's own text is written for
        # somebody who already knows TeX, and it sits in the same drawer as
        # a LaTeX error that says what went wrong and what to type instead.
        said = lint_explain.explain(number.strip())
        if said:
            found["explain"] = said
        diagnostics.append(found)
    return {"diagnostics": diagnostics + style}


# ---------------------------------------------------------------------------
# The agent


#: How much of a selection is worth sending. A writer who selects a whole
#: chapter and asks "tighten this" means it, but the model does not need
#: every line to know what was meant, and the turn should not fail because
#: the passage did not fit.
SELECTION_LINES = 200
SELECTION_CHARS = 24_000


def _selected_context(selection: dict | None) -> str:
    """What the writer had highlighted, as a preamble for the model.

    Sent with the question rather than left for the `editor_state` tool to
    fetch. The tool is still there and still right for "put this here", but
    a tool is only read if the model decides to call one, and somebody who
    selects a paragraph and types "make this shorter" has already said what
    they mean. Waiting to be asked lost that.

    The file and the line numbers go in with the text, because an edit needs
    somewhere to land.
    """
    if not selection:
        return ""
    text = str(selection.get("text") or "")
    if not text.strip():
        return ""
    name = str(selection.get("file") or "the open file")
    first = selection.get("fromLine")
    last = selection.get("toLine")

    lines = text.split("\n")
    dropped = 0
    if len(lines) > SELECTION_LINES:
        dropped = len(lines) - SELECTION_LINES
        lines = lines[:SELECTION_LINES]
        text = "\n".join(lines)
    if len(text) > SELECTION_CHARS:
        text = text[:SELECTION_CHARS]
        dropped = max(dropped, 1)

    where = (
        f"{name}, lines {first}\u2013{last}"
        if isinstance(first, int) and isinstance(last, int) and last != first
        else f"{name}, line {first}" if isinstance(first, int) else name
    )
    tail = f"\n[\u2026and {dropped} more lines, not shown]" if dropped else ""
    return (
        "The writer has this passage selected in the editor "
        f"({where}). Their question is most likely about it.\n"
        f"<selection>\n{text}{tail}\n</selection>"
    )


@app.post("/api/projects/{project_id}/agent/attachment")
async def agent_attachment(project_id: str, file: UploadFile = File(...)):
    """Take one file the writer pasted, dropped or picked for a question:
    a document, a picture or a text file, the kinds in
    `attachments.SUFFIXES`.

    The bytes go on disk and the question carries the path, for the reason
    written at the top of `nexttex/attachments.py`: the agent already reads
    files from disk, that path is the one section 27 hardened, and the
    transcript ends up recording a filename rather than a megabyte of
    base64. A file the model cannot read as it is gets a companion it can,
    its text or a PNG, written beside it.
    """
    session = session_for(project_id)
    suffix = attachments.suffix_for(file.filename or "", file.content_type or "")
    if suffix is None:
        raise HTTPException(
            400,
            f"{Path(file.filename or 'That file').name} cannot go with a question. "
            "The agent takes documents (PDF, Word, Excel, PowerPoint), "
            "pictures and text files such as Markdown and Python.",
        )
    kind = attachments.SUFFIXES[suffix]
    limit = attachments.LIMITS[kind]
    noun = {"picture": "That picture", "document": "That document"}.get(kind, "That file")
    # Asked before the read where the header offers an answer. Reading a
    # file into memory and then measuring it is the wrong order for the one
    # case the limit exists for.
    declared = getattr(file, "size", None)
    if declared is not None and declared > limit:
        raise HTTPException(
            413,
            f"{noun} is {declared // (1024 * 1024)} MB, and the agent "
            f"takes up to {limit // (1024 * 1024)}.",
        )
    data = await file.read()
    if not data:
        raise HTTPException(400, "That file is empty.")
    if len(data) > limit:
        raise HTTPException(
            413,
            f"{noun} is {len(data) // (1024 * 1024)} MB, and the agent "
            f"takes up to {limit // (1024 * 1024)}.",
        )
    path, name = await asyncio.to_thread(
        attachments.keep, session.project.state_dir, data, suffix, file.filename or ""
    )
    return {"path": path, "name": name, "bytes": len(data)}


@app.post("/api/projects/{project_id}/agent/ask")
async def agent_ask(
    project_id: str,
    request: Request,
    prompt: str = Body(..., embed=True),
    selection: dict | None = Body(None, embed=True),
    attached: list[str] | None = Body(None, embed=True),
    files: list[str] | None = Body(None, embed=True),
    conversationId: str | None = Body(None, embed=True),
):
    session = session_for(project_id)
    principal = current_principal(request)
    ctx = get_context()
    effective = ctx.web_agent.resolve_llm_config(principal, SETTINGS)

    # Apply layered LLM credentials cleanly without leaking personal keys onto shared state.
    if effective.source in ("personal", "lab") and effective.provider == "openai":
        try:
            await session.ensure_openai_agent(
                api_key=effective.api_key if effective.source == "lab" else "",
                base_url=effective.base_url if effective.source == "lab" else "",
                model=effective.model,
            )
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        setter = getattr(session.agent, "set_turn_credentials", None)
        if callable(setter):
            setter(
                api_key=effective.api_key,
                base_url=effective.base_url,
                model=effective.model,
            )

    session.start_agent_pump()
    active_conv_id = ""
    if principal is not None and (principal.is_user or conversationId):
        _ensure_project_in_db(project_id)
        try:
            if conversationId:
                conv = ctx.web_agent.get_conversation(project_id, conversationId, principal)
                ctx.web_agent.set_active_conversation(project_id, conv.id, principal)
            else:
                conv = ctx.web_agent.get_active_conversation(project_id, principal)
            tpath = ctx.web_agent.transcript_path(session.project.state_dir, conv)
        except WebAgentError as exc:
            raise HTTPException(exc.status, str(exc))
        active_conv_id = conv.id

        def _save_prev(prev_id: str, meta: dict) -> None:
            try:
                prev_row = ctx.db.query_one(
                    "SELECT c.*, '' AS creator_name FROM agent_conversations c WHERE c.project_id = ? AND c.id = ?",
                    (project_id, prev_id),
                )
                if prev_row is not None:
                    from texbang.web_agent_manager import _row_to_conversation
                    ctx.web_agent.save_meta(session.project.state_dir, _row_to_conversation(prev_row), meta)
            except Exception:
                pass

        def _save_curr(meta: dict) -> None:
            ctx.web_agent.save_meta(session.project.state_dir, conv, meta)
            ctx.web_agent.touch_conversation(conv.id)

        try:
            await session.prepare_conversation_turn(
                conv_id=conv.id,
                transcript_path=tpath,
                load_meta=lambda: ctx.web_agent.load_meta(session.project.state_dir, conv),
                save_prev_meta=_save_prev,
                save_curr_meta=_save_curr,
                turn_meta={
                    "userId": principal.id,
                    "userName": principal.display_name,
                    "conversationId": conv.id,
                    "visibility": conv.visibility,
                    "privateFor": principal.id if conv.visibility == "private" and principal.is_user else "",
                },
            )
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
    # Recorded as well as sent, so `editor_state` answers with what was true
    # when the question was asked rather than with whatever the 400 ms
    # cursor debounce had last managed to deliver.
    if selection and str(selection.get("text") or "").strip():
        session.note_selection(selection)
    # The files the writer attached, and the project files they dragged from
    # the tree, named above the question in the same preamble the selection
    # uses. `turn_start` does not carry it, so the conversation on screen
    # shows what was typed rather than the question with a list of paths
    # stapled to it; the chips under the composer are what says a file went
    # with it.
    #
    # Neither list is trusted: each is strings out of an HTTP body, and the
    # one thing it must not become is a way to make the agent read an
    # arbitrary path. An attachment is found by its base name in the
    # attachment directory and named by the path rebuilt from it; a project
    # file goes through the same fence every file route uses, and one
    # outside the project, a control file or a missing one is dropped.
    state_dir = session.project.state_dir
    given = await asyncio.to_thread(attachments.attached, state_dir, list(attached or []))
    resolved: list[tuple[Path, str]] = []
    for name in files or []:
        if not isinstance(name, str) or not name.strip():
            continue
        try:
            target = session.project.resolve(name)
            relative = session.project.relative(target)
        except (PermissionError, OSError, ValueError):
            continue
        if is_control_path(Path(relative)) or not target.exists():
            continue
        resolved.append((target, relative))
    pointed = await asyncio.to_thread(
        attachments.pointed, state_dir, session.project.root, resolved[: attachments.MOST]
    )
    paths = [item.path for item in given]
    preamble = _selected_context(selection)
    note = attachments.sentence(given, pointed)
    if note:
        preamble = f"{note}\n\n{preamble}" if preamble else note
    # A `/` naming a reusable prompt: the file's text goes ahead of the
    # prompt in the context, once, here, so both providers get it and the
    # transcript keeps the line the writer typed.
    named, remainder = prompts.expand(prompt, await asyncio.to_thread(prompts.available, session.project.root))
    if named is not None:
        instruction = prompts.instruction(named, remainder)
        preamble = f"{instruction}\n\n{preamble}" if preamble else instruction
    try:
        await session.agent.ask(prompt, context=preamble)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    out = {"ok": True, "attached": paths, "files": [item.path for item in pointed]}
    if active_conv_id:
        out["conversationId"] = active_conv_id
    return out


@app.get("/api/projects/{project_id}/agent/transcript")
async def agent_transcript(project_id: str, request: Request, convId: str | None = None):
    """The live conversation's rows, for a tab told that a past one was
    continued: what opening the project returns, without the rest."""
    session = session_for(project_id)
    principal = current_principal(request)
    if principal is not None and (principal.is_user or convId):
        ctx = get_context()
        _ensure_project_in_db(project_id)
        try:
            conv = (
                ctx.web_agent.get_conversation(project_id, convId, principal)
                if convId
                else ctx.web_agent.get_active_conversation(project_id, principal)
            )
            tpath = ctx.web_agent.transcript_path(session.project.state_dir, conv)
        except WebAgentError as exc:
            raise HTTPException(exc.status, str(exc))
        tr = session.transcript_for(conv.id, tpath)
        items = await asyncio.to_thread(tr.items)
        busy = bool(session.agent.busy and getattr(session, "_loaded_conv_id", "") in ("", conv.id))
        return {"items": items, "busy": busy, "conversationId": conv.id}
    items = await asyncio.to_thread(session.transcript.items)
    return {"items": items, "busy": bool(session.agent.busy)}


@app.get("/api/projects/{project_id}/agent/archives")
async def agent_archives(project_id: str):
    """The conversations filed away by "New conversation", newest first."""
    session = session_for(project_id)
    return {"archives": await asyncio.to_thread(session.transcript.archives)}


@app.get("/api/projects/{project_id}/agent/archives/{name}")
async def agent_archive(project_id: str, name: str):
    """One past conversation, read-only.

    The name is checked against the shape `archive()` writes before
    anything is opened, so this cannot be pointed at another file.
    """
    session = session_for(project_id)
    items = await asyncio.to_thread(session.transcript.archived, name)
    if items is None:
        raise HTTPException(404, "no such conversation")
    return {"name": name, "items": items}


@app.post("/api/projects/{project_id}/agent/archives/{name}/rename")
async def agent_archive_rename(project_id: str, name: str, title: str = Body(..., embed=True)):
    """Name a past conversation; an empty name goes back to the one made
    from its first question."""
    session = session_for(project_id)
    if len(title) > 200:
        raise HTTPException(400, "a conversation's name is at most 80 characters")
    named = await asyncio.to_thread(session.transcript.rename_archive, name, title)
    if named is None:
        raise HTTPException(404, "no such conversation")
    return {"name": name, "conversation": named}


@app.delete("/api/projects/{project_id}/agent/archives/{name}")
async def agent_archive_delete(project_id: str, name: str):
    """Delete NextTex's record of a past conversation.

    Only NextTex's: Claude Code keeps its own copy of the session until it
    clears it, and the panel's confirm says so.
    """
    session = session_for(project_id)
    try:
        deleted = await asyncio.to_thread(session.transcript.delete_archive, name)
    except TranscriptError as failure:
        raise HTTPException(409, f"The conversation could not be deleted: {failure}")
    if not deleted:
        raise HTTPException(404, "no such conversation")
    return {"ok": True}


@app.post("/api/projects/{project_id}/agent/archives/{name}/continue")
async def agent_archive_continue(project_id: str, name: str):
    """Make a past conversation the live one, filing the current one away.

    Refused while a turn runs, as "New conversation" is. `remembered` says
    whether the model's own memory is expected back; without it the next
    question is pointed at the conversation's record.
    """
    session = session_for(project_id)
    try:
        answer = await session.continue_conversation(name)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except TranscriptError as failure:
        raise HTTPException(409, f"The conversation could not be continued: {failure}")
    if answer is None:
        raise HTTPException(404, "no such conversation")
    return {"ok": True, **answer}


@app.post("/api/projects/{project_id}/agent/reset")
async def agent_reset(project_id: str):
    """Put this conversation away and start an empty one.

    Refused while a turn is running rather than interrupting it first: the
    interrupt is asynchronous, and tearing the client down while an answer
    is still arriving is the failure the model switch already defers around.
    The button is disabled in the meantime, so this is the second line.
    """
    session = session_for(project_id)
    try:
        archived = await session.file_conversation()
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except TranscriptError as failure:
        # The conversation is still there, so saying it was cleared would
        # be a lie the panel then acts on: it empties itself and the next
        # thing said is appended to the end of the old record.
        raise HTTPException(
            409, f"The conversation could not be filed away: {failure}"
        )
    # Every tab, so a second one is not left holding a conversation the
    # server has filed away and can no longer answer for.
    await session.events.publish({"type": "conversation_reset"})
    return {"ok": True, "archived": archived}


@app.post("/api/projects/{project_id}/agent/mode")
async def agent_mode(project_id: str, mode: str = Body(..., embed=True)):
    """Move the permission control, which has three positions now.

    Was `/agent/auto` with a boolean, which could not express both of the
    quiet positions the writer asked for. The agent validates the name
    itself, because this is a string out of an HTTP body and the quietest
    position is not somewhere to arrive by typo.
    """
    session = session_for(project_id)
    setter = getattr(session.agent, "set_mode", None)
    if not callable(setter):
        raise HTTPException(400, "this agent does not ask permission")
    try:
        setter(mode)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    # `auto` travels alongside for one version, so a tab that has not been
    # reloaded does not read a control it does not understand as no fence.
    await session.events.publish({
        "type": "agent_settings", "mode": mode, "auto": mode != "ask",
    })
    return {"mode": mode, "auto": mode != "ask"}


@app.post("/api/projects/{project_id}/agent/permission")
async def agent_permission(
    project_id: str,
    request: Request,
    id: str = Body(...),
    decision: str = Body(...),
):
    if decision not in {"allow", "always", "conversation", "deny"}:
        raise HTTPException(
            400, "decision must be allow, always, conversation or deny"
        )
    session = session_for(project_id)
    principal = current_principal(request)
    turn_meta = getattr(session, "_active_turn_meta", None)
    if turn_meta and principal is not None and principal.is_user:
        initiator_id = str(turn_meta.get("userId") or "")
        visibility = str(turn_meta.get("visibility") or "shared")
        if visibility == "private" and initiator_id and principal.id != initiator_id:
            raise HTTPException(
                403,
                "Only the owner of this private conversation can answer its permission cards.",
            )
        if initiator_id and principal.id != initiator_id and not principal.is_admin:
            role = get_context().projects.role_for(project_id, principal.id)
            if role != "owner":
                raise HTTPException(
                    403,
                    "Only the turn initiator or a project owner can answer this permission card.",
                )
    resolved = session.agent.resolve_permission(id, decision)
    if resolved:
        decided_by = principal.display_name if principal is not None and principal.is_user else ""
        session.current_transcript().note_decision(id, decision, decided_by=decided_by)
    return {"resolved": resolved}


# The models a writer can choose between.  Names, not identifiers, because
# the person picking is choosing how careful and how quick they want the
# help to be -- not which build is deployed.
# One list per provider.  A single shared list meant an OpenAI writer was
# offered a menu of Claude models, and picking one sent `claude-opus-5` to
# OpenAI -- which fails at the far end with a message about an unknown
# model rather than anything the writer could act on.
CLAUDE_MODELS = [
    {"id": "", "name": "Default", "note": "Whatever your Claude plan gives"},
    {"id": "claude-opus-5-5", "name": "Opus 5.5", "note": "The most careful"},
    {"id": "claude-sonnet-5", "name": "Sonnet 5", "note": "Quick, and good at prose"},
    {"id": "claude-haiku-4-5", "name": "Haiku 4.5", "note": "Fastest, for small edits"},
]

OPENAI_MODELS = [
    {"id": "", "name": "Default", "note": f"{OPENAI_DEFAULT_MODEL}"},
    {"id": "gpt-4o", "name": "GPT-4o", "note": "The general one"},
    {"id": "gpt-4o-mini", "name": "GPT-4o mini", "note": "Cheaper, for small edits"},
]


def _models_for(provider: str) -> list[dict]:
    return OPENAI_MODELS if provider == "openai" else CLAUDE_MODELS


def _model_is_wrong_provider(provider: str, model: str) -> bool:
    """Would this model be sent to a service that has never heard of it?

    Checked by prefix rather than by membership, because OpenAI ships
    models faster than this app is updated: an id NextTex has never seen
    is allowed through to OpenAI, but a `claude-` one is not.
    """
    if not model:
        return False
    if provider == "openai":
        return model.startswith("claude-")
    return not model.startswith("claude-")


@app.get("/api/projects/{project_id}/agent/usage")
async def agent_usage(project_id: str):
    session = session_for(project_id)
    return {
        "usage": session.agent.usage,
        "model": session.agent.model or "",
        "models": _models_for(SETTINGS.provider),
        # Whether a turn is actually running, so a browser that thinks one
        # is can find out that it is wrong.  A turn that ends without
        # saying so is the one failure this cannot detect from the event
        # stream alone -- there is nothing to detect, which is the bug.
        "busy": session.agent.busy,
        # Whether this agent approves without asking, and whether it is the
        # kind of agent that ever asks at all: the no-agent path never puts
        # a card up, so offering the switch there would promise a change
        # that does not happen.  The OpenAI provider asks about a script
        # since the backlog close-out, and has the control.
        "mode": str(getattr(session.agent, "mode", "ask")),
        "auto": bool(getattr(session.agent, "auto", False)),
        "asks": callable(getattr(session.agent, "set_mode", None)),
        # The cards waiting on an answer, so a browser that reloaded gets
        # them back rather than showing a card it cannot answer.  A reload
        # loses the card and not the turn, and the turn then waited out its
        # full ten minutes for an answer nobody could give.
        # No `getattr` default: every agent answers this now, and a
        # default here is what let three of the four not answer it.
        "pending": list(session.agent.pending_cards),
    }


@app.get("/api/projects/{project_id}/agent/session")
async def agent_session(project_id: str):
    """The Claude session behind a project: its name, remote control, how
    full the conversation is, the plan's limits, and the point at which it
    is summarized.

    `available` is false for an agent with no session of its own, the
    OpenAI provider and no agent, and the panel then shows none of it.
    A project with remote control on has its CLI started here, since
    asking is what an open project does, and remote control promises to
    be reachable while the project is open.
    """
    session = session_for(project_id)
    view = getattr(session.agent, "session_view", None)
    if view is None:
        return {"available": False}
    settings = getattr(session.agent, "session_settings", {}) or {}
    if settings.get("remote") and not session.agent.busy:
        spawn(session.agent.connect_now(), "starting a session open to remote control")
    return {"available": True, **view()}


@app.post("/api/projects/{project_id}/agent/session")
async def agent_session_set(
    project_id: str,
    name: str | None = Body(None),
    remote: bool | None = Body(None),
):
    """Rename the session, or turn its remote control on or off."""
    session = session_for(project_id)
    setter = getattr(session.agent, "set_session", None)
    if setter is None:
        raise HTTPException(400, "this agent has no session to change")
    if name is not None and len(name) > 200:
        raise HTTPException(400, "a session's name is at most 80 characters")
    await setter(name=name, remote=remote)
    return {"available": True, **session.agent.session_view()}


@app.get("/api/projects/{project_id}/pages")
async def list_pages(project_id: str):
    """The pages the agent has published for this project, newest first."""
    session = session_for(project_id)
    return {"pages": Pages(session.project.state_dir).list()}


@app.get("/api/projects/{project_id}/pages/{name}")
async def serve_page(project_id: str, name: str, request: Request, theme: str = ""):
    """A published page, sandboxed: the policy gives it an origin of its
    own, so a script in it cannot read this install's cookie or call its
    API, and it may load nothing from anywhere but itself, Google's fonts
    and this server's KaTeX folder. A name that is not a page's, `..`
    among them, is not found. `theme` is the theme of the NextTex that
    opened it, written onto the page's root for its styles to follow."""
    session = session_for(project_id)
    pages = Pages(session.project.state_dir)
    body = pages.read(name)
    if body is None:
        raise HTTPException(404, "no such page")
    # The page's storage rides in with it, and the address it posts its
    # changes to carries the page's key, since its sandbox has no cookie
    # to send; the policy names that address and no other.
    state_url = f"{str(request.base_url).rstrip('/')}/api/projects/{project_id}/pages/{name}/state"
    body = page_stored(themed(body, theme), pages.state(name), f"{state_url}?key={pages.key(name)}")
    return Response(
        content=body,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": page_policy(str(request.base_url), state_url),
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/projects/{project_id}/pages/{name}/state")
async def save_page_state(project_id: str, name: str, request: Request, key: str = ""):
    """What a page's `localStorage` changed, posted by the storage NextTex
    put at the top of it: `{"set": {key: value or null}, "clear": bool}`
    as text, since a plain POST needs no preflight. The page's sandbox
    sends no cookie, so `key` is the page's own, and it opens this one
    page's storage and nothing else; `authenticate` lets the request
    past the cross-site check for that reason, and this is where it is
    checked. The answer is readable from the page's `null` origin."""
    session = SESSIONS.get(project_id)
    project = session.project if session else REGISTRY.find(project_id)
    pages = Pages(project.state_dir) if project else None
    known = pages.key(name) if pages else None
    if known is None or not key or not auth.same_secret(key, known):
        raise HTTPException(403, "not this page's key")
    # Read no further than a page may keep: this route is past the body
    # gate in `authenticate`, and a body with no length still arrives.
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > 2 * MAX_STATE_BYTES:
        raise HTTPException(413, "that is more than a page keeps")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > 2 * MAX_STATE_BYTES:
            raise HTTPException(413, "that is more than a page keeps")
    try:
        posted = json.loads(raw.decode("utf-8"))
        changes = posted.get("set") or {} if isinstance(posted, dict) else None
        if not isinstance(changes, dict):
            raise ValueError("not a patch")
        kept = pages.merge_state(name, changes, bool(posted.get("clear")))
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, str(error) or "not a patch")
    return JSONResponse({"keys": len(kept)}, headers={"Access-Control-Allow-Origin": "*"})


@app.delete("/api/projects/{project_id}/pages/{name}")
async def delete_page(project_id: str, name: str):
    session = session_for(project_id)
    if not Pages(session.project.state_dir).delete(name):
        raise HTTPException(404, "no such page")
    return {"deleted": name}


@app.get("/api/settings/contact")
async def contact_get():
    """The address reference lookups name, and whether the environment
    set it, in which case the field is not the writer's to change."""
    address, from_environment = references.contact()
    return {"address": address, "fromEnvironment": from_environment}


@app.post("/api/settings/contact")
async def contact_set(address: str = Body("", embed=True)):
    """Set or clear the contact for reference lookups. Never filled in on
    the writer's behalf: Crossref and OpenAlex are told it, so it is the
    writer's to give."""
    address = address.strip()
    if address and (len(address) > 254 or not references.CONTACT_SHAPE.match(address)):
        raise HTTPException(400, "That is not an email address. Give one, or leave it empty.")
    SETTINGS.contact_email = address
    SETTINGS.save()
    references.set_contact(address)
    return await contact_get()


@app.post("/api/agent/compact")
async def agent_compact(percent: int = Body(..., embed=True)):
    """Where every project's Claude session summarizes its conversation,
    as a percentage of the model's window. Taken up by each session's next
    client, which is built between turns."""
    if isinstance(percent, bool) or not 20 <= percent <= 95:
        raise HTTPException(400, "the point is a whole percentage from 20 to 95")
    SETTINGS.compact_percent = int(percent)
    SETTINGS.save()
    return {"compactPercent": SETTINGS.compact_percent}


@app.post("/api/projects/{project_id}/agent/model")
async def agent_model(project_id: str, model: str = Body("", embed=True)):
    session = session_for(project_id)
    if _model_is_wrong_provider(SETTINGS.provider, model):
        raise HTTPException(400, "that model belongs to a different provider")
    if (
        model
        and SETTINGS.provider != "openai"
        and not any(entry["id"] == model for entry in CLAUDE_MODELS)
    ):
        raise HTTPException(400, "unknown model")
    await session.agent.set_model(model)
    SETTINGS.model = model
    SETTINGS.save()
    # Changing the model closes the client the running turn is reading
    # from, so a change made mid-answer is remembered and taken up when
    # that answer finishes.  Say which happened; a dropdown that appears
    # to do nothing is worse than one that explains itself.
    return {"ok": True, "model": model, "deferred": session.agent.model != (model or None)}


@app.post("/api/projects/{project_id}/agent/interrupt")
async def agent_interrupt(project_id: str):
    await session_for(project_id).agent.interrupt()
    return {"ok": True}


@app.post("/api/projects/{project_id}/agent/undo")
async def agent_undo(
    project_id: str,
    path: str = Body(...),
    before: str = Body(...),
    after: str = Body(...),
    edit_id: str = Body(""),
    state: str = Body("reverted"),
):
    """Reverse one edit the agent made.

    Refuses when the file no longer matches what the agent left behind: the
    user has typed there since, and restoring the old text would throw their
    work away. The UI turns the undo affordance off in that case, but the
    check belongs here too, because the file can change between the render
    and the click.
    """
    session = session_for(project_id)
    target = _safe(session, path)
    try:
        current = target.read_text(encoding="utf-8")
    except OSError:
        raise HTTPException(404, "no such file")
    if current != after:
        return {"ok": False, "reason": "changed since"}
    try:
        write_atomically(target, before)
    except (NotAFile, OSError) as error:
        raise HTTPException(400, str(error))
    session.mark_written(target)
    # And the document, or the undo is put straight back by the next
    # projection -- the same way a restored version was.
    session.collab.ingest(session.project.relative(target), before)
    # Redo is this same route with the arguments swapped, so `state` is the
    # only thing that says which way round the writer meant it.
    undoing = state != "live"
    session.record_version(
        target, before, by="you",
        why="undid one of Claude's edits" if undoing else "put Claude's edit back",
        op="undo" if undoing else "redo",
    )
    if edit_id:
        session.transcript.note_revert(edit_id, state)
    session.note_edit(target, before, current)
    session.schedule_compile()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Signing in to Claude


# ---------------------------------------------------------------------------
# This install: which one it is, and whether it is behind


@app.get("/api/instance")
async def instance():
    """Who this server is.  Cheap, no network, answered while restarting.

    `boot` is the interesting field: a page that has just asked for an
    update polls this until the nonce changes, which is how it knows the
    process it is talking to is a new one.

    `version` is the number in `nexttex/version.py` at the commit this
    process loaded, which is what the footer names as the version it has.

    `head` and `diskHead` are two different facts and were one. `head` is
    the commit this process loaded and cannot change while it runs.
    `diskHead` is what the files say now, which an update moves without
    asking this process anything. When they differ, the install has been
    updated and not restarted, and the footer says so instead of claiming
    to be up to date.
    """
    return {
        "instance": instance_name(),
        "version": VERSION,
        "head": HEAD_AT_BOOT,
        "diskHead": await asyncio.to_thread(_head_now),
        "boot": BOOT,
        "supervised": updates.supervised(),
        "root": str(INSTALL_ROOT),
    }


class ClientError(BaseModel):
    """One thing the interface saw go wrong, as the footer hands it over."""
    at: str = Field(default="", max_length=40)
    kind: str = Field(default="", max_length=32)
    message: str = Field(default="", max_length=report.MAX_MESSAGE)
    stack: str = Field(default="", max_length=4000)


class ReportRequest(BaseModel):
    errors: list[ClientError] = Field(default_factory=list,
                                      max_length=report.MAX_CLIENT_ERRORS)
    browser: str = Field(default="", max_length=300)


@app.post("/api/report")
async def report_problem(body: Optional[ReportRequest] = None):
    """The text for a bug report, and the issue page to paste it into.

    The interface sends what it saw (its last errors, which browser it is)
    and the server composes the whole thing, so that redaction happens in
    one place: a client error's message can quote `window.location`, and
    that carries the token.  Nothing here leaves the machine; the URL is
    handed back for the writer's own browser to open.

    Bounded by the model rather than by hand, so a page that had recorded
    a thousand errors is answered with a 422 that names the field.
    """
    client = (body or ReportRequest()).model_dump()

    def build() -> dict:
        text = report.compose(
            root=INSTALL_ROOT, client=client, source="the projects screen",
            open_projects=len(SESSIONS),
        )
        facts = report.facts_of(INSTALL_ROOT)
        slug = updates.slug_or_canonical(INSTALL_ROOT)
        service = ("systemd" if os.environ.get("INVOCATION_ID")
                   else "launchd" if os.environ.get("XPC_SERVICE_NAME")
                   else "a task" if updates.supervised() else "")
        return {
            "text": text,
            "newIssue": report.prefill(facts, slug, browser=client["browser"],
                                       service=service),
            "slug": slug,
        }

    return await asyncio.to_thread(build)


class SlowCall(BaseModel):
    """One API call the browser waited on for longer than it should have."""
    path: str = Field(default="", max_length=300)
    ms: int = Field(default=0, ge=0)
    status: int = Field(default=0, ge=0, le=999)


class LongFrame(BaseModel):
    """One cause of long frames in the page, summed since the last send."""
    cause: str = Field(default="", max_length=300)
    n: int = Field(default=0, ge=0)
    ms: int = Field(default=0, ge=0)
    max: int = Field(default=0, ge=0)


class ClientLog(BaseModel):
    """What a tab saw since it last said, as `frontend/src/errors.ts` sends it."""
    errors: list[ClientError] = Field(default_factory=list,
                                      max_length=report.MAX_CLIENT_ERRORS)
    slow: list[SlowCall] = Field(default_factory=list, max_length=report.MAX_CLIENT_ERRORS)
    long_tasks: int = Field(default=0, ge=0)
    long_task_max_ms: int = Field(default=0, ge=0)
    frames: list[LongFrame] = Field(default_factory=list, max_length=report.MAX_CLIENT_ERRORS)
    #: Harmless browser messages, counted rather than sent one by one.
    noise: dict[Annotated[str, StringConstraints(max_length=60)],
                Annotated[int, Field(ge=0)]] = Field(default_factory=dict, max_length=8)
    page: str = Field(default="", max_length=200)
    browser: str = Field(default="", max_length=300)


@app.post("/api/client-log", status_code=204)
async def client_log(body: ClientLog) -> Response:
    """The browser's errors and slow moments, into the diagnostics log.

    Sent by the tab as they happen, a couple of seconds apart at most, and
    once more as the page goes away. Report a problem still sends the ring
    with the report; this is what makes the same errors visible to a
    review of the log without the writer having pressed anything. Bounded
    by the model, and redacted by `diag.event` like everything else there.
    """
    for entry in body.errors:
        diag.event("client", error_kind=entry.kind, message=entry.message,
                   stack="\n".join(entry.stack.splitlines()[:report.MAX_STACK_LINES]),
                   seen_at=entry.at, page=body.page, browser=body.browser)
    if body.slow or body.long_tasks or body.frames:
        diag.event("client-perf", page=body.page, long_tasks=body.long_tasks,
                   long_task_max_ms=body.long_task_max_ms,
                   slow=[call.model_dump() for call in body.slow],
                   frames=[frame.model_dump() for frame in body.frames])
    if body.noise:
        diag.event("client-noise", page=body.page, counts=body.noise)
    return Response(status_code=204)


def _version_at(commit: str) -> str:
    """The number a commit carries, or "" when it cannot be read."""
    if not commit:
        return ""
    try:
        text = gitrepo._run(INSTALL_ROOT, "show", f"{commit}:nexttex/version.py")
    except gitrepo.GitError:
        return ""
    return updates.parse_version(text)


@app.get("/api/update")
async def update_check(force: bool = False):
    """What updating would do.  Cached, because the screen that asks is the
    one the writer opens every session."""
    # The last update that did not start, if one went back: the sheet says
    # so, and the commit it went back from is not offered again (Q-012).
    note = await asyncio.to_thread(comeback.rolled_back, state_home())
    UPDATES.avoid = str((note or {}).get("from") or "")
    report = await asyncio.to_thread(UPDATES.get, force)
    body = report.as_dict()
    body["rolledBack"] = (
        {**note, "fromVersion": await asyncio.to_thread(_version_at, note.get("from", "")),
         "toVersion": VERSION} if note else None
    )
    job = UPDATE_JOB.get("state")
    body["updating"] = job in ("running", "restarting")
    body["phase"] = job or ""
    return body


@app.post("/api/update")
async def update_start():
    """Pull, reinstall, rebuild, and then get out of the way so the
    supervisor can start a new process."""
    if UPDATE_JOB.get("state") in ("running", "restarting"):
        raise HTTPException(409, "An update is already running.")
    # One started outside this process too: by hand in a terminal, or by
    # a scheduled task. Two at once ran the laptop short of memory and
    # left its server hung at start.
    other = await asyncio.to_thread(updates.update_running, state_home())
    if other is not None:
        who = f" (process {other})" if other > 0 else ""
        raise HTTPException(
            409, f"Another update is already running{who}. Wait for it to finish.")
    report = await asyncio.to_thread(UPDATES.get, True)
    if not report.can_update:
        # The reason first, and git's own words after it when the check
        # never reached the network: "there is nothing to update" is a
        # statement about the code, and a fetch that failed has not earned
        # the right to make one.
        why = report.reason or "There is nothing to update."
        if not report.checked and report.error:
            why = f"{why} {report.error}"
        raise HTTPException(400, why)

    UPDATE_JOB.clear()
    UPDATE_JOB.update({"state": "running", "log": [], "step": "", "queue": []})
    spawn(_run_update(report), "the update")
    return JSONResponse({"started": True}, status_code=202)


@app.post("/api/update/restart")
async def update_restart():
    """Restart this process, for an install that has been updated and not
    restarted.

    The footer's restart line used to offer Reload, which reloads the page
    from the same process: `head` is read once at start and cannot move
    while it runs, so the reader pressed the only control on the line and
    got back the identical sentence.  This is the control that sentence was
    asking for.  Where nothing would start NextTex again, there is no
    control and the line says to do it by hand instead.
    """
    if not updates.supervised():
        raise HTTPException(409, "Nothing here would start NextTex again, so it cannot restart itself. Stop it and start it again.")

    async def leave() -> None:
        await asyncio.sleep(0.3)          # let the answer reach the page
        _leave_for_restart()

    spawn(leave(), "the restart")
    return JSONResponse({"restarting": True}, status_code=202)


def _leave_for_restart(windows: bool = os.name == "nt") -> None:
    """Exit so that whatever supervises this process starts it again.

    On Linux and macOS that is the unit or the agent, both configured to
    restart on a non-zero exit, and the exit is the whole act.  On Windows
    nothing watches the process, so a detached helper is started first to
    wait for this one to end and start NextTex the way it was started:
    `updates.windows_restart_argv` says how.  Detached, so it survives the
    exit it is waiting for.
    """
    if windows:
        argv = updates.windows_restart_argv(
            os.getpid(), INSTALL_ROOT, instance_name(), sys.executable, state_home(),
        )
        # Out of the task's job first; a job that forbids breakaway refuses
        # with access denied, and then the helper runs inside it and does
        # what it can.  Noted in restart.log either way, since this is the
        # last thing this process does and the one thing nobody can ask it
        # about afterwards.
        note = state_home() / "restart.log"
        for breakaway in (True, False):
            try:
                child = subprocess.Popen(argv, creationflags=updates.windows_restart_flags(breakaway),
                                         close_fds=True, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as error:
                _note(note, f"helper not started (breakaway={breakaway}): {error}")
                continue
            _note(note, f"helper started as pid {child.pid} (breakaway={breakaway}); leaving")
            break
    # `os._exit` runs no exit handlers, so the end is marked here, or the
    # next start would report every update as a server that died unseen.
    from nexttex import lifeline

    lifeline.stopped("restarting for an update")
    os._exit(3)


def _note(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] server: {text}\n")
    except OSError:
        pass


def _update_say(kind: str, **fields) -> None:
    """Record a line and hand it to whoever is watching."""
    event = {"type": kind, **fields}
    if kind == "output":
        log = UPDATE_JOB.setdefault("log", [])
        assert isinstance(log, list)
        log.append(fields.get("text", ""))
    if kind == "step":
        UPDATE_JOB["step"] = fields.get("label", "")
    for queue in list(UPDATE_JOB.get("queue", [])):      # type: ignore[arg-type]
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass


# What the raw output means, so the screen can say something better than the
# last line of pip's chatter.
_STEPS = (
    ("Fetching", "Fetching the new version"),
    ("Dependencies", "Installing Python packages"),
    # git's own lines while it applies what it fetched, which the heading
    # used to leave on "Fetching" while the list of files scrolled (Q-072).
    ("Updating ", "Updating the files"),
    ("Fast-forward", "Updating the files"),
    ("interface", "Building the interface"),
    ("Restarting", "Finishing"),
    ("Done", "Finishing"),
)


async def _run_update(report) -> None:
    loop = asyncio.get_running_loop()

    def pump() -> int:
        # The commit this leaves, and the interface it may replace, written
        # down first: if the new version then will not start, the next
        # start goes back to them (`server/comeback.py`, Q-012).
        comeback.leaving(state_home(), INSTALL_ROOT)
        # Windows has its own script, and used to have no route to it at
        # all: this hardcoded bash, so the update button could not work
        # there whatever it said.  The scripts differ because the service
        # managers do; the button should not care which one it is.
        if os.name == "nt":
            script = INSTALL_ROOT / "scripts" / "update.ps1"
            argv = [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(script), "-NoRestart",
            ]
        else:
            script = INSTALL_ROOT / "scripts" / "update.sh"
            argv = ["sh", str(script), "--no-restart"]
            if instance_name():
                argv.append(f"--instance={instance_name()}")
        process = subprocess.Popen(
            argv,
            # The third place a child that might be Windows PowerShell is
            # started, and the one that would have been rediscovered later:
            # the server inherits its environment from whatever launched it,
            # which on a machine with PowerShell 7 is a pwsh lineage.
            env=child_env(argv),
            cwd=INSTALL_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        assert process.stdout is not None
        for line in process.stdout:
            text = line.rstrip()
            for needle, label in _STEPS:
                if needle in text:
                    # `call_soon_threadsafe` forwards positional arguments
                    # only, so the keywords have to be bound here.
                    loop.call_soon_threadsafe(partial(_update_say, "step", label=label))
                    break
            loop.call_soon_threadsafe(partial(_update_say, "output", text=text))
        return process.wait()

    try:
        code = await asyncio.to_thread(pump)
    except Exception as error:            # noqa: BLE001 -- the job must end
        # Anything at all: the writer is looking at a progress card, and a
        # card that never finishes is worse than one that says it failed.
        code = 1
        _update_say("output", text=f"{type(error).__name__}: {error}")

    if code != 0:
        # No restart follows, so there is no start to count.
        comeback.abandoned(state_home())
        UPDATE_JOB["state"] = "failed"
        _update_say("failed", message="The update did not finish.")
        UPDATES.forget()
        return

    UPDATE_JOB["state"] = "restarting"
    restart = "auto" if updates.supervised() else "manual"
    _update_say("done", ok=True, restart=restart)
    UPDATES.forget()

    if restart == "auto":
        # There is no way to ask uvicorn to stop from in here -- `serve()`
        # keeps its servers as locals -- so the exit *is* the restart.  Both
        # supervisors this app installs bring a service back after a
        # non-zero exit and leave it down after a clean one.
        await asyncio.sleep(0.6)          # let the stream flush
        _leave_for_restart()


@app.get("/api/update/stream")
async def update_stream():
    """Progress, joinable late: a tab that reloads mid-update is shown
    everything that has happened rather than an empty box."""

    async def events():
        queue: asyncio.Queue = asyncio.Queue(maxsize=512)
        UPDATE_JOB.setdefault("queue", []).append(queue)   # type: ignore[union-attr]
        try:
            yield "retry: 2000\n\n"
            for line in list(UPDATE_JOB.get("log", [])):   # type: ignore[arg-type]
                yield f"data: {json.dumps({'type': 'output', 'text': line})}\n\n"
            if UPDATE_JOB.get("step"):
                yield f"data: {json.dumps({'type': 'step', 'label': UPDATE_JOB['step']})}\n\n"
            while True:
                event = await _next_or_stop(queue, 15)
                if event is STOPPED:
                    break
                if event is None:
                    yield ": keepalive\n\n"
                    continue
                yield f"data: {json.dumps(event)}\n\n"
                if event["type"] in ("done", "failed"):
                    break
        finally:
            watchers = UPDATE_JOB.get("queue", [])
            if isinstance(watchers, list) and queue in watchers:
                watchers.remove(queue)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/agent/status")
async def agent_status(request: Request = None):  # type: ignore[assignment]
    """Which agent this instance uses, and whether it can be used yet.

    One route for all three providers, because the sign-in screen has one
    question to answer -- can the writer get to work -- and the answer for
    "no agent" is yes, immediately.
    """
    principal = current_principal(request) if request is not None else None
    effective = get_context().web_agent.resolve_llm_config(principal, SETTINGS)
    provider = effective.provider if effective.provider in PROVIDERS else "claude"
    source_extra = {"source": effective.source} if effective.source != "instance" else {}
    if provider == "none":
        return {"provider": "none", "ready": True, **source_extra}
    if provider == "openai":
        return {
            "provider": "openai",
            # A local server wants no key, so a base URL is enough.
            "ready": bool(effective.api_key or effective.base_url),
            "model": effective.model or OPENAI_DEFAULT_MODEL,
            # Never the key itself.  Enough to show that one is set.
            "keyTail": effective.api_key[-4:] if effective.api_key else "",
            "baseUrl": effective.base_url,
            **source_extra,
        }
    # `claude auth status` is a process that can take seconds, and this
    # route is asked on every boot and every Fix; run on the loop, it held
    # every other tab's requests and editing sockets while it ran.
    status = await asyncio.to_thread(claude_auth.status)
    return {
        "provider": "claude", "ready": bool(status.get("loggedIn")), **status,
        "compactPercent": SETTINGS.compact_percent,
        **source_extra,
    }


@app.post("/api/agent/provider")
async def agent_provider(
    provider: str = Body(...), key: str = Body(""), model: str = Body(""),
    baseUrl: str | None = Body(None),
    request: Request = None,  # type: ignore[assignment]
):
    """Choose the agent, and hand over a key if the choice needs one.

    `baseUrl` points the OpenAI provider at a local server that speaks
    its protocol; with one, a key is optional and a model is required,
    since a local server has no default the way OpenAI does.  Absent
    means unchanged; empty means OpenAI itself.
    """
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {', '.join(PROVIDERS)}")
    if baseUrl is not None:
        base = baseUrl.strip()
        if base and not base.lower().startswith(("http://", "https://")):
            raise HTTPException(400, "the base URL must start with http:// or https://")
        if provider == "openai" and base and not (model.strip() or SETTINGS.model):
            raise HTTPException(400, "a local server needs the model named")
    changed = SETTINGS.provider != provider
    SETTINGS.provider = provider
    if changed and not model.strip():
        # A model chosen for the old provider means nothing to the new one,
        # and carrying it across is how `claude-opus-5` ends up in a request
        # to OpenAI.  Falling back to empty means "this provider's default".
        SETTINGS.model = ""
    if provider == "openai":
        if key:
            SETTINGS.openai_key = key.strip()
        if baseUrl is not None:
            SETTINGS.openai_base_url = baseUrl.strip()
        SETTINGS.model = model.strip() or SETTINGS.model or OPENAI_DEFAULT_MODEL
    if provider == "claude" and _model_is_wrong_provider("claude", SETTINGS.model):
        SETTINGS.model = ""
    if provider == "none":
        # The key is not kept for a provider that is switched off.  Leaving
        # a credential in a config file for a feature nobody is using is
        # how credentials outlive the reason they existed.
        SETTINGS.openai_key = ""
        SETTINGS.openai_base_url = ""
    try:
        SETTINGS.save()
    except OSError as error:
        raise HTTPException(500, f"could not save settings: {error}")

    # Every open project is holding an agent built for the old provider, so
    # all of them go.  Two things this used to get wrong.  A project with a
    # turn running had its transport closed underneath it, and that turn
    # then ended without ever saying so -- `interrupt()` ends it visibly
    # instead.  And clearing the registry without closing the sessions
    # orphaned each one's event pump, which went on running against an
    # agent nothing could reach.
    open_sessions = list(SESSIONS.values())
    # Interrupted first and closed second, with a turn of the loop between,
    # so that each `done` has a live event pump to travel out on.  Closing a
    # session cancels that pump, so doing both in one pass would end the
    # turns and then swallow the news of it.
    for session in open_sessions:
        if session.agent.busy:
            await session.agent.interrupt()
    await asyncio.sleep(0)
    # Through `_close_session`, so a request landing while a project is
    # going away is told to wait rather than handed a fresh session beside
    # the one still flushing: this path closed the sessions bare and
    # cleared the table afterwards, which left the window the eviction
    # path had already closed.
    for project_id, session in [(i, s) for i, s in SESSIONS.items() if s in open_sessions]:
        await _close_session(project_id, session)
    SESSIONS.clear()
    return await agent_status(request)


@app.get("/api/claude/status")
async def claude_status():
    return await asyncio.to_thread(claude_auth.status)


@app.post("/api/claude/login/start")
async def claude_login_start(
    console: bool = Body(False, embed=True), restart: bool = Body(False, embed=True),
):
    return await claude_auth.start_login(console=console, restart=restart)


@app.post("/api/claude/login/input")
async def claude_login_input(text: str = Body(..., embed=True)):
    return await claude_auth.send_input(text)


@app.get("/api/claude/login/stream")
async def claude_login_stream():
    async def events():
        async for chunk in claude_auth.stream():
            yield f"data: {chunk}\n\n"
    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/api/claude/login/cancel")
async def claude_login_cancel():
    await claude_auth.cancel_login()
    return {"ok": True}


@app.post("/api/claude/install")
async def claude_install():
    """Install the Claude CLI on this machine, for somebody who opted out.

    Modelled on the login pair above and streamed the same way, because it
    is the same shape of thing: a subprocess whose output the browser
    watches.  A failure comes back on the stream as `done, ok: false`, never
    as a 500 -- a vendor installer that refuses is an outcome the screen
    renders, and OpenAI and no agent are still there afterwards.
    """
    return await claude_auth.start_install()


@app.get("/api/claude/install/stream")
async def claude_install_stream():
    async def events():
        async for chunk in claude_auth.install_stream():
            yield f"data: {chunk}\n\n"
    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/api/claude/logout")
async def claude_logout():
    return claude_auth.logout()


# ---------------------------------------------------------------------------
# The event stream


@app.get("/api/projects/{project_id}/events")
async def events(project_id: str, request: Request):
    session = session_for(project_id)
    subscriber_principal = current_principal(request)

    async def stream():
        import json as _json
        # Subscribed here rather than in the route above, so that nothing
        # can be queued before the snapshots are taken. A subscription made
        # in the handler is live from that moment, while the generator's
        # body does not run until the response starts streaming, and under
        # load that gap is long enough for an event to land in the queue:
        # the snapshot then went out first and the older event after it,
        # leaving the browser holding a state one transition out of date.
        # `compile_state` recovers from that at the next build; sharing
        # does not, because nothing republishes it. Subscribing and
        # snapshotting in that order, with no await between them, leaves no
        # window at all. It also means a request that is dropped before its
        # body is read leaves no queue behind.
        queue = session.events.subscribe()
        try:
            yield "retry: 2000\n\n"
            # The first frame is what this connection missed. `compile_start`
            # goes to whoever is subscribed at that instant and is not kept,
            # so a tab that opens a project and builds in the same breath
            # misses its own build starting, and a stream that dropped
            # during a build comes back with the strip still saying
            # Compiling. Both are answered by beginning with the state
            # rather than only with the news.
            yield f"data: {_json.dumps(session.compile_snapshot())}\n\n"
            # And the same for sharing, which has exactly the same shape of
            # fault: `collab_peers` is published on a transition and the
            # browser has no way to ask, so a tab that connected a moment
            # late, or reloaded a project that was already shared, showed
            # the People drawer with no invite on a project with members.
            # And scripts, for the same reason as builds: a run's
            # `script_done` that went out while this stream was away left
            # the tab saying Running (Q-034).
            yield f"data: {_json.dumps(session.scripts.snapshot())}\n\n"
            peers = session.peers_snapshot()
            if peers:
                yield f"data: {_json.dumps(peers)}\n\n"
            while True:
                if await request.is_disconnected():
                    return
                event = await _next_or_stop(queue, 15)
                if event is STOPPED:
                    # The server is stopping; the tab reconnects to the
                    # next one, as it does after any restart.
                    return
                if event is None:
                    # A comment frame keeps intermediaries from closing an
                    # idle stream, and tells us when the client has gone.
                    yield ": keepalive\n\n"
                    continue
                if event is CLOSED:
                    # The server gave up on this subscriber because it
                    # had stopped reading.  Ending the response is what
                    # makes EventSource reconnect and re-read state; the
                    # alternative is keepalives on a queue nothing
                    # writes to, which looks alive and is not.
                    return
                if isinstance(event, dict) and event.get("_private_for"):
                    private_owner = str(event.get("_private_for"))
                    allowed_private = (
                        subscriber_principal is not None
                        and (
                            (subscriber_principal.is_user and subscriber_principal.id == private_owner)
                            or subscriber_principal.is_instance
                        )
                    )
                    if not allowed_private:
                        continue
                    event = {k: v for k, v in event.items() if k != "_private_for"}
                yield f"data: {_json.dumps(event)}\n\n"
        finally:
            session.events.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# The frontend


# Vite's output name: the source's name, a dash, eight characters of
# content hash, the extension.
HASHED_ASSET = re.compile(r"-[A-Za-z0-9_-]{8}\.[a-z0-9]+$")


class PrecompressedStatic(StaticFiles):
    """Static files, with the compressed copy served when one exists.

    Compression is not free, and doing it per request is the wrong trade
    for this app.  Starlette's GZipMiddleware compresses on every response:
    measured on the real bundle that is about 38 ms of CPU before the first
    byte moves, which over loopback took the file from 1.9 ms to 40 ms.
    Somebody running NextTex on the machine they are sitting at would have
    paid twenty times the latency for a saving their link did not need.

    So `npm run build` writes `.br` and `.gz` beside each asset and this
    hands over whichever one the browser asked for.  The bytes are already
    small, serving them costs a file read, and the ratio is better than
    anything worth computing per request: brotli at quality 11 gets the
    bundle to 202 kB where gzip on the fly managed 236 kB.

    `Vary: Accept-Encoding` is essential rather than decorative: without it
    a cache between the browser and here can hand a brotli body to a client
    that never asked for one.

    A file whose name carries the build's content hash is marked immutable.
    The name changes whenever a byte does, so a browser that has it never
    needs to ask again; it used to ask for every chunk on every reload and
    be told 304, one round trip per chunk for an answer that could not
    change. `index.html` is not served from here and keeps asking.
    """

    async def get_response(self, path: str, scope):
        response = await self._encoded(path, scope)
        if response.status_code == 200 and HASHED_ASSET.search(path):
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        # KaTeX is loaded by the agent's published pages, whose sandbox
        # gives them an origin of their own, and a font is fetched with
        # CORS: without this header every KaTeX font was refused and the
        # maths fell back to the system's serif.
        if path.startswith("katex/"):
            response.headers["access-control-allow-origin"] = "*"
        return response

    async def _encoded(self, path: str, scope):
        request = Request(scope)
        accepted = request.headers.get("accept-encoding", "")
        for suffix, encoding in ((".br", "br"), (".gz", "gzip")):
            if encoding not in accepted:
                continue
            try:
                full = Path(self.directory) / f"{path}{suffix}"  # type: ignore[arg-type]
                if not full.is_file():
                    continue
            except (OSError, ValueError):
                continue
            response = await super().get_response(f"{path}{suffix}", scope)
            if response.status_code != 200:
                continue
            # The type is the type of what it decompresses to, not of the
            # envelope: a browser handed `application/gzip` would download
            # the file rather than run it.
            kind, _ = mimetypes.guess_type(path)
            response.headers["content-type"] = kind or "application/octet-stream"
            response.headers["content-encoding"] = encoding
            response.headers["vary"] = "Accept-Encoding"
            return response
        response = await super().get_response(path, scope)
        response.headers["vary"] = "Accept-Encoding"
        return response


if FRONTEND.is_dir():
    app.mount(
        "/assets", PrecompressedStatic(directory=FRONTEND / "assets"), name="assets"
    )

    @app.get("/{path:path}")
    async def spa(path: str):
        # Not for the API. This is registered last and catches everything
        # no route claimed, which is right for a single-page app and wrong
        # for `/api/anything`: a typo in a path, or a route removed while a
        # tab was open, answered 200 with the whole interface as its body,
        # and the browser's error path read that as a successful response
        # and tried to parse a page of HTML as JSON.
        if path.startswith("api/"):
            raise HTTPException(404, "no such route")
        index = FRONTEND / "index.html"
        if not index.exists():
            return HTMLResponse("<h1>NextTex</h1><p>The frontend is not built.</p>")
        return FileResponse(index)
else:
    @app.get("/")
    async def unbuilt():
        return HTMLResponse(
            "<h1>NextTex</h1><p>The frontend has not been built yet. "
            "Run <code>npm ci &amp;&amp; npm run build</code> in "
            "<code>frontend/</code>.</p>"
        )
