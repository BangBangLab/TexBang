"""Project context documents, memory, spelling dictionaries, grammar ignores, and prompt library."""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from nexttex import dictionaries, prompts
from nexttex.context import KINDS, MEMORY_MAX_CHARS
from nexttex.harness.registry import default_slash_commands
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal

router = APIRouter()

@router.get("/api/dictionaries")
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


@router.get("/api/dictionaries/{code}/{name}")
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



@router.get("/api/projects/{project_id}/context")
async def list_context(project_id: str):
    session = rt.session_for(project_id)
    return {
        "documents": [d.as_dict() for d in session.context.documents()],
        "stale": session.context.needs_distillation(),
    }


@router.post("/api/projects/{project_id}/context")
async def add_context(
    project_id: str,
    kind: str = Form(...),
    note: str = Form(""),
    files: list[UploadFile] = File(...),
):
    session = rt.session_for(project_id)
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
                f"{rt.size_label(item.size or 0)}, and one file may be up to "
                f"{rt.size_label(rt.MAX_UPLOAD_BYTES)}.",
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


@router.get("/api/projects/{project_id}/context/memory")
async def read_memory(project_id: str):
    session = rt.session_for(project_id)
    return {
        # The text is what a hand edit works on; the notes are what the
        # panel shows, because the file's own heading is scaffolding rather
        # than something the writer asked to be remembered.
        "text": session.context.memory_text(),
        "notes": session.context.memory_notes(),
        "limit": MEMORY_MAX_CHARS,
    }


@router.put("/api/projects/{project_id}/context/memory")
async def write_memory(project_id: str, text: str = Body(..., embed=True)):
    """Edit by hand what the agent was asked to remember.

    The distilled summaries beside it are meant to be corrected rather than
    regenerated, and memory is more so: it is the one thing here the writer
    dictated in the first place.
    """
    session = rt.session_for(project_id)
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


@router.get("/api/projects/{project_id}/dictionary")
async def read_dictionary(project_id: str):
    """The words this writer has said are spelled correctly.

    Per project rather than per machine: the vocabulary of a dissertation on
    excited-state dynamics has nothing to say about the next document, and a
    shared list would slowly stop flagging anything.
    """
    return {"words": rt.session_for(project_id).dictionary.words()}


@router.post("/api/projects/{project_id}/dictionary")
async def add_to_dictionary(project_id: str, word: str = Body(..., embed=True)):
    return {"words": rt.session_for(project_id).dictionary.add(word)}


@router.get("/api/projects/{project_id}/grammar-ignored")
async def read_grammar_ignored(project_id: str):
    """The grammar findings this project says to leave alone, one key each:
    the rule's kind and the words it found."""
    return {"keys": rt.session_for(project_id).grammar_ignores.words()}


@router.post("/api/projects/{project_id}/grammar-ignored")
async def ignore_grammar(project_id: str, key: str = Body(..., embed=True)):
    return {"keys": rt.session_for(project_id).grammar_ignores.add(key)}


@router.delete("/api/projects/{project_id}/grammar-ignored")
async def unignore_grammar(project_id: str, key: str):
    return {"keys": rt.session_for(project_id).grammar_ignores.remove(key)}


@router.delete("/api/projects/{project_id}/dictionary")
async def remove_from_dictionary(project_id: str, word: str):
    """Undo an addition.

    Here because the alternative to a mistaken click is editing
    `.nexttex/dictionary.txt` by hand, and a writer should not have to know
    that file exists to take back one word.
    """
    return {"words": rt.session_for(project_id).dictionary.remove(word)}


@router.delete("/api/projects/{project_id}/context/{document_id}")
async def remove_context(project_id: str, document_id: str):
    session = rt.session_for(project_id)
    removed = session.context.remove(document_id)
    if not removed:
        raise HTTPException(404, "no such document")
    await session.events.publish({"type": "context_changed"})
    return {"ok": True}


@router.get("/api/projects/{project_id}/context/{document_id}/file")
async def context_file(project_id: str, document_id: str, text: bool = False):
    session = rt.session_for(project_id)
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


@router.post("/api/projects/{project_id}/context/distill")
async def distill_context(project_id: str, kind: str = Body(..., embed=True)):
    """Turn uploaded documents into the short summary the agent actually reads.

    The documents themselves are far too long to sit in every prompt: a
    handbook is ninety pages. The agent reads them once, here, and writes a
    page of rules that goes into the system prompt from then on.
    """
    session = rt.session_for(project_id)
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


@router.get("/api/projects/{project_id}/prompts")
async def list_prompts(project_id: str, request: Request):
    """The reusable prompts a `/` in the composer can name: the four that
    ship with NextTex, the project's own under `prompts/`, plus the active
    coding harness's native slash commands."""
    session = rt.session_for(project_id)
    found = await asyncio.to_thread(prompts.available, session.project.root)
    principal = current_principal(request)
    effective = get_context().web_agent.resolve_llm_config(principal, rt.SETTINGS)
    commands: list[dict] = []
    if effective.provider == session.provider:
        getter = getattr(session.agent, "slash_commands", None)
        if callable(getter):
            commands = list(getter())
    if not commands:
        for runtime in session.agent_runtimes._runtimes.values():
            if runtime.provider == effective.provider:
                getter = getattr(runtime.agent, "slash_commands", None)
                if callable(getter):
                    commands = list(getter())
                    break
    if not commands:
        commands = default_slash_commands(effective.provider)
    return {"prompts": [prompt.as_dict() for prompt in found], "commands": commands}


@router.post("/api/projects/{project_id}/prompts/copy")
async def copy_prompt(project_id: str, name: str = Body(..., embed=True), origin: str = Body("")):
    """Put a built-in prompt into the project as `prompts/<name>.md`, so a
    group can edit it and commit it; the copy then replaces the built-in.
    Through the ordinary save, so the file gets a version and the tree
    hears about it.  A name that is already the project's own is refused
    rather than overwritten."""
    session = rt.session_for(project_id)
    if not prompts.NAME.match(name or ""):
        raise HTTPException(400, "not a prompt name")
    found = {prompt.name: prompt for prompt in prompts.available(session.project.root)}.get(name.lower())
    if found is None:
        raise HTTPException(404, "no such prompt")
    if found.source == "project":
        raise HTTPException(409, f"prompts/{found.name}.md is already the project's own")
    relative = f"{prompts.PROMPTS_DIR}/{found.name}.md"
    target = rt.safe_resolve(session, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    await rt.save_text(session, target, found.text + "\n", source=origin)
    await session.events.publish({
        "type": "files_changed", "paths": [relative], "origin": origin, "structural": True,
    })
    return {"path": relative}



def build_context_router() -> APIRouter:
    return router
