"""The TexBang server.

A single uvicorn process serves the built frontend, the API, CRDT sync
WebSockets, and the event stream. Runtime state lives in `server/runtime.py`,
HTTP middleware and auth in `server/middleware.py`, and domain routes under
`server/routers/`.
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Optional
from urllib.parse import quote as url_quote, urlsplit

from starlette.background import BackgroundTask
from fastapi import (
    Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile,
)
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from nexttex import (
    auxlabels, dictionaries, equation, gitrepo, headings,
    plots, rename, report, submission_text, submit, synctex, texpkg,
)
from nexttex.version import VERSION
from nexttex.pdf_memo import PdfMemo
from server.collab.store import CollabStore
from nexttex.history import REPLACE as history_replace
from nexttex import audit, changes, diag, sshpaths
from nexttex.atomic import (
    SUFFIX as SCRATCH_SUFFIX, NotAFile, read_bytes, read_text, unique_name,
    write_atomically,
)
from nexttex.compile import ENGINES, CompileScheduler, ProjectPaths, engine_for
from nexttex.config import ensure_tex_on_path
from nexttex import references, wordcount
from nexttex.library import (
    MAX_PDFS as LIBRARY_MAX, Library, Scan, have_pdftotext,
    title_is_on_the_page, walk as library_walk,
)
from nexttex.context import KINDS, MEMORY_MAX_CHARS
from nexttex.history import History, now_ms
from nexttex.paths import state_home
from nexttex.trash import Trash
from nexttex.project import (
    Project, ProjectConfig, Registry, id_for, instance_name, is_control_path,
    ignored_directory, is_ours, kind_of_file, under_ignored_directory,
    PROJECT_STATES, clean_hidden_warnings, clean_limits, clean_not_shared,
)
from nexttex.symbols import walk_project
from nexttex import paperhtml, webbuild, webmap
from nexttex import (
    bibcheck, bibfix, bundle, consistency, deps, figures, published, reply,
    export, lint_explain, prompts, search, texstyles, usage, venues,
)
from server import runtime as rt
from server.context import get_context
from server.deps import client_ip, current_principal
from server.middleware import (
    authorise_socket,
    authorise_socket_principal,
    register_middleware,
    same_origin_request,
    secure,
    sign_in_page,
    supplied_token,
)
from server.pdf_split_routes import routes as pdf_split_routes
from server.pdf_splits import stamp as file_stamp
from server.quick_input import router as quick_input_router
from server.routers.admin import build_admin_router
from server.routers.agent_api import build_agent_api_router
from server.routers.auth import build_auth_router
from server.routers.projects import (
    BLANK_DOCUMENT,
    PROJECT_NAME_LIMIT,
    build_projects_router,
    template_scaffolds,
)
from server.routers.ssh import build_ssh_router
from server.routers.web_agent import (
    CLAUDE_MODELS,
    OPENAI_MODELS,
    agent_provider_handler,
    agent_status_handler,
    build_web_agent_router,
    selected_context,
)
from server.session import CLOSED, DocumentState, ProjectSession, spawn
from texbang.models import Principal

log = rt.log

# Shared runtime re-exports kept on `server.main` for callers and tests.
SESSIONS = rt.SESSIONS
CLOSING = rt.CLOSING
LIBRARY_JOBS = rt.LIBRARY_JOBS
WATCH_RESTART = rt.WATCH_RESTART
SETTINGS = rt.SETTINGS
REGISTRY = rt.REGISTRY
SSH_PROJECTS = rt.SSH_PROJECTS
STOPPING = rt.STOPPING
STOPPED = rt.STOPPED
COOKIE = rt.COOKIE
FRONTEND = rt.FRONTEND
INSTALL_ROOT = rt.INSTALL_ROOT
BOOT = rt.BOOT
HEAD_AT_BOOT = rt.HEAD_AT_BOOT
CLOSE_WAIT_SECONDS = rt.CLOSE_WAIT_SECONDS
SESSION_IDLE_TIMEOUT = rt.SESSION_IDLE_TIMEOUT
COLLECT_EVERY = rt.COLLECT_EVERY
MAX_BODY_BYTES = rt.MAX_BODY_BYTES
MAX_UPLOAD_BYTES = rt.MAX_UPLOAD_BYTES
MAX_UPLOAD_TOTAL = rt.MAX_UPLOAD_TOTAL
MAX_UPLOAD_FILES = rt.MAX_UPLOAD_FILES
MAX_TEXT_BYTES = rt.MAX_TEXT_BYTES
MAX_LOG_BYTES = rt.MAX_LOG_BYTES

lifespan = rt.lifespan
session_for = rt.session_for
_open_session = rt.open_session
_close_session = rt.close_session
_wait_for_close = rt.wait_for_close
_ingest_on_loop = rt.ingest_on_loop
_ingest = rt.ingest
_safe = rt.safe_resolve
_safe_rel = rt.safe_rel
_document = rt.document
_save_text = rt.save_text
_comments = rt.comments_for
_tag = rt.tag
_size = rt.size_label
_copy_tree_skips = rt.copy_tree_skips
_project_settings = rt.project_settings_payload
_next_or_stop = rt.next_or_stop
_restart_watch = rt.restart_watch
_reap_once = rt.reap_once
_adopt_what_appeared = rt.adopt_what_appeared
_fold_tick = rt.fold_tick
_head_now = rt.head_now
_sign_in_page = sign_in_page
_same_origin_request = same_origin_request
_secure = secure
_supplied_token = supplied_token
_selected_context = selected_context
agent_status = agent_status_handler
agent_provider = agent_provider_handler

app = FastAPI(title="TexBang", lifespan=rt.lifespan, docs_url=None, redoc_url=None)
register_middleware(app)

app.include_router(quick_input_router)
app.include_router(
    build_auth_router(
        cookie_name=rt.COOKIE,
        supplied_token=supplied_token,
    )
)
app.include_router(build_admin_router())
app.include_router(build_projects_router())
app.include_router(build_ssh_router())
app.include_router(
    build_agent_api_router(
        session_for=rt.session_for,
        safe_resolve=rt.safe_resolve,
        save_text=rt.save_text,
        comments_for=rt.comments_for,
        wake_ssh_sync=rt.SSH_PROJECTS.wake,
        ensure_project_registered=rt.ensure_project_in_db,
    )
)
app.include_router(build_web_agent_router())


# ---------------------------------------------------------------------------
# Files (to be decomposed into server/routers/ in Milestone 8)


@app.get("/api/projects/{project_id}/file")
async def read_file(project_id: str, path: str):
    session = session_for(project_id)
    target = _safe(session, path)
    if not target.is_file():
        raise HTTPException(404, "no such file")
    stat = target.stat()
    if stat.st_size > rt.MAX_TEXT_BYTES:
        # Read and encoded on the event loop, so a big enough file does not
        # merely fail slowly: it stalls every other browser on the install
        # while it is read, and then again while it is turned into JSON.
        raise HTTPException(
            413,
            f"That file is {_size(stat.st_size)}, and the editor opens files "
            f"up to {_size(rt.MAX_TEXT_BYTES)}.",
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
    if size > rt.MAX_TEXT_BYTES:
        raise HTTPException(
            413,
            f"That is {_size(size)}, and the editor opens files up to "
            f"{_size(rt.MAX_TEXT_BYTES)}, so it was not written.",
        )
    if not target.exists() and not create:
        # A save must not bring a file back.  Renaming or deleting one that
        # was open left the tab pointing at the old name, and this route's
        # mkdir-and-write then recreated it -- so the writer went on editing
        # an orphan nothing includes.
        raise HTTPException(404, "no such file")
    previous = await rt.save_text(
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
            if path.stat().st_size > rt.MAX_TEXT_BYTES:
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
            await rt.save_text(session, _safe(session, relative), after,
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
        await rt.save_text(session, _safe(session, relative), after, source=origin)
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
        await rt.save_text(session, _safe(session, name), after, source=origin)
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
    await rt.save_text(session, target, after, why="Accepted a suggested change", principal=principal)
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
    rt.ingest(session, target, restored)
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
async def history_export(request: Request, project_id: str, path: str):
    """One file's whole history as a ZIP audit trail; see `nexttex.audit`."""
    session = session_for(project_id)
    target, path = _safe_rel(session, path)
    history = session.history
    principal = current_principal(request)
    my_name = principal.display_name if principal is not None else ""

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
                me=history.me, my_name=my_name, program=VERSION,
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

    if len(files) > rt.MAX_UPLOAD_FILES:
        raise HTTPException(
            413,
            f"That is {len(files)} files, and one upload carries up to "
            f"{rt.MAX_UPLOAD_FILES}.",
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
        if size > rt.MAX_UPLOAD_BYTES or accepted + size > rt.MAX_UPLOAD_TOTAL:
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
        rt.ingest(session, target, read_text(target))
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
        raw = path.read_bytes()[-rt.MAX_LOG_BYTES:]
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
        log_text = paths.log.read_bytes()[-rt.MAX_LOG_BYTES:].decode("utf-8", errors="replace")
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
    await rt.save_text(session, target, text, source=origin, why="the reply to the reviewers")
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
        if (item.size or 0) > rt.MAX_UPLOAD_BYTES:
            # This one reads the whole file into memory in a single call,
            # with nothing in front of it, which is why it is capped even
            # though the upload route streams.
            raise HTTPException(
                413,
                f"{Path(item.filename or 'that file').name} is "
                f"{_size(item.size or 0)}, and one file may be up to "
                f"{_size(rt.MAX_UPLOAD_BYTES)}.",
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
    await rt.save_text(session, target, found.text + "\n", source=origin)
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




def _repo_slug() -> str:
    try:
        remote = gitrepo._run(rt.INSTALL_ROOT, "remote", "get-url", "origin").strip()
    except gitrepo.GitError:
        return "BangBangLab/TexBang"
    slug = re.sub(r"^git@github\.com:", "", remote)
    slug = re.sub(r"^(?:https?|ssh)://(?:[^@/]+@)?github\.com/", "", slug)
    slug = re.sub(r"\.git$", "", slug).strip("/")
    if slug == remote.strip("/") or slug.count("/") != 1:
        return "BangBangLab/TexBang"
    return slug


@app.get("/api/instance")
async def instance():
    """Server identity and running commit metadata."""
    return {
        "instance": instance_name(),
        "version": VERSION,
        "head": HEAD_AT_BOOT,
        "diskHead": await asyncio.to_thread(rt.head_now),
        "boot": BOOT,
        "supervised": bool(os.environ.get("INVOCATION_ID") or os.environ.get("XPC_SERVICE_NAME")),
        "root": str(rt.INSTALL_ROOT),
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
            root=rt.INSTALL_ROOT, client=client, source="the projects screen",
            open_projects=len(SESSIONS),
        )
        facts = report.facts_of(rt.INSTALL_ROOT)
        slug = _repo_slug()
        service = ("systemd" if os.environ.get("INVOCATION_ID")
                   else "launchd" if os.environ.get("XPC_SERVICE_NAME")
                   else "")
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
                        and subscriber_principal.is_user
                        and subscriber_principal.id == private_owner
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
