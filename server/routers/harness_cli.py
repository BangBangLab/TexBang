"""Routes for Coding Harness selection, per-user CLI login, PTY WebSockets, and Claude CLI auth."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Body, HTTPException, Request, WebSocket
from fastapi.responses import StreamingResponse

from nexttex import claude_auth
from server.harness_mcp import attach as attach_harness_mcp
from nexttex.harness import pty_auth
from nexttex.harness.registry import (
    CLI_HARNESSES,
    HARNESS_SPECS,
    probe_all_harnesses,
    probe_harness,
)
from nexttex.harness.terminal_pty import (
    DEFAULT_COLS,
    DEFAULT_ROWS,
    build_login_terminal_exec,
    build_project_cli_exec,
    serve_pty_websocket,
)
from server import runtime as rt
from server.acl import evaluate_access, match_ws_rule
from server.agent_helpers import (
    agent_provider_handler,
    agent_status_handler,
    http_error,
    instance_harness_summary,
    user_auth_scope,
)
from server.context import get_context
from server.deps import current_principal
from server.middleware import authorise_socket_principal
from server.revocation import register_handle
from texbang.web_agent_manager import WebAgentError


def build_harness_cli_router() -> APIRouter:
    router = APIRouter()

    @router.post("/api/agent/compact")
    async def agent_compact(percent: int = Body(..., embed=True)):
        if isinstance(percent, bool) or not 20 <= percent <= 95:
            raise HTTPException(400, "the point is a whole percentage from 20 to 95")
        rt.SETTINGS.compact_percent = int(percent)
        rt.SETTINGS.save()
        return {"compactPercent": rt.SETTINGS.compact_percent}

    @router.get("/api/agent/status")
    async def agent_status(request: Request = None):  # type: ignore[assignment]
        return await agent_status_handler(request)

    @router.get("/api/agent/harnesses")
    async def agent_harnesses(request: Request):
        principal = current_principal(request)
        _, auth_home = user_auth_scope(principal, create=False)
        is_multiuser = bool(principal is not None and principal.is_user)
        ctx = get_context()
        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
        user_cfgs = ctx.web_agent.user_harness_configs(principal)
        selected_personal = ctx.web_agent.user_selected_provider(principal)
        probed = await asyncio.to_thread(
            probe_all_harnesses, include_version=True, auth_home=auth_home
        )
        probed_by_id = {st.id: st for st in probed}

        items: list[dict] = []
        for hid in CLI_HARNESSES:
            st = probed_by_id[hid]
            u_cfg = user_cfgs.get(hid) or {}
            # In multi-user mode every user has strictly isolated credentials and billing;
            # never expose or inherit instance-level harness API keys.
            cfg = u_cfg if is_multiuser else (u_cfg if u_cfg else instance_harness_summary(hid))
            mode = cfg.get("authMode") or HARNESS_SPECS[hid].default_auth_mode()
            if not st.supports_account:
                mode = "api_key"
            elif not st.supports_api_key:
                mode = "account"
            has_key = bool(cfg.get("hasApiKey"))
            base_url = str(cfg.get("baseUrl") or "")
            ready = bool(
                st.installed
                and ((has_key or base_url) if mode == "api_key" else st.account_logged_in)
            )
            items.append({
                **st.to_public_dict(),
                "kind": "cli",
                "authMode": mode,
                "hasApiKey": has_key,
                "keyTail": str(cfg.get("keyTail") or ""),
                "baseUrl": base_url,
                "model": str(cfg.get("model") or ""),
                "defaultBaseUrl": HARNESS_SPECS[hid].default_base_url,
                "defaultModel": HARNESS_SPECS[hid].default_model,
                "ready": ready,
            })

        items.append({
            "id": "none",
            "name": "No agent",
            "kind": "none",
            "installed": True,
            "version": "",
            "supportsAccount": False,
            "supportsApiKey": False,
            "accountLoggedIn": False,
            "accountLabel": "",
            "reason": "",
            "authMode": "",
            "hasApiKey": False,
            "keyTail": "",
            "baseUrl": "",
            "model": "",
            "defaultBaseUrl": "",
            "defaultModel": "",
            "ready": True,
        })

        can_admin = bool(principal is None or principal.is_admin)
        return {
            "harnesses": items,
            "activeProvider": effective.provider,
            "activeAuthMode": effective.auth_mode,
            "activeSource": effective.source,
            "hasPersonalSelection": bool(selected_personal),
            # Every signed-in user owns and manages their own isolated accounts.
            "canManageAccounts": True,
            "canManageGlobal": can_admin and not is_multiuser,
            "status": await agent_status_handler(request),
        }

    @router.put("/api/agent/selection")
    async def agent_selection(
        request: Request,
        provider: str = Body(""),
        authMode: str | None = Body(None),
        apiKey: str | None = Body(None),
        baseUrl: str | None = Body(None),
        model: str | None = Body(None),
        clearApiKey: bool = Body(False),
        resetToDefault: bool = Body(False),
        applyGlobal: bool = Body(False),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        if applyGlobal:
            if not principal.is_admin:
                raise HTTPException(403, "Only administrators can change the server default.")
            await agent_provider_handler(
                provider=provider,
                key=apiKey or "",
                model=model or "",
                baseUrl=baseUrl,
                authMode=authMode,
                request=request,
            )
            if principal.is_user:
                try:
                    get_context().web_agent.update_user_harness_selection(
                        principal,
                        provider=provider,
                        reset_to_default=True,
                        instance_settings=rt.SETTINGS,
                    )
                except WebAgentError:
                    pass
                scope_key, _ = user_auth_scope(principal, create=False)
                await rt.DSH_WEB.stop_user(scope_key)
            return await agent_harnesses(request)

        if not principal.is_user:
            await agent_provider_handler(
                provider=provider,
                key=apiKey or "",
                model=model or "",
                baseUrl=baseUrl,
                authMode=authMode,
                request=request,
            )
            return await agent_harnesses(request)

        try:
            get_context().web_agent.update_user_harness_selection(
                principal,
                provider=provider,
                auth_mode=authMode,
                api_key=apiKey,
                base_url=baseUrl,
                model=model,
                clear_api_key=bool(clearApiKey),
                reset_to_default=bool(resetToDefault),
                instance_settings=rt.SETTINGS,
            )
        except WebAgentError as exc:
            raise http_error(exc)
        scope_key, _ = user_auth_scope(principal, create=False)
        if provider == "dsh" or clearApiKey or resetToDefault:
            await rt.DSH_WEB.stop_user(scope_key)
        return await agent_harnesses(request)

    @router.post("/api/agent/harnesses/{harness_id}/login/start")
    async def harness_login_start(
        harness_id: str,
        request: Request,
        console: bool = Body(False, embed=True),
        restart: bool = Body(False, embed=True),
    ):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=True)
        return await pty_auth.start_login(
            harness_id,
            console=console,
            restart=restart,
            scope_key=scope_key,
            auth_home=auth_home,
        )

    @router.post("/api/agent/harnesses/{harness_id}/login/input")
    async def harness_login_input(
        harness_id: str,
        request: Request,
        text: str = Body(..., embed=True),
    ):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)
        return await pty_auth.send_input(
            harness_id, text, scope_key=scope_key, auth_home=auth_home
        )

    @router.get("/api/agent/harnesses/{harness_id}/login/stream")
    async def harness_login_stream(harness_id: str, request: Request):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)

        async def events():
            async for chunk in pty_auth.stream(
                harness_id, scope_key=scope_key, auth_home=auth_home
            ):
                yield f"data: {chunk}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @router.post("/api/agent/harnesses/{harness_id}/login/cancel")
    async def harness_login_cancel(harness_id: str, request: Request):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)
        await pty_auth.cancel_login(harness_id, scope_key=scope_key, auth_home=auth_home)
        return {"ok": True}

    @router.post("/api/agent/harnesses/{harness_id}/logout")
    async def harness_logout(harness_id: str, request: Request):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)
        await pty_auth.cancel_login(harness_id, scope_key=scope_key, auth_home=auth_home)
        return await asyncio.to_thread(
            pty_auth.logout, harness_id, scope_key=scope_key, auth_home=auth_home
        )

    @router.websocket("/api/agent/harnesses/{harness_id}/login/ws")
    async def harness_login_ws(websocket: WebSocket, harness_id: str):
        principal = authorise_socket_principal(websocket)
        rule, _ = match_ws_rule(f"/api/agent/harnesses/{harness_id}/login/ws")
        allowed, _code, _msg = evaluate_access(principal, rule)
        if not allowed or harness_id not in CLI_HARNESSES:
            await websocket.close(code=1008)
            return

        _, auth_home = user_auth_scope(principal, create=True)
        console_flag = websocket.query_params.get("console", "").lower() in ("1", "true", "yes")
        try:
            cols = int(websocket.query_params.get("cols") or DEFAULT_COLS)
            rows = int(websocket.query_params.get("rows") or DEFAULT_ROWS)
        except ValueError:
            cols, rows = DEFAULT_COLS, DEFAULT_ROWS

        try:
            prepared, temp_dir, url_file = await asyncio.to_thread(
                build_login_terminal_exec,
                harness_id,
                auth_home=auth_home,
                console=console_flag,
            )
        except Exception as exc:
            await websocket.accept()
            await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
            await websocket.close(code=1011)
            return

        async def _on_login_exit(_exit_code: int | None) -> dict:
            st = await asyncio.to_thread(
                probe_harness, harness_id, include_version=False, auth_home=auth_home
            )
            return {
                "status": {
                    "installed": st.installed,
                    "loggedIn": st.account_logged_in,
                    "accountLabel": st.account_label,
                    "email": st.account_label,
                }
            }

        pty_task = asyncio.create_task(
            serve_pty_websocket(
                websocket,
                prepared,
                cols=cols,
                rows=rows,
                temp_dir=temp_dir,
                url_capture_file=url_file,
                on_exit=_on_login_exit,
            )
        )

        async def _revoke_login_ws() -> None:
            try:
                await websocket.close(code=1008)
            except Exception:
                pass
            if not pty_task.done():
                pty_task.cancel()

        unregister = (
            register_handle(
                principal.id,
                project_id=None,
                session_id=principal.session_id,
                write_only=True,
                close_cb=_revoke_login_ws,
            )
            if principal is not None
            else None
        )
        try:
            await pty_task
        except asyncio.CancelledError:
            pass
        finally:
            if unregister is not None:
                unregister()

    @router.websocket("/api/projects/{project_id}/agent/cli")
    async def project_agent_cli_ws(websocket: WebSocket, project_id: str):
        principal = authorise_socket_principal(websocket)
        rule, _ = match_ws_rule(f"/api/projects/{project_id}/agent/cli")
        ctx = get_context()
        role = (
            ctx.projects.role_for(project_id, principal.id)
            if principal is not None and principal.is_user
            else None
        )
        allowed, _code, _msg = evaluate_access(
            principal, rule, project_id=project_id, project_role=role
        )
        if not allowed:
            await websocket.close(code=1008)
            return

        await rt.wait_for_close(project_id)
        try:
            session = rt.session_for(project_id)
        except HTTPException:
            await websocket.close(code=1003)
            return

        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
        requested_provider = (websocket.query_params.get("provider") or "").strip()
        harness_id = requested_provider if requested_provider in CLI_HARNESSES else effective.provider
        if harness_id not in CLI_HARNESSES:
            await websocket.accept()
            await websocket.send_text(
                json.dumps({
                    "type": "error",
                    "message": "Select a CLI harness (CodeX, Agy, Claude Code, or DSH) to open CLI mode.",
                })
            )
            await websocket.close(code=1008)
            return

        # Resolve calling user's own credentials for `harness_id` (never another user's).
        if harness_id == effective.provider:
            auth_mode = effective.auth_mode
            api_key = effective.api_key
            base_url = effective.base_url
            model = effective.model
        else:
            raw_store = (
                ctx.auth.get_user_llm_config(principal.id)
                if principal is not None and principal.is_user
                else {}
            )
            p_map = (raw_store or {}).get("providers") if isinstance(raw_store, dict) else {}
            entry = (
                p_map.get(harness_id)
                if isinstance(p_map, dict) and isinstance(p_map.get(harness_id), dict)
                else {}
            )
            api_key = str(entry.get("apiKey") or "")
            base_url = str(entry.get("baseUrl") or "")
            model = str(entry.get("model") or "")
            auth_mode = str(entry.get("authMode") or "")

        _, auth_home = user_auth_scope(principal, create=True)
        try:
            cols = int(websocket.query_params.get("cols") or DEFAULT_COLS)
            rows = int(websocket.query_params.get("rows") or DEFAULT_ROWS)
        except ValueError:
            cols, rows = DEFAULT_COLS, DEFAULT_ROWS

        try:
            prepared = await asyncio.to_thread(
                build_project_cli_exec,
                harness_id,
                project_root=session.project.root,
                state_dir=session.project.state_dir,
                auth_mode=auth_mode,
                auth_home=auth_home,
                api_key=api_key,
                base_url=base_url,
                model=model,
            )
            await attach_harness_mcp(prepared, project_id, harness_id)
        except Exception as exc:
            await websocket.accept()
            await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
            await websocket.close(code=1011)
            return

        pty_task = asyncio.create_task(
            serve_pty_websocket(websocket, prepared, cols=cols, rows=rows)
        )

        async def _revoke_cli_ws() -> None:
            try:
                await websocket.close(code=1008)
            except Exception:
                pass
            if not pty_task.done():
                pty_task.cancel()

        unregister = (
            register_handle(
                principal.id,
                project_id=project_id,
                session_id=principal.session_id,
                write_only=True,
                close_cb=_revoke_cli_ws,
            )
            if principal is not None
            else None
        )
        try:
            await pty_task
        except asyncio.CancelledError:
            pass
        finally:
            if unregister is not None:
                unregister()

    @router.post("/api/agent/provider")
    async def agent_provider(
        provider: str = Body(...),
        key: str = Body(""),
        model: str = Body(""),
        baseUrl: str | None = Body(None),
        authMode: str | None = Body(None),
        request: Request = None,  # type: ignore[assignment]
    ):
        return await agent_provider_handler(provider, key, model, baseUrl, authMode, request)

    @router.get("/api/claude/status")
    async def claude_status():
        return await asyncio.to_thread(claude_auth.status)

    @router.post("/api/claude/login/start")
    async def claude_login_start(
        console: bool = Body(False, embed=True),
        restart: bool = Body(False, embed=True),
    ):
        return await claude_auth.start_login(console=console, restart=restart)

    @router.post("/api/claude/login/input")
    async def claude_login_input(text: str = Body(..., embed=True)):
        return await claude_auth.send_input(text)

    @router.get("/api/claude/login/stream")
    async def claude_login_stream():
        async def events():
            async for chunk in claude_auth.stream():
                yield f"data: {chunk}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @router.post("/api/claude/login/cancel")
    async def claude_login_cancel():
        await claude_auth.cancel_login()
        return {"ok": True}

    @router.post("/api/claude/install")
    async def claude_install():
        return await claude_auth.start_install()

    @router.get("/api/claude/install/stream")
    async def claude_install_stream():
        async def events():
            async for chunk in claude_auth.install_stream():
                yield f"data: {chunk}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @router.post("/api/claude/logout")
    async def claude_logout():
        return claude_auth.logout()

    return router
