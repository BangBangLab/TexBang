"""Project submission checks, reviewer reply letters, and PDF/Word/HTML/ZIP export routes."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import quote as url_quote

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from nexttex import (
    bibfix,
    bundle,
    deps,
    diag,
    export,
    paperhtml,
    published,
    references,
    reply,
    submit,
    usage,
    venues,
    webbuild,
)
from nexttex.atomic import SUFFIX as SCRATCH_SUFFIX, read_text, unique_name
from nexttex.compile import CompileScheduler, ProjectPaths
from nexttex.project import Project, ignored_directory, is_ours
from nexttex.symbols import walk_project
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal
from server.session import DocumentState, ProjectSession

router = APIRouter()
TEMPLATES = venues.ROOT

@router.get("/api/projects/{project_id}/submit")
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
    session = rt.session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = rt.document(session, document)
    paths = state.paths
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    config = session.project.config
    with tempfile.TemporaryDirectory(prefix="texbang-submit-") as directory:
        try:
            log_text, pdf = await state.compiler.copy_report_inputs(Path(directory), rt.MAX_LOG_BYTES)
        except FileNotFoundError as exc:
            raise HTTPException(409, "build the document first; the check reads the build") from exc
        last = state.last_result
        report = await asyncio.to_thread(
            submit.check,
            document=state.path,
            log_text=log_text,
            project_root=session.project.root,
            main=paths.main,
            pdf=pdf,
            engine=last.engine if last else "",
            texts=texts,
            relative=lambda path: session.relative_or_none(str(path) if path else None),
            blind=config.blind,
            page_limit=config.page_limit,
            pdfa=config.pdfa,
        )
        return report.as_dict()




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


@router.get("/api/projects/{project_id}/submit/records")
async def submit_records_count(project_id: str):
    """How many distinct DOIs the documents cite: what the record check
    would ask about, said before it is asked."""
    session = rt.session_for(project_id)
    texts = await asyncio.to_thread(rt.project_texts, session)
    entries = await asyncio.to_thread(_cited_entries, texts)
    return {"dois": len({published.normal(entry["doi"]) for entry in entries})}


@router.post("/api/projects/{project_id}/submit/records")
async def submit_records(project_id: str):
    """Ask the publishers' records about every cited DOI: a retraction and
    a journal version, from Crossref, on the writer's press and never on a
    build, since it is the submission check's one network call. Answers
    are kept a day (`nexttex/published.py`)."""
    session = rt.session_for(project_id)
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    entries = await asyncio.to_thread(_cited_entries, texts)
    return await asyncio.to_thread(published.ask, entries)


#: Where Write the reply letter puts the letter.
REPLY_LETTER = "reply.tex"


@router.post("/api/projects/{project_id}/reply")
async def write_reply_letter(
    request: Request,
    project_id: str,
    origin: str = Body("", embed=True),
):
    """Write the reply to the reviewers from the open comment threads, one
    point each, into `reply.tex`: from the reply template when there is no
    letter yet, and added before its `\\end{document}` when there is, so a
    letter already answered is never rewritten (`nexttex/reply.py`)."""
    session = rt.session_for(project_id)
    principal = current_principal(request)
    threads = [
        thread for thread in rt.comments_for(session, principal).listing()
        if thread["purpose"] == "discussion" and thread["status"] == "open"
        and not thread["detached"] and any(m["body"].strip() for m in thread["messages"])
    ]
    if not threads:
        raise HTTPException(409, "there are no open comments to answer")
    target = rt.safe_resolve(session, REPLY_LETTER)
    live = session.collab.open_texts()
    existing = live.get(REPLY_LETTER)
    if existing is None and target.is_file():
        existing = await asyncio.to_thread(read_text, target)
    template = (TEMPLATES / "reply" / "main.tex").read_text(encoding="utf-8")
    text = reply.letter(existing, template, threads)
    await rt.save_text(
        session,
        target,
        text,
        source=origin,
        why="the reply to the reviewers",
        principal=principal,
    )
    await session.events.publish({
        "type": "files_changed", "paths": [REPLY_LETTER], "origin": origin,
        "structural": existing is None,
    })
    return {"path": REPLY_LETTER, "points": len(threads), "created": existing is None}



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
    """Every file under `top`, never descending into excluded dirs or outside `top`.

    An in-project symlinked folder is followed safely (with cycle detection),
    while any symlink targeting outside `top` or targeting an excluded/control
    directory (`.git`, `.nexttex`, `build_dir`) is strictly skipped so a
    crafted link can never pull host or private files into a ZIP archive.
    """
    resolved_top = top.resolve()
    resolved_build = build_dir.resolve()
    seen: set[str] = set()

    def _allowed_target(candidate: Path) -> bool:
        try:
            real = Path(os.path.realpath(candidate))
            rel = real.relative_to(resolved_top)
        except (OSError, ValueError):
            return False
        if real == resolved_build or resolved_build in real.parents:
            return False
        if any(part in ARCHIVE_SKIPS for part in rel.parts):
            return False
        return True

    for parent, dirnames, filenames in os.walk(top, followlinks=True):
        here = Path(parent)
        real = os.path.realpath(parent)
        if real in seen:
            dirnames[:] = []
            continue
        seen.add(real)
        next_dirs: list[str] = []
        for name in dirnames:
            if name in ARCHIVE_SKIPS or here / name == build_dir:
                continue
            child = here / name
            if child.is_symlink() and not _allowed_target(child):
                continue
            next_dirs.append(name)
        dirnames[:] = next_dirs
        for name in filenames:
            item = here / name
            if item.is_symlink() and not _allowed_target(item):
                continue
            yield item


def _can_trigger_compile(request: Request, project_id: str) -> bool:
    ctx = get_context()
    if not ctx.auth.has_users():
        return True
    principal = current_principal(request)
    if principal is None:
        return False
    if principal.is_agent:
        return "compile" in (principal.scopes or ())
    if principal.is_admin:
        return True
    role = ctx.projects.role_for(project_id, principal.id)
    return role in ("owner", "editor")


@router.get("/api/projects/{project_id}/download")
async def download(
    request: Request,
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
        session = rt.session_for(project_id)
        allow_build = _can_trigger_compile(request, project_id)
        state = session.documents.get(document) if document else None
        if state is None and document:
            target = rt.safe_resolve_user_path(session, document, for_write=False)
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
                pdf = await _project_pdf(session, transient, allow_build=allow_build)
            finally:
                transient.compiler.cleanup()
        else:
            if state is None:
                state = rt.document(session)
            pdf = await _project_pdf(session, state, allow_build=allow_build)
            transient = state
        name = Path(transient.path).stem
        # Whole, for the reason `_whole_pdf` gives: a build the writer's
        # typing started a moment after `_project_pdf` returned rewrites
        # this inode under a streaming response.  Rarer than the preview
        # route meeting it, and a download that ends short is worse,
        # since it is the copy that leaves the machine.
        data = await rt.whole_pdf(pdf, pdf.stat())
        if data is None:
            raise HTTPException(
                503, "the PDF is being rebuilt at this moment; try again",
                headers={"Retry-After": "1"},
            )
        return Response(
            content=data, media_type="application/pdf",
            headers={"Content-Disposition": rt.attachment_header(f"{name}.pdf")},
        )

    if format == "source":
        # One document's source, as a journal's or a preprint server's
        # upload wants it: `nexttex/bundle.py`. `comments=strip` takes the
        # comments out on the way.
        session = rt.session_for(project_id)
        state = session.documents.get(document) if document else None
        if state is not None:
            main = state.paths.main
        elif document:
            main = rt.safe_resolve(session, document)
            if not main.is_file() or main.suffix.lower() not in {".tex", ".ltx"}:
                raise HTTPException(404, "no such document")
        else:
            main = rt.document(session).paths.main
        root = session.project.root
        relative = session.project.relative(main)
        live = session.collab.open_texts()
        texts = await asyncio.to_thread(rt.project_texts, session)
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
            headers={"Content-Disposition": rt.attachment_header(f"{stem}-source.zip")},
        )

    if format in export.FORMATS:
        # Word, HTML or Markdown through pandoc, for the document named or
        # the one on screen.  A document that is not on the strip is any
        # `.tex` in the project that can build on its own, the same rule
        # the PDF branch applies; nothing is put on the strip for it.
        session = rt.session_for(project_id)
        state = session.documents.get(document) if document else None
        if state is not None:
            main = state.paths.main
        elif document:
            main = rt.safe_resolve(session, document)
            if not main.is_file() or main.suffix.lower() not in {".tex", ".ltx"}:
                raise HTTPException(404, "no such document")
            text = await asyncio.to_thread(read_text, main)
            if not deps.is_standalone(text or ""):
                raise HTTPException(
                    400, f"{document} cannot be converted by itself; it has no "
                    "\\documentclass and \\begin{document} of its own",
                )
        else:
            main = rt.document(session).paths.main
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
        headers = {"Content-Disposition": rt.attachment_header(name)}
        if said:
            # What became of the figures, for the download menu to show:
            # quoted, since a header carries no more than Latin-1.
            headers["X-NextTex-Export-Notes"] = url_quote(said)
        return Response(content=data, media_type=media, headers=headers)

    session = rt.SESSIONS.get(project_id)
    project = session.project if session else rt.REGISTRY.find(project_id)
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
    if target.is_file() and target.is_symlink():
        try:
            Path(os.path.realpath(target)).relative_to(project.root.resolve())
        except (OSError, ValueError):
            raise HTTPException(403, "symbolic links outside the project cannot be downloaded")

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
                        rt.log.warning("left out of the archive, gone mid-walk: %s", item)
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
        headers={"Content-Disposition": rt.attachment_header(f"{stem}.zip")},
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


async def _project_pdf(
    session: ProjectSession,
    document: DocumentState,
    *,
    allow_build: bool = True,
) -> Path:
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

    if not allow_build:
        if paths.pdf.is_file():
            return paths.pdf
        raise HTTPException(
            409,
            "No compiled PDF is available yet, and read-only access cannot start a LaTeX build.",
        )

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



def build_export_router() -> APIRouter:
    return router
