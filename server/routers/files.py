"""Project files, search/replace, scripts, trash, uploads, templates, and project settings."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from nexttex import bibfix, dictionaries, plots, rename, search, texpkg, venues
from nexttex.atomic import NotAFile, read_text, unique_name, write_atomically
from nexttex.compile import ENGINES
from nexttex.config import ensure_tex_on_path
from nexttex.harness.workspace_sync import sync_project_commands
from nexttex.history import REPLACE as history_replace, now_ms
from nexttex.project import (
    clean_hidden_warnings,
    clean_limits,
    clean_not_shared,
    is_control_path,
    is_ours,
    kind_of_file,
)
from nexttex.trash import Trash
from server import runtime as rt
from server.deps import current_principal
from server.session import ProjectSession, spawn

router = APIRouter()
TEMPLATES = venues.ROOT

@router.get("/api/projects/{project_id}/file")
async def read_file(project_id: str, path: str):
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
    if not target.is_file():
        raise HTTPException(404, "no such file")
    stat = target.stat()
    if stat.st_size > rt.MAX_TEXT_BYTES:
        # Read and encoded on the event loop, so a big enough file does not
        # merely fail slowly: it stalls every other browser on the install
        # while it is read, and then again while it is turned into JSON.
        raise HTTPException(
            413,
            f"That file is {rt.size_label(stat.st_size)}, and the editor opens files "
            f"up to {rt.size_label(rt.MAX_TEXT_BYTES)}.",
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
        "tag": rt.tag(text),
    }


@router.put("/api/projects/{project_id}/file")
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
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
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
            f"That is {rt.size_label(size)}, and the editor opens files up to "
            f"{rt.size_label(rt.MAX_TEXT_BYTES)}, so it was not written.",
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
    tag = rt.tag(text)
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



@router.get("/api/projects/{project_id}/search")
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
    session = rt.session_for(project_id)
    try:
        pattern = search.compile_pattern(q, regex=regex, case=case)
    except search.SearchError as error:
        raise HTTPException(400, str(error))
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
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


@router.post("/api/projects/{project_id}/search/replace")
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
    session = rt.session_for(project_id)
    try:
        pattern = search.compile_pattern(q, regex=regex, case=case)
    except search.SearchError as error:
        raise HTTPException(400, str(error))
    wanted = set(paths) if paths else None
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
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
            await rt.save_text(session, rt.safe_resolve(session, relative), after,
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


@router.get("/api/projects/{project_id}/references")
async def references_to(project_id: str, kind: str, name: str):
    """Every use of a label, a citation key or a macro, by the syntax.

    The same texts the project search reads, the open documents first;
    each hit says whether it sits in a comment, which the rename leaves
    alone unless asked.
    """
    session = rt.session_for(project_id)
    if not rename.valid(kind, name):
        raise HTTPException(400, "not a label, a citation key, a macro name or a file")
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    hits = await asyncio.to_thread(rename.references_to, texts, kind, name)
    return {
        "kind": kind, "name": name,
        "hits": [hit.as_dict() for hit in hits],
        "commented": sum(1 for hit in hits if hit.commented),
    }


@router.post("/api/projects/{project_id}/rename")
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
    session = rt.session_for(project_id)
    if not rename.valid(kind, name) or not rename.valid(kind, to):
        raise HTTPException(400, "not a label, a citation key, a macro name or a file")
    if name == to:
        return {"files": 0, "paths": []}
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    changed = await asyncio.to_thread(rename.rename, texts, kind, name, to, comments=comments)
    for relative, after in changed.items():
        await rt.save_text(session, rt.safe_resolve(session, relative), after, source=origin)
    if changed:
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": list(changed), "origin": origin,
            "structural": False,
        })
    return {"files": len(changed), "paths": list(changed)}


@router.post("/api/projects/{project_id}/bib/fix")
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
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
    if target.suffix.lower() != ".bib":
        raise HTTPException(400, "a bibliography repair is for a .bib file")
    if kind not in bibfix.FIX_KINDS:
        raise HTTPException(400, f"no repair for {kind!r}")
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
    texts.update({name: body for name, body in live.items() if name in texts})
    relative = session.project.relative(target)
    try:
        changed = await asyncio.to_thread(bibfix.repair, texts, relative, kind, key)
    except bibfix.NotApplicable as error:
        raise HTTPException(409, str(error))
    changed = {name: body for name, body in changed.items() if texts.get(name) != body}
    for name, after in changed.items():
        await rt.save_text(session, rt.safe_resolve(session, name), after, source=origin)
    if changed:
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": list(changed), "origin": origin,
            "structural": False,
        })
    return {"files": len(changed), "paths": list(changed)}


@router.post("/api/projects/{project_id}/flush")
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
    session = rt.session_for(project_id)
    session.collab.flush()
    return {"ok": True}


@router.post("/api/projects/{project_id}/file/new")
async def create_entry(
    project_id: str, path: str = Body(...), directory: bool = Body(False)
):
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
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
    session.mark_activity(force=True)
    return {"ok": True}


@router.post("/api/projects/{project_id}/file/rename")
async def rename_entry(project_id: str, path: str = Body(...), to: str = Body(...)):
    session = rt.session_for(project_id)
    source, path = rt.safe_rel(session, path)
    target, to = rt.safe_rel(session, to)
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
    if path.startswith("prompts/") or to.startswith("prompts/") or path == "prompts" or to == "prompts":
        await asyncio.to_thread(sync_project_commands, session.project.root)
    await session.events.publish({"type": "renamed", "from": path, "to": to})
    await session.events.publish(
        {"type": "files_changed", "paths": [to], "structural": True}
    )
    session.mark_activity(force=True)
    return {"ok": True}


@router.post("/api/projects/{project_id}/file/duplicate")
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
    session = rt.session_for(project_id)
    source, path = rt.safe_rel(session, path)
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
                ignore=rt.copy_tree_skips(),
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
        if to == "prompts" or to.startswith("prompts/") or path == "prompts" or path.startswith("prompts/"):
            await asyncio.to_thread(sync_project_commands, session.project.root)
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
    if to.startswith("prompts/") or path.startswith("prompts/"):
        await asyncio.to_thread(sync_project_commands, session.project.root)
    await session.events.publish(
        {"type": "files_changed", "paths": [to], "structural": True}
    )
    session.mark_activity(force=True)
    return {"ok": True, "path": to}


@router.delete("/api/projects/{project_id}/file")
async def delete_file(project_id: str, path: str):
    """Move a file or folder to the trash. Nothing is destroyed here."""
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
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
    deleted_rel = session.project.relative(target)
    if deleted_rel == "prompts" or deleted_rel.startswith("prompts/"):
        await asyncio.to_thread(sync_project_commands, session.project.root)
    await session.reconcile_documents(gone=[deleted_rel])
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
    session.mark_activity(force=True)
    return {"ok": True, "entry": entry.as_dict()}


# ---------------------------------------------------------------------------
# Scripts, run from the source pane
#
# The agent's plot tool and the writer's Run button are the same run,
# through `ScriptRuns` on the session, which announces it on the event
# stream and keeps its result.  Every route takes the script's path and
# goes through the same fence every path does.


def _script(session: ProjectSession, relative: str) -> str:
    target, name = rt.safe_rel(session, relative)
    if target.suffix.lower() != ".py" or not target.is_file():
        raise HTTPException(400, "only a Python script in the project can be run")
    return name


@router.post("/api/projects/{project_id}/scripts/run")
async def run_script(project_id: str, path: str = Body(..., embed=True)):
    """Run a script and answer with what it printed, drew and wrote.

    The answer is the same shape the `script_done` event carries, so a
    window that asked and one that only listened hold the same thing.
    A run already in flight for this script is stopped first.
    """
    session = rt.session_for(project_id)
    name = _script(session, path)
    try:
        return await session.scripts.run(name)
    except asyncio.CancelledError:
        # Superseded by a later run of the same script; that run answers
        # its own request, and this one is told what happened to it.
        return {"ok": False, "code": -1, "out": "", "err": "Stopped.",
                "stopped": True, "script": name, "figures": [], "saved": []}


@router.post("/api/projects/{project_id}/scripts/stop")
async def stop_script(project_id: str, path: str = Body(..., embed=True)):
    """End a run in flight.  200 whether or not one was, since the writer
    pressing Stop after the run has finished has what they wanted."""
    session = rt.session_for(project_id)
    _target, name = rt.safe_rel(session, path)
    stopped = await session.scripts.stop(name)
    return {"ok": True, "stopped": stopped}


@router.get("/api/projects/{project_id}/scripts/last")
async def last_script_run(project_id: str, path: str):
    """What the script did the last time it ran here, for a pane that has
    just opened it; 404 when it never has."""
    session = rt.session_for(project_id)
    _target, name = rt.safe_rel(session, path)
    last = session.scripts.last(name)
    if last is None:
        raise HTTPException(404, "this script has not been run here")
    return last


@router.get("/api/projects/{project_id}/scripts/figure")
async def script_figure(project_id: str, path: str, name: str):
    """One figure the last run drew, as the PNG the runner captured."""
    session = rt.session_for(project_id)
    _target, relative = rt.safe_rel(session, path)
    figure = session.scripts.figure(relative, name)
    if figure is None:
        raise HTTPException(404, "no such figure")
    # Never cached: the next run writes the same name.
    return FileResponse(
        figure, media_type="image/png", headers={"Cache-Control": "no-store"},
    )


@router.get("/api/projects/{project_id}/tex/package")
async def tex_package_for(project_id: str, file: str):
    """Which package provides a file a build said was missing.

    Asked when the drawer's row opens, so the button can say "Install
    algorithm2e" before anything is pressed.  The answer comes from
    tlmgr's own file search, off the loop, and is remembered per file.
    """
    rt.session_for(project_id)
    if not texpkg.MISSING_FILE.match(file or ""):
        raise HTTPException(400, "not a file a package could provide")
    return await texpkg.package_for_file(file)


@router.get("/api/tex/installing")
async def tex_installing():
    """Which package this computer is installing now, "" when none: a
    second project's Install waits for it, and says so while it does."""
    return {"package": texpkg.CURRENT}


