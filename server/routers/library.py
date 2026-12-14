"""Project reference library scanning, search, verification, and paper PDF routes."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from urllib.parse import quote as url_quote

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from nexttex import references
from nexttex.atomic import read_text, write_atomically
from nexttex.history import now_ms
from nexttex.library import (
    Library,
    Scan,
    have_pdftotext,
    title_is_on_the_page,
)
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal
from server.project_writes import project_write_lock
from server.events import spawn
from server.session import ProjectSession

router = APIRouter()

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


@router.get("/api/projects/{project_id}/library")
async def library_state(project_id: str):
    session = rt.session_for(project_id)
    shelf = _library(session)
    papers = shelf.papers()
    running = rt.LIBRARY_JOBS.get(project_id)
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


@router.post("/api/projects/{project_id}/library/scan")
async def library_scan(request: Request, project_id: str, path: str = Body(..., embed=True)):
    """Read a folder of papers into the bibliography.

    Answers as soon as it knows there is work to do, and does the work in
    the background: a hundred papers is a hundred network lookups, and the
    writer goes on writing throughout.
    """
    session = rt.session_for(project_id)
    folder = Path(path).expanduser()
    try:
        folder = folder.resolve()
    except (OSError, ValueError):
        raise HTTPException(400, "There is no folder at that path.")
    if get_context().auth.has_users():
        principal = current_principal(request)
        if not (principal and principal.is_admin):
            try:
                folder.relative_to(session.project.root.resolve())
            except ValueError:
                raise HTTPException(
                    403,
                    "Only administrators can scan folders outside the project directory.",
                )
    if project_id in rt.LIBRARY_JOBS:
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
            rt.ingest_on_loop(session, session.project.relative(bib), text), loop,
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
    rt.LIBRARY_JOBS[project_id] = scan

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
            session.mark_activity(force=True)
            session.schedule_compile()
        except Exception as error:                      # network, disk, anything
            scan.progress.phase = "failed"
            scan.progress.message = str(error)
            await session.events.publish(
                {"type": "library_scan", **scan.progress.as_dict()}
            )
        finally:
            rt.LIBRARY_JOBS.pop(project_id, None)

    spawn(work(), "the library scan")
    return JSONResponse({"started": True}, status_code=202)


@router.post("/api/projects/{project_id}/library/stop")
async def library_stop(project_id: str):
    scan = rt.LIBRARY_JOBS.get(project_id)
    if scan is None:
        return {"stopped": False}
    scan.stop()
    return {"stopped": True}


@router.post("/api/projects/{project_id}/library/resolve")
async def library_resolve(
    project_id: str, sha: str = Body(...), doi: str = Body(...)
):
    """A DOI the writer supplied for a paper that could not be identified.

    The title check still runs, but a human pasting a DOI is a human making
    the claim, so a mismatch is reported rather than refused.
    """
    session = rt.session_for(project_id)
    shelf = _library(session)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")

    papers = shelf.papers()
    paper = next((p for p in papers if p.sha == sha), None)
    if paper is None:
        raise HTTPException(404, "no such paper")

    session.collab.flush()
    existing = read_text(bib) or ""
    try:
        found = await asyncio.to_thread(references.entry_for, doi.strip(), existing)
    except Exception as error:
        return {"added": False, "reason": str(error)}
    if not found.get("added"):
        return {"added": False, "reason": str(found.get("reason") or "not added")}

    bib_rel = session.project.relative(bib)
    async with project_write_lock(project_id):
        session.collab.flush()
        fresh = read_text(bib) or ""
        updated = references.appended(fresh, found["entry"])
        await asyncio.to_thread(write_atomically, bib, updated)
        session.mark_written(bib)
        session.collab.ingest(bib_rel, updated)
        session.record_version(bib, updated, by="you", op="import",
                               why=f"added {found['key']} by hand")
        session.note_edit(bib)
        session.mark_activity(force=True)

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



#: rather than a KeyError inside the vendored script.
SEARCH_SOURCES = ("crossref", "openalex", "semanticscholar")
SEARCH_QUERY_MAX = 200


@router.get("/api/projects/{project_id}/library/search")
async def library_search(project_id: str, q: str, source: str = "crossref"):
    """Papers matching a query, from a publisher's own record.

    The agent has had this search since the literature tool landed; the
    writer without an agent did not.  The same vendored script, on a
    worker thread since it is a blocking request, capped at ten rows: the
    box beside the file list is for finding one paper, and the DOI on
    each row goes through the add-by-DOI path the section already has.
    A publisher that will not answer is a 502 with its words, not a 500.
    """
    rt.session_for(project_id)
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


@router.post("/api/projects/{project_id}/library/add")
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
    session = rt.session_for(project_id)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")

    identifier = (body.isbn or body.doi).strip()
    if not identifier:
        raise HTTPException(400, "Give a DOI or an ISBN.")
    session.collab.flush()
    existing = read_text(bib) or ""
    try:
        found = await asyncio.to_thread(references.entry_for, identifier, existing)
    except Exception as error:      # noqa: BLE001 -- any failure is a reason
        # A DOI nobody has is an ordinary answer rather than a fault, and
        # the one thing that must never happen here is an invented entry.
        return {"added": False, "reason": str(error)}
    if not found.get("added"):
        return {"added": False, "reason": str(found.get("reason") or "not added")}

    bib_rel = session.project.relative(bib)
    async with project_write_lock(project_id):
        session.collab.flush()
        fresh = read_text(bib) or ""
        updated = references.appended(fresh, found["entry"])
        await asyncio.to_thread(write_atomically, bib, updated)
        session.mark_written(bib)
        session.collab.ingest(bib_rel, updated)
        session.record_version(bib, updated, by="you", op="import",
                               why=f"added {found['key']} by {'ISBN' if found.get('isbn') else 'DOI'}")
        session.note_edit(bib)
        session.mark_activity(force=True)
    await session.events.publish({"type": "files_changed",
                                  "paths": [bib_rel]})
    return {
        "added": True,
        "key": found["key"],
        "title": found.get("title", ""),
        "author": found.get("author", ""),
        "year": found.get("year", ""),
        "check": found.get("check", ""),
    }


@router.post("/api/projects/{project_id}/library/checked-by-hand")
async def library_checked_by_hand(project_id: str, key: str = Body(..., embed=True)):
    """Mark one entry `verified = {manual}`: the writer has checked a source
    that has nothing to look it up by, a thesis, an early paper, a program.

    The writer's word, from the check's own button. The agent proposes it
    and never writes it. An entry that carries a DOI, an ISBN or an arXiv ID
    is refused: it is checked against that instead.
    """
    session = rt.session_for(project_id)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")
    bib_rel = session.project.relative(bib)
    changed = False
    async with project_write_lock(project_id):
        session.collab.flush()
        existing = read_text(bib) or ""
        marked = references.checked_by_hand(existing, key.strip())
        if marked is None:
            raise HTTPException(
                400, f"{key} is not an entry without a DOI, ISBN or arXiv ID in {bib.name}.")
        if marked != existing:
            await asyncio.to_thread(write_atomically, bib, marked)
            session.mark_written(bib)
            session.collab.ingest(bib_rel, marked)
            session.record_version(bib, marked, by="you", op="edit",
                                   why=f"marked {key} checked by hand")
            changed = True
    if changed:
        await session.events.publish({"type": "files_changed",
                                      "paths": [bib_rel]})
    return {"key": key, "marked": True}


@router.post("/api/projects/{project_id}/library/verify")
async def library_verify(project_id: str):
    """Check every entry against the record it claims to come from.

    Called from the agent's tool and from the Papers panel's Check button,
    which the backlog run added; this docstring said the interface could
    not reach it until the second roadmap run read it. Nothing is
    written: this reports.
    """
    session = rt.session_for(project_id)
    bib = await asyncio.to_thread(_bib_for, session)
    if bib is None:
        raise HTTPException(400, "There is no .bib file in this project.")
    return await asyncio.to_thread(references.verify, bib)


@router.delete("/api/projects/{project_id}/library/unidentified")
async def library_forget(project_id: str):
    """Dismiss the list of papers that could not be identified.

    Nothing is destroyed -- the papers are where they always were -- so
    this is not a delete and does not ask."""
    session = rt.session_for(project_id)
    shelf = _library(session)
    papers = [p for p in shelf.papers() if p.state != "unidentified"]
    shelf.save(papers, shelf.sources(), shelf.last_run())
    return {"cleared": True}


@router.get("/api/projects/{project_id}/papers/pdfs")
async def paper_pdfs(project_id: str):
    """Each citation key whose paper is a PDF on disk: where it is, inside
    the project or outside it, and how it was found. See
    `nexttex/paperpdfs.py`; `paper_pdfs_changed` carries the same answer
    whenever the watcher changes it."""
    session = rt.session_for(project_id)
    links = await session.paper_links.links()
    if get_context().auth.has_users():
        links = {k: v for k, v in links.items() if isinstance(v, dict) and v.get("where") == "project"}
    return {"links": links, "version": session.paper_links.version}


@router.get("/api/projects/{project_id}/papers/pdf")
async def paper_pdf(project_id: str, key: str):
    """The paper a citation key names, for a PDF outside the project.

    The browser names a key and never a path: the file served is the one
    the index found for that key, which only ever holds a file in the
    project, under the writer's home or in a folder the References drawer
    has read. In multi-user mode, serving files outside the active project
    directory is strictly refused so BibTeX `file=` entries cannot read
    another user's PDFs.
    """
    session = rt.session_for(project_id)
    await session.paper_links.links()
    path = session.paper_links.index.path_for(key)
    if path is None:
        raise HTTPException(404, "There is no PDF for that citation.")
    if get_context().auth.has_users():
        try:
            path.resolve().relative_to(session.project.root.resolve())
        except (OSError, ValueError):
            raise HTTPException(404, "There is no PDF for that citation.")
    return FileResponse(
        path, media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{url_quote(path.name)}"},
    )



def build_library_router() -> APIRouter:
    return router
