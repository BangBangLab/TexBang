"""Project comment threads and inline suggestion acceptance routes."""

from __future__ import annotations

import re

from fastapi import APIRouter, Body, HTTPException, Request

from nexttex.atomic import read_text
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal

router = APIRouter()

#: What a thread id looks like, so one off a URL is checked before it is used.
_THREAD_ID = re.compile(r"c[0-9a-f]{12}")


def _thread_id(thread_id: str) -> str:
    if not _THREAD_ID.fullmatch(thread_id or ""):
        raise HTTPException(404, "there is no such thread")
    return thread_id


def _comment_call(action):
    """Run a comment action, turning its refusal into a sentence."""
    from server.collab.comments import CommentError

    try:
        return action()
    except CommentError as error:
        raise HTTPException(400, str(error))


@router.get("/api/projects/{project_id}/comments")
async def comments_list(request: Request, project_id: str):
    """Every thread in the project, where each one is now."""
    session = rt.session_for(project_id)
    return {"threads": rt.comments_for(session, current_principal(request)).listing()}


@router.post("/api/projects/{project_id}/comments")
async def comments_create(
    request: Request,
    project_id: str,
    path: str = Body(...),
    start: str = Body(...),
    end: str = Body(...),
    quote: str = Body(""),
    line: int = Body(1),
    body: str = Body(...),
    suggestion: str = Body(""),
):
    """A new thread on a range of one file, anchored by the browser that made
    it. The path goes through the same fence as every other route's.
    `suggestion` is the words it proposes in place of the quote (Q-046)."""
    session = rt.session_for(project_id)
    _target, relative = rt.safe_rel(session, path)
    principal = current_principal(request)
    made = _comment_call(
        lambda: rt.comments_for(session, principal).create(relative, start, end, quote, line, body, suggestion)
    )
    return {"id": made}


@router.post("/api/projects/{project_id}/comments/{thread_id}/accept")
async def comments_accept(request: Request, project_id: str, thread_id: str):
    """Take a thread's suggestion: its words go in place of the text it was
    written on, through the ordinary save, so the change is a version like
    any edit and reaches everybody, and the thread is resolved as accepted.
    Refused when the text has changed since the suggestion was made."""
    session = rt.session_for(project_id)
    principal = current_principal(request)
    comments = rt.comments_for(session, principal)
    relative, at, to, words = _comment_call(
        lambda: comments.suggested_change(_thread_id(thread_id))
    )
    target = rt.safe_resolve(session, relative)
    live = session.collab.open_texts().get(relative)
    current = live if live is not None else read_text(target)
    raw = current.encode("utf-8")
    after = (raw[:at] + words.encode("utf-8") + raw[to:]).decode("utf-8")
    await rt.save_text(session, target, after, why="Accepted a suggested change", principal=principal)
    _comment_call(lambda: comments.accepted(thread_id))
    session.schedule_compile()
    await session.events.publish({
        "type": "files_changed", "paths": [relative], "origin": "", "structural": False,
    })
    return {"ok": True, "path": relative}


@router.post("/api/projects/{project_id}/comments/{thread_id}/reply")
async def comments_reply(request: Request, project_id: str, thread_id: str, body: str = Body(..., embed=True)):
    session = rt.session_for(project_id)
    principal = current_principal(request)
    _comment_call(
        lambda: rt.comments_for(session, principal).reply(
            _thread_id(thread_id), body, agent=bool(principal and principal.is_agent)
        )
    )
    return {"ok": True}


@router.post("/api/projects/{project_id}/comments/{thread_id}/resolve")
async def comments_resolve(request: Request, project_id: str, thread_id: str, resolved: bool = Body(..., embed=True)):
    session = rt.session_for(project_id)
    principal = current_principal(request)
    _comment_call(lambda: rt.comments_for(session, principal).resolve(_thread_id(thread_id), resolved))
    return {"ok": True}


@router.delete("/api/projects/{project_id}/comments/{thread_id}")
async def comments_delete(request: Request, project_id: str, thread_id: str):
    session = rt.session_for(project_id)
    principal = current_principal(request)
    comments = rt.comments_for(session, principal)
    if principal is not None and principal.is_user and not principal.is_admin:
        role = get_context().projects.role_for(project_id, principal.id)
        if role != "owner":
            threads = comments.listing()
            target_thread = next((t for t in threads if t.get("id") == thread_id), None)
            if target_thread is not None and not target_thread.get("mine"):
                raise HTTPException(403, "Only the thread author or a project owner can delete this comment.")
    _comment_call(lambda: comments.delete(_thread_id(thread_id)))
    return {"ok": True}



def build_comments_router() -> APIRouter:
    return router
