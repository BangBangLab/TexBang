"""Routes for agent-published sandboxed HTML pages and their persisted state."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from nexttex import auth
from nexttex.pages import (
    MAX_STATE_BYTES,
    Pages,
    policy as page_policy,
    stored as page_stored,
    themed,
)
from server import runtime as rt
from server.deps import can_write_project, current_principal, trusted_base_url


def build_agent_pages_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/projects/{project_id}/pages")
    async def list_pages(project_id: str):
        session = rt.session_for(project_id)
        return {"pages": Pages(session.project.state_dir).list()}

    @router.get("/api/projects/{project_id}/pages/{name}")
    async def serve_page(project_id: str, name: str, request: Request, theme: str = ""):
        session = rt.session_for(project_id)
        pages = Pages(session.project.state_dir)
        body = pages.read(name)
        if body is None:
            raise HTTPException(404, "no such page")
        base_url = trusted_base_url(request)
        writable = can_write_project(current_principal(request), project_id)
        if writable:
            state_url = f"{base_url}/api/projects/{project_id}/pages/{name}/state"
            storage_url: str | None = f"{state_url}?key={pages.key(name)}"
            csp = page_policy(base_url, state_url)
        else:
            # Read-only viewers receive the page's current snapshot without the
            # write key so they cannot mutate shared page state via `/state`.
            storage_url = None
            csp = page_policy(base_url, None)
        body = page_stored(themed(body, theme), pages.state(name), storage_url)
        return Response(
            content=body,
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Security-Policy": csp,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            },
        )

    @router.post("/api/projects/{project_id}/pages/{name}/state")
    async def save_page_state(project_id: str, name: str, request: Request, key: str = ""):
        session = rt.SESSIONS.get(project_id)
        project = session.project if session else rt.REGISTRY.find(project_id)
        pages = Pages(project.state_dir) if project else None
        known = pages.key(name) if pages else None
        if known is None or not key or not auth.same_secret(key, known):
            raise HTTPException(403, "not this page's key")
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > 2 * MAX_STATE_BYTES:
            raise HTTPException(413, "that is more than a page keeps")
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > 2 * MAX_STATE_BYTES:
                raise HTTPException(413, "that is more than a page keeps")
        try:
            posted = json.loads(raw.decode("utf-8"))
            changes = posted.get("set") or {} if isinstance(posted, dict) else None
            if not isinstance(changes, dict):
                raise ValueError("not a patch")
            kept = pages.merge_state(name, changes, bool(posted.get("clear")))
        except (ValueError, UnicodeDecodeError) as error:
            raise HTTPException(400, str(error) or "not a patch")
        return JSONResponse({"keys": len(kept)}, headers={"Access-Control-Allow-Origin": "*"})

    @router.delete("/api/projects/{project_id}/pages/{name}")
    async def delete_page(project_id: str, name: str):
        session = rt.session_for(project_id)
        if not Pages(session.project.state_dir).delete(name):
            raise HTTPException(404, "no such page")
        return {"deleted": name}

    return router
