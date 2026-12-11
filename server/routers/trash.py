"""Project trash routes: list, restore, purge, and empty."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from nexttex.atomic import read_text
from server import runtime as rt
from server.session import spawn


def build_trash_router() -> APIRouter:
    router = APIRouter()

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
        for was, relative, file_id in zip(result["was"], result["restored"], result["ids"]):
            restored = session.project.root / relative
            session.collab.untrash(was, relative, read_text(restored), file_id)
            session.note_edit(restored, read_text(restored), None)
        session.schedule_compile()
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
            spawn(
                session.compile(document=state.path, cause="restore"),
                "the first build of a restored document",
            )
        return {"ok": True, **result}

    @router.delete("/api/projects/{project_id}/trash/{entry_id}")
    async def purge_trash(project_id: str, entry_id: str):
        """Delete one entry for good, along with the history of what it held."""
        session = rt.session_for(project_id)
        if session.trash.find(entry_id) is None:
            raise HTTPException(404, "no such trash entry")
        if not await asyncio.to_thread(session.trash.purge, entry_id):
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

    return router
