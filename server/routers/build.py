"""LaTeX compilation, PDF serving, SyncTeX, lint, word counts, web previews, and structure routes."""

from __future__ import annotations

import asyncio
import functools
import json
import mimetypes
import os
import re
import shutil
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated
from urllib.parse import quote as url_quote

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from nexttex import (
    auxlabels,
    bibcheck,
    consistency,
    deps,
    equation,
    export,
    figures,
    headings,
    lint_explain,
    paperhtml,
    submission_text,
    submit,
    synctex,
    texstyles,
    usage,
    webbuild,
    webmap,
    wordcount,
)
from nexttex.atomic import read_text
from nexttex.compile import ProjectPaths, engine_for
from nexttex.config import ensure_tex_on_path
from nexttex.pdf_memo import PdfMemo
from server import runtime as rt
from server.context import get_context
from server.deps import can_write_project, current_principal
from server.pdf_split_routes import routes as pdf_split_routes
from server.pdf_splits import stamp as file_stamp
from server.revocation import register_handle
from server.events import CLOSED, spawn
from server.session import DocumentState, ProjectSession

router = APIRouter()
router.include_router(pdf_split_routes(rt.session_for, rt.safe_resolve))

@router.get("/api/projects/{project_id}/log")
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
    session = rt.session_for(project_id)
    # Named explicitly rather than through `document_for`, which falls back
    # to the main document for a name it does not know. That fallback is
    # right for callers written before several documents existed and wrong
    # here: a client asking for one document's log and being handed
    # another's would be told nothing about the substitution.
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = rt.document(session, document)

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



@router.get("/api/projects/{project_id}/figures")
async def figures_list(project_id: str, document: str = ""):
    """Every figure and table one document reaches, in reading order, for
    the Sections drawer's Figures list: the source's file, line, caption
    and labels, with the last build's number and page and the last PDF's
    resolution where there is one. Answers before any build, without the
    numbers, since the list is the source's."""
    session = rt.session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = rt.document(session, document)
    paths = state.paths
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})

    def run() -> list[dict]:
        numbers = auxlabels.read(paths.build_dir, paths.jobname)
        rows: list[dict[str, str]] = []
        if paths.pdf.is_file():
            rows = _PDF_MEMO.get(paths.pdf, "images", lambda: _picture_rows(paths.pdf)) or []
        return figures.listing(texts, state.path, numbers, rows)

    return {"document": state.path, "entries": await asyncio.to_thread(run)}