@router.post("/api/projects/{project_id}/tex/install")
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
    session = rt.session_for(project_id)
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


@router.post("/api/projects/{project_id}/scripts/install")
async def install_for_script(project_id: str, name: str = Body(..., embed=True)):
    """Install the package a failed run said was missing.

    The pane asks the writer first and says what this reaches: pip
    downloads from PyPI and runs what it downloads, which is the same
    reason the agent's `install_package` is fenced.  Nothing about the
    project goes with the request.
    """
    rt.session_for(project_id)
    result = await plots.install(name)
    if not result["ok"] and "not a package name" in (result.get("err") or ""):
        raise HTTPException(400, result["err"])
    return result


# ---------------------------------------------------------------------------
# The trash


@router.get("/api/projects/{project_id}/trash")
async def list_trash(project_id: str):
    session = rt.session_for(project_id)
    return {"entries": [entry.as_dict() for entry in session.trash.entries()]}


@router.post("/api/projects/{project_id}/trash/{entry_id}/restore")
async def restore_trash(project_id: str, entry_id: str):
    session = rt.session_for(project_id)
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


@router.delete("/api/projects/{project_id}/trash/{entry_id}")
async def purge_trash(project_id: str, entry_id: str):
    """Delete one entry for good, along with the history of what it held."""
    session = rt.session_for(project_id)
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


