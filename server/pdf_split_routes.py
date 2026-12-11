"""Authenticated project routes for the publication PDF and its named parts."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from nexttex.deps import is_standalone
from nexttex.pdf_parts import SplitError


@contextmanager
def report():
    try:
        yield
    except SplitError as error:
        raise HTTPException(error.status, detail=error.detail) from error
    except ModuleNotFoundError as error:
        if error.name != "pypdf":
            raise
        raise HTTPException(503, detail={"code": "missing_pdf_library", "message": "This server needs pypdf for PDF splits."}) from error


class _PinnedResponse(FileResponse):
    def __init__(self, path, lease, **kwargs):
        super().__init__(path, **kwargs)
        self.lease = lease
        self._released = False

    def _release_sync(self) -> None:
        if self._released:
            return
        self._released = True
        self.lease.__exit__(None, None, None)

    def __del__(self):
        try:
            self._release_sync()
        except Exception:
            pass

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await asyncio.shield(asyncio.to_thread(self._release_sync))
            except BaseException:
                self._release_sync()


def routes(session_for, safe):
    router = APIRouter(prefix="/api/projects/{project_id}")

    def document_name(session, value):
        if not isinstance(value, str) or not value:
            raise HTTPException(422, "Name a TeX root document.")
        path = safe(session, value)
        if not path.is_file() or path.suffix.lower() not in (".tex", ".ltx"):
            raise HTTPException(404, "No such TeX document.")
        relative = session.project.relative(path)
        if relative not in session.documents and not is_standalone(path.read_text(encoding="utf-8", errors="replace")):
            raise HTTPException(422, "This file is not a standalone TeX document.")
        return relative

    @router.get("/pdf-split/settings")
    async def get_settings(project_id: str, document: str, schema: int = 1):
        session = session_for(project_id)
        name = document_name(session, document)
        with report():
            return await asyncio.to_thread(session.pdf_splits.state, name, schema == 2)

    @router.put("/pdf-split/settings")
    async def put_settings(project_id: str, payload: dict = Body(...), document: str | None = None, schema: int = 1):
        session = session_for(project_id)
        name = document_name(session, payload.get("document", document))
        if document is not None and name != document_name(session, document):
            raise HTTPException(422, "Two different root documents were named.")
        with report():
            state = await asyncio.to_thread(session.pdf_splits.update, name, payload.get("revision"),
                                            payload.get("settings"), schema == 2)
        if state["revision"] != payload.get("revision"):
            await session.events.publish({"type": "pdf_split_changed", "document": name, "revision": state["revision"]})
        return state

    @router.post("/pdf-split")
    async def prepare(project_id: str, payload: dict = Body(...)):
        session = session_for(project_id)
        name = document_name(session, payload.get("document"))
        service = session.pdf_splits
        revision = payload.get("revision")
        with report():
            state = await asyncio.to_thread(service.config, name)
            service.expect_revision(state, revision)
            sid = payload.get("snapshotId")
            choices = payload.get("choices")
            if choices is not None and not isinstance(choices, dict):
                raise SplitError("invalid_choice", "Provide a mapping of snapshot choices.")
            if sid is None and choices and any(value not in ({}, None) for value in choices.values()):
                raise SplitError("invalid_choice", "Select a PDF version before confirming its pages.")
            if sid is None:
                sid = await service.ensure(session, name)
            return await asyncio.to_thread(service.manifest, name, revision, sid, choices)

    async def asset(project_id, export_id, name):
        service = session_for(project_id).pdf_splits
        lease = service.asset(export_id, name)
        with report():
            path, filename, media, inline = await asyncio.to_thread(lease.__enter__)
        try:
            return _PinnedResponse(path, lease, media_type=media, filename=filename,
                                   content_disposition_type="inline" if inline else "attachment",
                                   headers={"Cache-Control": "private, no-cache"})
        except BaseException:
            await asyncio.to_thread(lease.__exit__, None, None, None)
            raise

    @router.get("/pdf-splits/{export_id}/full.pdf")
    async def full(project_id: str, export_id: str):
        return await asset(project_id, export_id, "full.pdf")

    @router.get("/pdf-splits/{export_id}/parts/{part_id}.pdf")
    async def part(project_id: str, export_id: str, part_id: str):
        return await asset(project_id, export_id, "parts/" + part_id + ".pdf")

    @router.get("/pdf-splits/{export_id}/all.zip")
    async def archive(project_id: str, export_id: str):
        return await asset(project_id, export_id, "all.zip")

    return router
