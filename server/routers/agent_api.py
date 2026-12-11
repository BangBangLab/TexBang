"""Routes for external SSH/Coding Agent tokens, Streamable HTTP MCP, REST Agent API and Presence."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response

from nexttex.atomic import read_text
from nexttex.project import CONTROL_DIRS, PathRefused, is_control_path
from server import runtime as rt
from server.collab.comments import CommentError
from server.context import get_context
from server.deps import client_ip, require_principal, require_user, trusted_base_url
from server.revocation import revoke_principal
from texbang.agent_gateway import AgentGatewayError, compute_patched_text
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

    async def _broadcast_presence(
        project_id: str,
        principal: Principal,
        *,
        path: str = "",
        line: int = 1,
        action: str = "working",
    ) -> list[dict]:
        ctx = get_context()
        agents = ctx.agent_gw.presence.touch(
            project_id,
            principal.id,
            principal.display_name,
            path=path,
            line=line,
            action=action,
        )
        session = session_for(project_id)
        await session.events.publish({"type": "agent_presence", "agents": agents})
        return agents

    async def _live_text(session: Any, relative: str, target: Path) -> str:
        live = session.collab.open_texts().get(relative)
        if live is not None:
            return live
        if not target.is_file():
            raise AgentGatewayError(f"File not found: {relative}", status=404)
        text = await asyncio.to_thread(read_text, target)
        if text is None:
            raise AgentGatewayError(f"File is binary or unreadable: {relative}", status=400)
        return text

    async def _execute_tool(
        project_id: str,
        principal: Principal,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        session = session_for(project_id)

        if tool_name == "texbang_list_files":
            await _broadcast_presence(project_id, principal, action="browsing files")
            tree = await asyncio.to_thread(session.project.tree)
            return {"projectId": project_id, "tree": tree}

        def _resolve_agent_file(rel: str, *, for_write: bool) -> tuple[Path, str]:
            if for_write:
                try:
                    target = session.project.resolve_for_write(rel)
                except PathRefused as exc:
                    raise AgentGatewayError(str(exc), status=403) from exc
                except PermissionError as exc:
                    raise AgentGatewayError("path is outside the project", status=403) from exc
                except (OSError, ValueError) as exc:
                    raise AgentGatewayError("bad path", status=400) from exc
            else:
                target = safe_resolve(session, rel)
            try:
                relative = session.project.relative(target)
            except (OSError, ValueError) as exc:
                raise AgentGatewayError("bad path", status=400) from exc
            parts = [p for p in relative.replace("\\", "/").split("/") if p]
            if not for_write and parts and parts[0].lower() in CONTROL_DIRS:
                raise AgentGatewayError(f"access to control directory '{parts[0]}' is not allowed", status=403)
            if for_write and is_control_path(relative):
                raise AgentGatewayError(f"writing control path '{relative}' is not allowed", status=403)
            return target, relative

        if tool_name == "texbang_read_file":
            rel = str(args.get("path") or "").strip()
            if not rel:
                raise AgentGatewayError("path is required.", status=400)
            target, relative = _resolve_agent_file(rel, for_write=False)
            content = await _live_text(session, relative, target)
            start_line = args.get("start_line")
            end_line = args.get("end_line")
            try:
                lo_raw = int(start_line) if start_line is not None else None
                hi_raw = int(end_line) if end_line is not None else None
            except (TypeError, ValueError) as exc:
                raise AgentGatewayError("start_line and end_line must be integers.", status=400) from exc
            await _broadcast_presence(
                project_id, principal, path=relative, line=max(1, lo_raw or 1), action="reading"
            )
            lines = content.splitlines()
            if lo_raw is not None or hi_raw is not None:
                lo = max(1, lo_raw or 1)
                hi = min(len(lines), hi_raw if hi_raw is not None else len(lines))
                sliced = "\n".join(lines[lo - 1 : hi])
                return {"path": relative, "startLine": lo, "endLine": hi, "totalLines": len(lines), "text": sliced}
            return {"path": relative, "totalLines": len(lines), "text": content}

        if tool_name == "texbang_edit_file":
            rel = str(args.get("path") or "").strip()
            if not rel:
                raise AgentGatewayError("path is required.", status=400)
            target, relative = _resolve_agent_file(rel, for_write=True)
            current = await _live_text(session, relative, target)
            updated, landing_line = compute_patched_text(
                current,
                old_text=args.get("old_text"),
                new_text=str(args.get("new_text") or ""),
                replace_all=bool(args.get("replace_all", False)),
                start_line=args.get("start_line"),
                end_line=args.get("end_line"),
            )
            encoded_len = len(updated.encode("utf-8"))
            if encoded_len > rt.MAX_TEXT_BYTES:
                raise AgentGatewayError("File exceeds maximum allowed text size.", status=413)
            why = str(args.get("why") or f"Edited by {principal.display_name}")
            await save_text(session, target, updated, why=why, principal=principal)
            if args.get("compile", True):
                session.schedule_compile()
            wake_ssh_sync(project_id)
            await session.events.publish({
                "type": "files_changed", "paths": [relative], "origin": principal.id, "structural": False,
            })
            await _broadcast_presence(project_id, principal, path=relative, line=landing_line, action="editing")
            return {"ok": True, "path": relative, "line": landing_line, "bytes": encoded_len}

        if tool_name == "texbang_write_file":
            rel = str(args.get("path") or "").strip()
            if not rel:
                raise AgentGatewayError("path is required.", status=400)
            target, relative = _resolve_agent_file(rel, for_write=True)
            existed = target.exists()
            text = str(args.get("text") or "")
            encoded_len = len(text.encode("utf-8"))
            if encoded_len > rt.MAX_TEXT_BYTES:
                raise AgentGatewayError("File exceeds maximum allowed text size.", status=413)
            why = str(args.get("why") or f"Written by {principal.display_name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            await save_text(session, target, text, why=why, principal=principal)
            if args.get("compile", True):
                session.schedule_compile()
            wake_ssh_sync(project_id)
            await session.events.publish({
                "type": "files_changed", "paths": [relative], "origin": principal.id, "structural": not existed,
            })
            await _broadcast_presence(project_id, principal, path=relative, line=1, action="writing")
            return {"ok": True, "path": relative, "created": not existed, "bytes": encoded_len}

        if tool_name == "texbang_compile":
            doc = str(args.get("document") or "").strip() or None
            full = bool(args.get("full", False))
            await _broadcast_presence(project_id, principal, path=doc or "", action="compiling")
            try:
                result = await session.compile(document=doc, force_full=full, cause="agent")
            except LookupError as exc:
                raise AgentGatewayError(str(exc), status=404) from exc
            duration_s = (
                result.duration
                if hasattr(result, "duration")
                else getattr(result, "duration_s", 0.0)
            )
            raw_diags = (
                result.log.diagnostics
                if getattr(result, "log", None) is not None
                else getattr(result, "diagnostics", None) or []
            )

            def _diag_rel(raw_file: Any) -> str | None:
                if not raw_file:
                    return None
                try:
                    return session.project.relative(Path(raw_file))
                except (OSError, ValueError):
                    return str(raw_file)

            return {
                "outcome": result.outcome.value if hasattr(result.outcome, "value") else str(result.outcome),
                "durationMs": round(float(duration_s or 0.0) * 1000),
                "diagnostics": [
                    {
                        "severity": d.severity,
                        "message": d.message,
                        "file": _diag_rel(d.file),
                        "line": d.line,
                    }
                    for d in raw_diags[:100]
                ],
            }

        if tool_name == "texbang_get_diagnostics":
            doc = str(args.get("document") or "").strip()
            state = session.documents.get(doc) if doc else next(iter(session.documents.values()), None)
            if state is None:
                return {"document": "", "diagnostics": []}
            return {"document": state.path, "diagnostics": state.diagnostics[:100]}

        if tool_name == "texbang_list_comments":
            await _broadcast_presence(project_id, principal, action="reading comments")
            threads = comments_for(session, principal).listing()
            return {"threads": threads}

        if tool_name == "texbang_reply_comment":
            thread_id = str(args.get("thread_id") or "").strip()
            body = str(args.get("body") or "").strip()
            if not thread_id or not body:
                raise AgentGatewayError("thread_id and body are required.", status=400)
            try:
                comments_for(session, principal).reply(thread_id, body, agent=True)
            except CommentError as exc:
                raise AgentGatewayError(str(exc), status=400) from exc
            except LookupError as exc:
                raise AgentGatewayError(str(exc), status=404) from exc
            await _broadcast_presence(project_id, principal, action="replying to comment")
            return {"ok": True, "threadId": thread_id}

        if tool_name == "texbang_report_presence":
            rel = str(args.get("path") or "").strip()
            try:
                line = max(1, int(args.get("line") or 1))
            except (TypeError, ValueError):
                line = 1
            action = str(args.get("action") or "working").strip()[:80] or "working"
            agents = await _broadcast_presence(
                project_id, principal, path=rel, line=line, action=action
            )
            return {"ok": True, "agents": agents}

        raise AgentGatewayError(f"Unsupported tool: {tool_name}", status=400)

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