@router.delete("/api/projects/{project_id}/trash")
async def empty_trash(project_id: str):
    session = rt.session_for(project_id)
    removed, kept = await asyncio.to_thread(session.trash.empty)
    await asyncio.to_thread(session.history.collect)
    await session.events.publish({"type": "trash_changed"})
    return {"ok": True, "removed": removed, "kept": kept}



@router.post("/api/projects/{project_id}/upload")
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
    session = rt.session_for(project_id)
    destination = rt.safe_resolve(session, directory) if directory else session.project.root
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
        session.mark_activity(force=True)
        session.schedule_compile()
        await session.events.publish({
            "type": "files_changed", "paths": written, "structural": True,
        })
    return {"written": written, "results": results}



# blank `main.tex`, empty `references.bib` and `figures/` belong with it.
def template_lead(name: str) -> str:
    template = venues.get(name)
    return template.lead if template else "main.tex"


@router.get("/api/templates")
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


@router.post("/api/projects/{project_id}/template")
async def load_template(project_id: str, name: str = Body(venues.DEFAULT_TEMPLATE, embed=True)):
    """Fill a blank project with something to start writing in.

    Refuses to touch a document that has anything in it: this is for the
    first minute of a project, not a way to lose an afternoon's work.
    """
    session = rt.session_for(project_id)
    template = None if (".." in name or "/" in name or "\\" in name) else venues.get(name)
    if template is None:
        raise HTTPException(404, "no such template")
    source = template.directory
    lead = template.lead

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
        raw_bytes = path.read_bytes()
        is_text = kind_of_file(path) == "text"
        text: str | None = None
        if is_text:
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                is_text = False
        if is_text and text is not None:
            if target.exists():
                session.record_version(
                    target, target.read_text(encoding="utf-8", errors="replace"),
                    by="you", why="before the template was loaded",
                )
            write_atomically(target, text)
            session.mark_written(target)
            session.record_version(target, text, by="you", why=f"loaded the {name} template")
            session.collab.ingest(session.project.relative(target), text)
        else:
            write_atomically(target, raw_bytes)
            session.mark_written(target)
        written.append(session.project.relative(target))

    if template.engine and not session.project.config.engine:
        session.project.config.engine = template.engine
        session.project.config.save(session.project.root)

    if rt.template_scaffolds(name):
        (session.project.root / "figures").mkdir(exist_ok=True)
    if document is None:
        # The file the template wrote is the project's first document.
        await session.register_preview(session.project.relative(main))
    session.note_edit(main, read_text(main), None)
    # What this TeX lacks for it, so a template loaded into an existing
    # project can install them the way the New project sheet does; the
    # empty page's button and the agent column's action did not, and on a
    # fresh TinyTeX the article's first build there stopped on parskip.
    missing = await asyncio.to_thread(venues.missing, template)
    # A build now would only say the class is missing, as the laptop's
    # acm project did for a few seconds on 29 October 2026; the install
    # the answer starts builds when it ends, whether or not it worked.
    if not missing:
        session.schedule_compile()
    await session.events.publish({"type": "files_changed", "paths": written})
    return {"ok": True, "written": written, "document": session.project.relative(main),
            "missing": missing or []}


