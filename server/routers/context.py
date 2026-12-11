"""Project context documents, memory, spelling dictionaries, grammar ignores, and prompt library."""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from nexttex import dictionaries, prompts
from nexttex.atomic import write_atomically
from nexttex.context import KINDS, MEMORY_MAX_CHARS
from nexttex.harness.workspace_sync import (
    AGENTS_FILENAME,
    CLAUDE_FILENAME,
    InstructionSyncResult,
    build_harness_distill_prompt,
    sync_project_commands,
    sync_project_instructions,
)
from nexttex.providers import NoAgent
from nexttex.safepath import is_safe_regular_file, read_text_nofollow
from server import runtime as rt

SUMMARY_MAX_CHARS = 32_000


def _read_summary(path: Path) -> str:
    text = read_text_nofollow(path, root=path.parent)
    return text.strip() if text is not None else ""


async def _publish_instruction_sync(session, result: InstructionSyncResult) -> None:
    """Fold newly synced `AGENTS.md`/`CLAUDE.md` changes into CRDT & file tree."""
    if not result.changed_files:
        return
    for rel in result.changed_files:
        target = session.project.root / rel
        session.mark_written(target)
        if target.is_file():
            try:
                rt.ingest(session, target, target.read_text(encoding="utf-8"))
            except OSError:
                pass
        else:
            session.collab.ingest(rel, None, gone=True)
    await session.events.publish({
        "type": "files_changed",
        "paths": list(result.changed_files),
        "origin": "",
        "structural": result.structural,
    })


async def _sync_instructions(session) -> InstructionSyncResult:
    # Flush pending CRDT edits so any in-flight edits to AGENTS.md/CLAUDE.md
    # land on disk before the managed context block is spliced in.
    session.collab.flush()
    result = await asyncio.to_thread(
        sync_project_instructions, session.project.root, session.context
    )
    await _publish_instruction_sync(session, result)
    return result


def _instruction_status(project_root: Path, *, active: bool | None = None) -> dict[str, object]:
    status: dict[str, object] = {
        "agents_md": (project_root / AGENTS_FILENAME).is_file(),
        "claude_md": (project_root / CLAUDE_FILENAME).is_file(),
    }
    if active is not None:
        status["active"] = active
        status["changed_files"] = []
    return status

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
    style_summary = _read_summary(session.context.style_summary)
    voice_summary = _read_summary(session.context.voice_summary)
    has_active = bool(session.context.memory_notes() or style_summary or voice_summary)
    return {
        "documents": [d.as_dict() for d in session.context.documents()],
        "stale": session.context.needs_distillation(),
        "summaries": {
            "style": style_summary,
            "voice": voice_summary,
        },
        "sync": _instruction_status(session.project.root, active=has_active),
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
        data = await item.read(rt.MAX_UPLOAD_BYTES + 1)
        if len(data) > rt.MAX_UPLOAD_BYTES:
            raise HTTPException(
                413,
                f"{Path(item.filename or 'that file').name} is over "
                f"{rt.size_label(rt.MAX_UPLOAD_BYTES)}.",
            )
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
    sync_result = await _sync_instructions(session)
    await session.events.publish({"type": "context_changed"})
    return {
        "added": added,
        "stale": session.context.needs_distillation(),
        "sync": sync_result.as_dict(),
    }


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
        "sync": _instruction_status(session.project.root),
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
    sync_result = await _sync_instructions(session)
    # The system prompt is fixed for a Claude client's lifetime, so the
    # agent has to be told the ground moved under it.
    changed = getattr(session.agent, "memory_changed", None)
    if callable(changed):
        changed()
    await session.events.publish({"type": "context_changed"})
    return {
        "text": saved,
        "notes": notes,
        "limit": MEMORY_MAX_CHARS,
        "sync": sync_result.as_dict(),
    }


@router.put("/api/projects/{project_id}/context/summary")
async def write_context_summary(
    project_id: str,
    kind: str = Body(...),
    text: str = Body(...),
):
    """Edit the distilled style or voice rules by hand and sync `AGENTS.md`."""
    session = rt.session_for(project_id)
    if kind not in {"style", "voice"}:
        raise HTTPException(400, "kind must be style or voice")
    body = text.strip()
    if len(body) > SUMMARY_MAX_CHARS:
        raise HTTPException(
            400,
            f"Summary is limited to {SUMMARY_MAX_CHARS} characters and that is {len(body)}.",
        )
    target = session.context.style_summary if kind == "style" else session.context.voice_summary
    if body:
        await asyncio.to_thread(write_atomically, target, body + "\n")
    else:
        await asyncio.to_thread(target.unlink, missing_ok=True)
    sync_result = await _sync_instructions(session)
    await session.events.publish({"type": "context_changed"})
    return {
        "kind": kind,
        "text": body,
        "stale": session.context.needs_distillation(),
        "sync": sync_result.as_dict(),
    }


@router.post("/api/projects/{project_id}/context/sync")
async def sync_context_to_harnesses(project_id: str):
    """Explicitly sync `AGENTS.md`/`CLAUDE.md` and harness commands for this project."""
    session = rt.session_for(project_id)
    inst = await _sync_instructions(session)
    cmds = await asyncio.to_thread(sync_project_commands, session.project.root)
    return {
        "instructions": inst.as_dict(),
        "commands": cmds.as_dict(),
    }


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
    sync_result = await _sync_instructions(session)
    await session.events.publish({"type": "context_changed"})
    return {"ok": True, "sync": sync_result.as_dict()}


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
    if path is None or not is_safe_regular_file(path, root=session.context.root):
        raise HTTPException(404, "the stored file is missing")
    return FileResponse(
        path, filename=document.filename,
        media_type=mimetypes.guess_type(document.filename)[0]
        or "application/octet-stream",
    )


@router.post("/api/projects/{project_id}/context/distill")
async def distill_context(project_id: str, kind: str = Body(..., embed=True)):
    """Turn uploaded documents into the short summary every harness reads.

    When TexBang runs external CLI/WebUI harnesses (`NoAgent`), this returns a
    concise terminal-ready instruction pointing the active harness at
    `.nexttex/context/extracted/*.txt` and `.nexttex/context/{kind}.md` so the
    user can run distillation directly in CodeX, Agy, Claude Code, or DSH.
    """
    session = rt.session_for(project_id)
    if kind not in {"style", "voice"}:
        raise HTTPException(400, "kind must be style or voice")
    if isinstance(session.agent, NoAgent):
        built = build_harness_distill_prompt(session.context, kind)
        if built is None:
            raise HTTPException(400, f"no {kind} documents to read")
        harness_prompt, output_rel = built
        await _sync_instructions(session)
        return {
            "started": False,
            "mode": "harness",
            "prompt": harness_prompt,
            "writes": output_rel,
        }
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
async def list_prompts(project_id: str):
    """Reusable prompts stored for this project (built-in + project `prompts/`)."""
    session = rt.session_for(project_id)
    found = await asyncio.to_thread(prompts.available, session.project.root)
    return {"prompts": [prompt.as_dict() for prompt in found]}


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
    await asyncio.to_thread(sync_project_commands, session.project.root)
    await session.events.publish({
        "type": "files_changed", "paths": [relative], "origin": origin, "structural": True,
    })
    return {"path": relative}



def build_context_router() -> APIRouter:
    return router
