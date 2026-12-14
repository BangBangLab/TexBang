"""Project version history, blob retrieval, restore, export, purge, and diff PDF routes."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
import zipfile
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from nexttex import audit, changes
from nexttex.atomic import NotAFile, read_bytes, read_text, write_atomically
from nexttex.compile import engine_for
from nexttex.history import REPLACE as history_replace
from nexttex.version import VERSION
from server import runtime as rt
from server.deps import current_principal
from server.project_writes import project_write_lock

router = APIRouter()

@router.get("/api/projects/{project_id}/history")
async def file_history(project_id: str, path: str):
    session = rt.session_for(project_id)
    # The fence, and the name the history files this under.
    _, path = rt.safe_rel_user_path(session, path, for_write=False)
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


@router.get("/api/projects/{project_id}/history/blob")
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
    session = rt.session_for(project_id)
    _, path = rt.safe_rel_user_path(session, path, for_write=False)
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
                "content-disposition": rt.attachment_header(name),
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


@router.post("/api/projects/{project_id}/history/restore")
async def restore_version(
    request: Request,
    project_id: str,
    path: str = Body(...),
    sha: str = Body(...),
):
    """Put an old version back, as a new version. Nothing is overwritten."""
    session = rt.session_for(project_id)
    principal = current_principal(request)
    target, path = rt.safe_rel_user_path(session, path, for_write=True)
    # Bytes rather than text, so restoring a figure gives back the figure.
    text = session.history.bytes_of(path, sha)
    if text is None:
        raise HTTPException(404, "that version is no longer stored")
    async with project_write_lock(project_id):
        session.collab.flush()
        previous = read_bytes(target)
        try:
            await asyncio.to_thread(write_atomically, target, text)
        except (NotAFile, OSError) as error:
            raise HTTPException(400, str(error))
        session.mark_written(target)
        by = principal.display_name if principal and principal.display_name else "you"
        session.record_version(
            target, text, by=by, why="restored an earlier version",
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


@router.post("/api/projects/{project_id}/history/label")
async def label_version(
    project_id: str,
    path: str = Body(...),
    sha: str = Body(...),
    label: str = Body(""),
):
    session = rt.session_for(project_id)
    _, path = rt.safe_rel_user_path(session, path, for_write=True)
    if not session.history.set_label(path, sha, label.strip() or None):
        raise HTTPException(404, "no such version")
    return {"ok": True}


@router.get("/api/projects/{project_id}/history/timeline")
async def history_timeline(project_id: str, limit: int = 80):
    session = rt.session_for(project_id)
    # Every file's log read and parsed, which grows with the project; in a
    # thread, as the size and purge routes beside it are (Q-021).
    versions = await asyncio.to_thread(session.history.timeline, max(1, min(limit, 500)))
    return {"versions": versions}


@router.get("/api/projects/{project_id}/history/export")
async def history_export(request: Request, project_id: str, path: str):
    """One file's whole history as a ZIP audit trail; see `nexttex.audit`."""
    session = rt.session_for(project_id)
    target, path = rt.safe_rel_user_path(session, path, for_write=False)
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
        headers={"Content-Disposition": rt.attachment_header(f"{name}-history.zip")},
        background=BackgroundTask(lambda: archive_path.unlink(missing_ok=True)),
    )


#: How long a history export waits for a collaborator's versions to arrive.
EXPORT_FETCH_SECONDS = 4.0


@router.get("/api/projects/{project_id}/history/size")
async def history_size(project_id: str):
    """What the stored history costs on disk.

    So the writer deciding whether to clear a file's history is told what
    they would get back rather than asked to guess.  `History.size` has
    existed since the store was written and had no caller.
    """
    session = rt.session_for(project_id)
    return {"bytes": await asyncio.to_thread(session.history.size)}


@router.delete("/api/projects/{project_id}/history")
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
    session = rt.session_for(project_id)
    target, path = rt.safe_rel_user_path(session, path, for_write=True)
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



@router.post("/api/projects/{project_id}/history/changes")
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
    session = rt.session_for(project_id)
    _, relative = rt.safe_rel_user_path(session, path, for_write=False)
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
    texts = await rt.live_project_texts(session)

    def run() -> Path:
        old = {name: body.encode("utf-8") for name, body in texts.items() if name.lower().endswith(".tex")}
        for name, data in session.history.state_at(version.at).items():
            if name.lower().endswith(".tex"):
                old[name] = data if data is not None else b""
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(version.at / 1000))
        main_src = texts.get(main) or ""
        resolved_engine = engine_for(
            main_src,
            session.project.config.engine,
            session.project.root,
            workdir=state.paths.workdir,
        )
        return changes.marked_up_from(
            session.project.root, main, old, stamp, state.paths.build_dir,
            resolved_engine, state.paths.search_env(),
        )

    try:
        pdf = await asyncio.to_thread(run)
    except changes.ChangesError as error:
        raise HTTPException(400, str(error))
    return {"name": pdf.name, "url": f"/api/projects/{project_id}/git/changes/{pdf.name}"}



def build_history_router() -> APIRouter:
    return router