@router.post("/api/projects/{project_id}/shell-escape")
async def allow_shell_escape(project_id: str, allow: bool = Body(..., embed=True)):
    """This machine's answer to a project that asks for `-shell-escape`.

    The project asks in its own `nexttex.toml`, which travels with it; the
    answer is kept in the install's settings, per project id, where a
    project cannot bring it along.  Allowing schedules a full build, since
    the build the writer is looking at is the one that ran without the
    flag.  Revoking is the same route with `allow: false`.
    """
    session = rt.session_for(project_id)
    allowed = [pid for pid in rt.SETTINGS.shell_escape_allowed if pid != project_id]
    if allow:
        allowed.append(project_id)
    rt.SETTINGS.shell_escape_allowed = allowed
    try:
        rt.SETTINGS.save()
    except OSError as error:
        raise HTTPException(500, f"could not save the settings: {error}")
    settings = rt.project_settings_payload(session)
    await session.events.publish({"type": "project_changed", **settings})
    if allow and session.project.config.shell_escape:
        for state in list(session.documents.values()):
            spawn(
                session.compile(force_full=True, document=state.path, cause="settings"),
                "the first build with shell escape",
            )
    return settings


@router.post("/api/projects/{project_id}/settings")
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
    session = rt.session_for(project_id)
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
    settings = rt.project_settings_payload(session)
    await session.events.publish({"type": "project_changed", **settings})
    return settings



def build_files_router() -> APIRouter:
    return router
