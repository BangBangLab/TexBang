"""Routes for external SSH/Coding Agent tokens, Streamable HTTP MCP, REST Agent API and Presence."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response

from server.agent_tools import tools_for
from server.context import get_context
from server.deps import client_ip, require_principal, require_user, trusted_base_url
from server.revocation import revoke_principal
from texbang.agent_gateway import AgentGatewayError
from texbang.mcp_server import dispatch_mcp_request
from texbang.models import Principal


def build_agent_api_router(
    *,
    session_for: Callable[[str], Any],
    safe_resolve: Callable[[Any, str], Path],
    save_text: Callable[..., Awaitable[str | None]],
    comments_for: Callable[[Any, Principal | None], Any],
    wake_ssh_sync: Callable[[str], None],
    ensure_project_registered: Callable[[str], None],
) -> APIRouter:
    router = APIRouter()

    _broadcast_presence, _execute_tool = tools_for(
        session_for=session_for, safe_resolve=safe_resolve, save_text=save_text, comments_for=comments_for,
        wake_ssh_sync=wake_ssh_sync,
    )

    # --- Token lifecycle (project admin) ----------------------------------

    @router.get("/api/projects/{project_id}/agent-tokens")
    async def list_agent_tokens(request: Request, project_id: str):
        require_user(request)
        ensure_project_registered(project_id)
        now = time.time()
        tokens = get_context().agent_gw.list_tokens(project_id)
        return {"tokens": [t.to_dict(now) for t in tokens]}

    @router.post("/api/projects/{project_id}/agent-tokens")
    async def create_agent_token(
        request: Request,
        project_id: str,
        agentName: str = Body(...),
        scopes: list[str] = Body(default=["read", "write", "compile", "comment"]),
        ttlDays: int | None = Body(30),
    ):
        principal = require_user(request)
        ensure_project_registered(project_id)
        try:
            raw_token, record = get_context().agent_gw.create_token(
                project_id,
                agentName,
                scopes=scopes,
                created_by=principal.id,
                ttl_days=ttlDays,
            )
        except AgentGatewayError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            principal,
            action="agent.token_created",
            target_type="agent_token",
            target_id=record.id,
            ip_address=client_ip(request),
            detail={"projectId": project_id, "agentName": record.agent_name, "scopes": list(record.scopes)},
        )
        mcp_url = f"{trusted_base_url(request)}/api/mcp/{project_id}"
        return {
            "token": raw_token,
            "record": record.to_dict(time.time()),
            "mcpUrl": mcp_url,
            "mcpConfig": {
                "mcpServers": {
                    f"texbang-{project_id[:8]}": {
                        "type": "http",
                        "url": mcp_url,
                        "headers": {"Authorization": f"Bearer {raw_token}"},
                    }
                }
            },
        }

    @router.delete("/api/projects/{project_id}/agent-tokens/{token_id}")
    async def revoke_agent_token(request: Request, project_id: str, token_id: str):
        principal = require_user(request)
        ensure_project_registered(project_id)
        try:
            record = get_context().agent_gw.revoke_token(project_id, token_id)
        except AgentGatewayError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            principal,
            action="agent.token_revoked",
            target_type="agent_token",
            target_id=token_id,
            ip_address=client_ip(request),
            detail={"projectId": project_id, "agentName": record.agent_name},
        )
        await revoke_principal(f"agt:{token_id}", project_id=project_id, stop_dsh=False)
        return {"record": record.to_dict(time.time())}

    @router.get("/api/projects/{project_id}/agent-presence")
    async def get_agent_presence(project_id: str):
        return {"agents": get_context().agent_gw.presence.active_for(project_id)}

    # --- Streamable HTTP MCP Server ---------------------------------------

    @router.get("/api/mcp/{project_id}")
    async def mcp_info(project_id: str):
        return {"protocol": "mcp", "transport": "streamable-http", "projectId": project_id}

    @router.post("/api/mcp/{project_id}")
    async def mcp_endpoint(request: Request, project_id: str):
        principal = require_principal(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Expected JSON-RPC 2.0 body.")
        reply = await dispatch_mcp_request(
            body,
            project_id=project_id,
            principal=principal,
            executor=lambda name, args: _execute_tool(project_id, principal, name, args),
        )
        if reply is None:
            return Response(status_code=202)
        return reply

    @router.delete("/api/mcp/{project_id}")
    async def mcp_close(project_id: str):
        return Response(status_code=204)

    # --- Equivalent REST Agent API v1 (for simple curl / scripts over SSH) --

    @router.get("/api/agent-api/v1/projects/{project_id}/files")
    async def rest_list_files(request: Request, project_id: str):
        principal = require_principal(request)
        return await _execute_tool(project_id, principal, "texbang_list_files", {})

    @router.get("/api/agent-api/v1/projects/{project_id}/file")
    async def rest_read_file(
        request: Request,
        project_id: str,
        path: str = Query(...),
        start_line: int | None = Query(None),
        end_line: int | None = Query(None),
    ):
        principal = require_principal(request)
        try:
            return await _execute_tool(
                project_id,
                principal,
                "texbang_read_file",
                {"path": path, "start_line": start_line, "end_line": end_line},
            )
        except AgentGatewayError as error:
            raise HTTPException(error.status, str(error)) from error

    @router.post("/api/agent-api/v1/projects/{project_id}/edit")
    async def rest_edit_file(request: Request, project_id: str, payload: dict = Body(...)):
        principal = require_principal(request)
        try:
            return await _execute_tool(project_id, principal, "texbang_edit_file", payload)
        except AgentGatewayError as error:
            raise HTTPException(error.status, str(error)) from error

    @router.post("/api/agent-api/v1/projects/{project_id}/compile")
    async def rest_compile(request: Request, project_id: str, payload: dict = Body(default={})):
        principal = require_principal(request)
        try:
            return await _execute_tool(project_id, principal, "texbang_compile", payload)
        except AgentGatewayError as error:
            raise HTTPException(error.status, str(error)) from error

    @router.get("/api/agent-api/v1/projects/{project_id}/diagnostics")
    async def rest_diagnostics(request: Request, project_id: str, document: str = Query("")):
        principal = require_principal(request)
        return await _execute_tool(project_id, principal, "texbang_get_diagnostics", {"document": document})

    @router.get("/api/agent-api/v1/projects/{project_id}/comments")
    async def rest_comments(request: Request, project_id: str):
        principal = require_principal(request)
        return await _execute_tool(project_id, principal, "texbang_list_comments", {})

    @router.post("/api/agent-api/v1/projects/{project_id}/comments/{thread_id}/reply")
    async def rest_reply_comment(
        request: Request,
        project_id: str,
        thread_id: str,
        body: str = Body(..., embed=True),
    ):
        principal = require_principal(request)
        try:
            return await _execute_tool(
                project_id, principal, "texbang_reply_comment", {"thread_id": thread_id, "body": body}
            )
        except AgentGatewayError as error:
            raise HTTPException(error.status, str(error)) from error

    @router.post("/api/agent-api/v1/projects/{project_id}/presence")
    async def rest_presence(
        request: Request,
        project_id: str,
        path: str = Body(""),
        line: int = Body(1),
        action: str = Body("working"),
    ):
        principal = require_principal(request)
        agents = await _broadcast_presence(project_id, principal, path=path, line=line, action=action)
        return {"ok": True, "agents": agents}

    @router.post("/api/agent-api/v1/projects/{project_id}/sync-notify")
    async def rest_sync_notify(request: Request, project_id: str):
        principal = require_principal(request)
        wake_ssh_sync(project_id)
        await _broadcast_presence(project_id, principal, action="syncing files")
        return {"ok": True}

    return router