@router.get("/api/projects/{project_id}/headings")
async def headings_list(project_id: str, document: str = ""):
    """Every heading one document reaches, in reading order, for the
    Sections drawer's Typeset list: the source's file, line, kind, level
    and title, with the last build's number and page from its `.toc`.
    Answers before any build, without the numbers."""
    session = rt.session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "no such document")
    state = rt.document(session, document)
    paths = state.paths
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(rt.project_texts, session)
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
                workers = min(16, max(4, (os.cpu_count() or 8) // 2), len(unpaged))
                with ThreadPoolExecutor(max_workers=workers) as pool:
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




class EquationRequest(BaseModel):
    body: str = Field(max_length=equation.MAX_BODY)
    format: str = "svg"
    document: str = ""


@router.post("/api/projects/{project_id}/equation")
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
    session = rt.session_for(project_id)
    if request.document and request.document not in session.documents:
        raise HTTPException(404, "no such document")
    if request.format not in equation.FORMATS:
        raise HTTPException(400, f"{request.format!r} is not svg or png")
    state = rt.document(session, request.document)
    paths = state.paths
    live = session.collab.open_texts()
    main_source = live.get(state.path)
    if main_source is None:
        try:
            main_source = await asyncio.to_thread(paths.main.read_text, encoding="utf-8", errors="replace")
        except OSError as error:
            raise HTTPException(404, f"could not read {state.path}: {error}")
    engine = engine_for(main_source, session.project.config.engine, session.project.root, workdir=paths.workdir)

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



@router.get("/api/tools")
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




def _web_document(session, document: str) -> str:
    main = rt.safe_resolve(session, document)
    if not main.is_file() or main.suffix.lower() not in {".tex", ".ltx"}:
        raise HTTPException(404, "No such TeX document.")
    return session.project.relative(main)



@router.get("/api/projects/{project_id}/submission-text")
async def project_submission_text(project_id: str, document: str, field: submission_text.Field):
    session = rt.session_for(project_id)
    name = _web_document(session, document)
    live = session.collab.open_texts()
    try:
        result = await asyncio.to_thread(submission_text.extract, session.project, name, field, live)
    except submission_text.ConverterUnavailable as error:
        raise HTTPException(503, str(error)) from error
    except submission_text.ConversionError as error:
        raise HTTPException(422, str(error)) from error
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/api/projects/{project_id}/web-build")
async def build_project_website(project_id: str, document: str = Body(..., embed=True)):
    session = rt.session_for(project_id)
    name = _web_document(session, document)
    try:
        return await session.web_previews.request(name)
    except webbuild.SourceChanged as error:
        raise HTTPException(409, str(error))
    except webbuild.BuildError as error:
        raise HTTPException(422, str(error))


@router.get("/api/projects/{project_id}/web-preview/events")
async def website_preview_events(project_id: str, document: str, request: Request):
    session = rt.session_for(project_id)
    name = _web_document(session, document)
    principal = current_principal(request)

    async def stream():
        with session.web_previews.watch(name) as updates:
            def _force_close() -> None:
                while True:
                    try:
                        updates.put_nowait(CLOSED)
                        return
                    except asyncio.QueueFull:
                        try:
                            updates.get_nowait()
                        except asyncio.QueueEmpty:
                            return

            unregister = (
                register_handle(
                    principal.id,
                    project_id=project_id,
                    session_id=principal.session_id,
                    write_only=False,
                    close_cb=_force_close,
                )
                if principal is not None
                else None
            )
            try:
                yield "retry: 2000\n\n"
                while not await request.is_disconnected():
                    item = await rt.next_or_stop(updates, 15)
                    if item is rt.STOPPED or item is CLOSED:
                        return
                    yield ": keepalive\n\n" if item is None else f"data: {json.dumps(item)}\n\n"
                    if session.web_previews.closed:
                        return
            finally:
                if unregister is not None:
                    unregister()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/projects/{project_id}/web-source-map/{build_id}")
async def website_source_map(project_id: str, build_id: str, document: str):
    project_root = rt.REGISTRY.path_for(project_id)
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


@router.get("/api/projects/{project_id}/web-builds/{build_id}/{asset:path}")
async def project_website_asset(project_id: str, build_id: str, asset: str,
                                embed: bool = False, theme: paperhtml.Theme = "auto"):
    if rt.REGISTRY.path_for(project_id) is None or not re.fullmatch(r"[0-9a-f]{64}", build_id):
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



@router.get("/api/projects/{project_id}/symbols")
async def project_symbols(project_id: str):
    """Labels, citation keys, figures and macros, for autocomplete and the
    hover; each label with the number and page its last build gave it.

    The numbers come from the build directory's `.aux` files rather than
    from the source scan, which cannot know them, and are read on every
    ask: the files are small, and the editor asks once per build.
    """
    session = rt.session_for(project_id)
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



#: What a browser may say asked for a build.
BUILD_CAUSES = {"open", "rebuild", "page"}


@router.post("/api/projects/{project_id}/compile")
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
    session = rt.session_for(project_id)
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


@router.get("/api/projects/{project_id}/documents")
async def list_documents(project_id: str):
    """What is previewed, what could be, and which document reads what.

    The `owners` map goes to the browser so the editor can mark the right
    preview stale on a keystroke rather than waiting for the server to say
    so a debounce later.
    """
    session = rt.session_for(project_id)
    return {**session.documents_payload(), "autocompile": session.project.config.autocompile}


@router.post("/api/projects/{project_id}/previews")
async def add_preview(request: Request, project_id: str, path: str = Body(..., embed=True)):
    """Preview the document a file belongs to, and bring it in front."""
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
    if target.suffix.lower() not in (".tex", ".ltx") or not target.is_file():
        raise HTTPException(400, "only a .tex file in the project can be previewed")
    principal = current_principal(request)
    if not can_write_project(principal, project_id):
        # Viewers may switch among already-registered previews in their own
        # personal preferences, but cannot mutate shared `.nexttex/previews.json`,
        # change global focus, or trigger compiles.
        relative = session.project.relative(target)
        payload = session.documents_payload()
        owners = payload.get("owners") or {}
        chosen = relative if relative in session.documents else owners.get(relative)
        if not chosen or chosen not in session.documents:
            raise HTTPException(
                403,
                "Only editors or project owners can register new preview documents.",
            )
        if principal is not None and principal.is_user:
            get_context().auth.set_preference(
                principal.id,
                f"project:{project_id}",
                "previews",
                {"visible": chosen, "previews": payload.get("previews", [])},
            )
        payload["visible"] = chosen
        return {**payload, "document": chosen}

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


@router.delete("/api/projects/{project_id}/previews")
async def remove_preview(request: Request, project_id: str, path: str):
    principal = current_principal(request)
    if not can_write_project(principal, project_id):
        raise HTTPException(403, "Only editors or project owners can remove preview documents.")
    session = rt.session_for(project_id)
    try:
        await session.unregister_preview(path)
    except ValueError as error:
        raise HTTPException(409, str(error))
    payload = session.documents_payload()
    if principal is not None and principal.is_user:
        get_context().auth.set_preference(
            principal.id,
            f"project:{project_id}",
            "previews",
            {"visible": payload.get("visible", ""), "previews": payload.get("previews", [])},
        )
    return payload


@router.post("/api/projects/{project_id}/editor")
async def editor_state(request: Request, project_id: str, state: dict = Body(...)):
    session = rt.session_for(project_id)
    if not can_write_project(current_principal(request), project_id):
        return {"ok": True}
    session.set_editor_state(state)
    return {"ok": True}


def _pdf_etag(jobname: str, mtime_ns: int, size: int) -> str:
    # Jobnames distinguish documents behind the same route. Escape them so
    # Unicode, spaces and literal percent signs have distinct ASCII tags.
    return f'W/"{url_quote(jobname, safe="")}-{mtime_ns}-{size}"'


@router.get("/api/projects/{project_id}/pdf")
async def get_pdf(project_id: str, request: Request, document: str = ""):
    session = rt.session_for(project_id)
    if document and document not in session.documents:
        raise HTTPException(404, "This document is no longer being previewed.")
    state = rt.document(session, document)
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
    data = await rt.whole_pdf(pdf, stat)
    if data is None:
        return Response(status_code=503, headers={"Retry-After": "1"})
    return Response(
        content=data, media_type="application/pdf",
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )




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


@router.get("/api/projects/{project_id}/synctex/inverse")
async def synctex_inverse(
    project_id: str, page: int, x: float, y: float, document: str = "", pdf_etag: str | None = None,
):
    """PDF click to source position."""
    session = rt.session_for(project_id)
    paths = rt.document(session, document, pinned=True).paths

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


@router.get("/api/projects/{project_id}/synctex/forward")
async def synctex_forward(
    project_id: str, path: str, line: int, column: int = 0, document: str = ""
):
    """Source position to places on the page."""
    session = rt.session_for(project_id)
    state = rt.document(session, document, pinned=True)
    target = rt.safe_resolve(session, path)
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


@router.get("/api/projects/{project_id}/words")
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
    session = rt.session_for(project_id)
    if not _texcount():
        return {"words": None, "scope": scope}
    argv = ["texcount", "-q", "-total", "-1", "-sum"]
    chosen: list[str] | None = None
    if first and last and path:
        source = rt.safe_resolve(session, path)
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
        state = rt.document(session)
        main_file = state.paths.main
        argv += ["-inc", str(main_file)]
        read = sorted(session.deps.reachable([state.path]))
        files = [main_file] + [session.project.root / name for name in read]
        key = ("document", str(main_file),
               await asyncio.to_thread(wordcount.stamps, files))
    else:
        if not path:
            return {"words": None, "scope": scope}
        target = rt.safe_resolve(session, path)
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


@router.get("/api/projects/{project_id}/lint")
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
    session = rt.session_for(project_id)
    target = rt.safe_resolve(session, path)
    if target.suffix.lower() == ".bib":
        live = session.collab.open_texts()
        texts = await asyncio.to_thread(rt.project_texts, session)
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
        texts = await asyncio.to_thread(rt.project_texts, session)
        texts.update({name: body for name, body in live.items() if name in texts})
        relative = session.project.relative(target)
        style = await asyncio.to_thread(consistency.check, texts, relative)
    if not shutil.which("chktex"):
        return {"diagnostics": style}
    rcfile = Path(__file__).resolve().parents[2] / ".chktexrc"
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



def build_build_router() -> APIRouter:
    return router
