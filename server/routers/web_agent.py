"""FastAPI router for multi-user Web Agent conversations and per-user LLM settings."""

from __future__ import annotations

import asyncio
from typing import Callable

from fastapi import APIRouter, Body, HTTPException, Request

from server.context import get_context
from server.deps import current_principal
from texbang.web_agent_manager import WebAgentError


def _http_error(exc: WebAgentError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def build_web_agent_router(
    *,
    session_for: Callable[[str], object],
    get_settings: Callable[[], object],
) -> APIRouter:
    router = APIRouter()

    # --- Per-user LLM API key / gateway override --------------------------

    @router.get("/api/auth/llm")
    async def get_user_llm(request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        ctx = get_context()
        return ctx.web_agent.user_llm_summary(principal, get_settings())

    @router.put("/api/auth/llm")
    async def put_user_llm(
        request: Request,
        baseUrl: str | None = Body(None),
        model: str | None = Body(None),
        apiKey: str | None = Body(None),
        clearApiKey: bool = Body(False),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        ctx = get_context()
        try:
            return ctx.web_agent.update_user_llm_config(
                principal,
                base_url=baseUrl,
                model=model,
                api_key=apiKey,
                clear_api_key=bool(clearApiKey),
                instance_settings=get_settings(),
            )
        except WebAgentError as exc:
            raise _http_error(exc)

    @router.delete("/api/auth/llm")
    async def delete_user_llm(request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        ctx = get_context()
        try:
            return ctx.web_agent.clear_user_llm_config(principal, get_settings())
        except WebAgentError as exc:
            raise _http_error(exc)

    # --- Multi-conversation threads (shared & private) --------------------

    @router.get("/api/projects/{project_id}/agent/conversations")
    async def list_conversations(project_id: str, request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = session_for(project_id)
        ctx = get_context()
        convs = ctx.web_agent.list_conversations(project_id, principal)
        active = ctx.web_agent.get_active_conversation(project_id, principal)
        remote = ctx.web_agent.remote_exec_status(project_id)
        return {
            "conversations": [c.to_dict(principal) for c in convs],
            "activeConversationId": active.id,
            "busy": bool(session.agent.busy),
            "remoteExec": remote,
        }

    @router.post("/api/projects/{project_id}/agent/conversations")
    async def create_conversation(
        project_id: str,
        request: Request,
        title: str = Body("", embed=True),
        visibility: str = Body("shared", embed=True),
        activate: bool = Body(True, embed=True),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = session_for(project_id)
        ctx = get_context()
        effective = ctx.web_agent.resolve_llm_config(principal, get_settings())
        try:
            conv = ctx.web_agent.create_conversation(
                project_id,
                principal,
                session.project.state_dir,
                title=title,
                visibility=visibility,
                provider=effective.provider,
                model=effective.model,
            )
            if activate:
                ctx.web_agent.set_active_conversation(project_id, conv.id, principal)
        except WebAgentError as exc:
            raise _http_error(exc)
        if conv.visibility == "shared":
            await session.events.publish({
                "type": "agent_conversations_changed",
                "projectId": project_id,
            })
        return {
            "conversation": conv.to_dict(principal),
            "activeConversationId": conv.id if activate else ctx.web_agent.get_active_conversation(project_id, principal).id,
        }

    @router.patch("/api/projects/{project_id}/agent/conversations/{conv_id}")
    async def update_conversation(
        project_id: str,
        conv_id: str,
        request: Request,
        title: str | None = Body(None, embed=True),
        visibility: str | None = Body(None, embed=True),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = session_for(project_id)
        ctx = get_context()
        role = ctx.projects.role_for(project_id, principal.id) if principal.is_user else None
        try:
            conv = ctx.web_agent.update_conversation(
                project_id,
                conv_id,
                principal,
                project_role=role,
                title=title,
                visibility=visibility,
            )
        except WebAgentError as exc:
            raise _http_error(exc)
        await session.events.publish({
            "type": "agent_conversations_changed",
            "projectId": project_id,
        })
        return {"conversation": conv.to_dict(principal)}

    @router.delete("/api/projects/{project_id}/agent/conversations/{conv_id}")
    async def delete_conversation(project_id: str, conv_id: str, request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = session_for(project_id)
        if session.agent.busy and getattr(session, "_loaded_conv_id", "") == conv_id:
            raise HTTPException(409, "Cannot delete a conversation while a turn is running.")
        ctx = get_context()
        role = ctx.projects.role_for(project_id, principal.id) if principal.is_user else None
        try:
            ctx.web_agent.delete_conversation(
                project_id,
                conv_id,
                principal,
                session.project.state_dir,
                project_role=role,
            )
        except WebAgentError as exc:
            raise _http_error(exc)
        session._conv_transcripts.pop(conv_id, None)
        if getattr(session, "_loaded_conv_id", "") == conv_id:
            session._loaded_conv_id = ""
            session._active_transcript = None
        fallback = ctx.web_agent.get_active_conversation(project_id, principal)
        await session.events.publish({
            "type": "agent_conversations_changed",
            "projectId": project_id,
        })
        return {"ok": True, "activeConversationId": fallback.id}

    @router.post("/api/projects/{project_id}/agent/conversations/{conv_id}/activate")
    async def activate_conversation(project_id: str, conv_id: str, request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = session_for(project_id)
        ctx = get_context()
        try:
            conv = ctx.web_agent.set_active_conversation(project_id, conv_id, principal)
            tpath = ctx.web_agent.transcript_path(session.project.state_dir, conv)
        except WebAgentError as exc:
            raise _http_error(exc)
        transcript = session.transcript_for(conv.id, tpath)
        items = await asyncio.to_thread(transcript.items)
        busy = bool(session.agent.busy and getattr(session, "_loaded_conv_id", "") == conv.id)
        return {
            "conversation": conv.to_dict(principal),
            "items": items,
            "busy": busy,
        }

    return router
