"""Routes for Coding Harness selection, per-user CLI login, PTY WebSockets, and Claude CLI auth."""

from __future__ import annotations

import asyncio
import json
import shutil

from fastapi import APIRouter, Body, HTTPException, Query, Request, WebSocket
from fastapi.responses import StreamingResponse

from nexttex import claude_auth
from server.harness_mcp import attach as attach_harness_mcp
from nexttex.harness import pty_auth
from nexttex.harness.gui_exec import supports_gui
from nexttex.harness.gui_session import ManagedGuiSession
from nexttex.harness.history import ConversationSlot
from nexttex.harness.pty_manager import PtySessionError, validate_window_id
from nexttex.harness.registry import (
    CLI_HARNESSES,
    HARNESS_SPECS,
    is_harness_ready,
    probe_all_harnesses,
    probe_harness,
    resolve_auth_mode,
)
from nexttex.harness.terminal_pty import (
    DEFAULT_COLS,
    DEFAULT_ROWS,
    build_login_terminal_exec,
    build_project_cli_exec,
    serve_pty_websocket,
)
from server import runtime as rt
from server.agent_helpers import (
    agent_provider_handler,
    agent_status_handler,
    instance_harness_summary,
    save_instance_harness_config,
    user_auth_scope,
)
from server.context import get_context
from server.deps import current_principal
from server.middleware import authorise_websocket, open_ws_session
from server.revocation import close_ws_on_revoke, registered_revocation
from texbang.models import Principal
from texbang.web_agent_manager import WebAgentError


def _gui_for(principal: Principal | None, provider: str) -> bool:
    cfg = get_context().web_agent.resolve_harness_config(principal, provider, rt.SETTINGS)
    return supports_gui(provider, cfg.auth_mode, hosted=bool(principal and principal.is_user))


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
            has_key = bool(cfg.get("hasApiKey"))
            base_url = str(cfg.get("baseUrl") or "")
            mode = resolve_auth_mode(
                hid,
                str(cfg.get("authMode") or ""),
                api_key="x" if has_key else "",
                base_url=base_url,
            )
            ready = is_harness_ready(
                st, auth_mode=mode, has_api_key=has_key, base_url=base_url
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
            "status": await agent_status_handler(request, preprobed=probed_by_id),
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
        credentialsOnly: bool = Body(False),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        manager = get_context().web_agent
        before = manager.resolve_harness_config(principal, provider, rt.SETTINGS)

        async def retire_changed_credentials() -> None:
            after = manager.resolve_harness_config(principal, provider, rt.SETTINGS)
            if before != after and provider in CLI_HARNESSES:
                scope, _ = user_auth_scope(principal, create=False)
                available = supports_gui(provider, after.auth_mode, hosted=principal.is_user)
                async with rt.AGENT_WINDOWS.retire_provider(scope, provider, gui_available=available):
                    pass

        if credentialsOnly:
            if provider not in CLI_HARNESSES:
                raise HTTPException(400, f"Unsupported coding agent: {provider or 'none'}")
            if principal.is_user:
                get_context().web_agent.update_user_harness_selection(
                    principal,
                    provider=provider,
                    auth_mode=authMode,
                    api_key=apiKey,
                    base_url=baseUrl,
                    model=model,
                    clear_api_key=bool(clearApiKey),
                    reset_to_default=False,
                    keep_selected_provider=True,
                    instance_settings=rt.SETTINGS,
                )
            else:
                save_instance_harness_config(
                    provider=provider,
                    key=apiKey or "",
                    model=model or "",
                    baseUrl=baseUrl,
                    authMode=authMode,
                    request=request,
                    clearApiKey=clearApiKey,
                    keep_selected_provider=True,
                )
            await retire_changed_credentials()
            return await agent_harnesses(request)

        if applyGlobal:
            if not principal.is_admin:
                raise HTTPException(403, "Only administrators can change the server default.")
            await agent_provider_handler(
                provider=provider,
                key=apiKey or "",
                model=model or "",
                baseUrl=baseUrl,
                authMode=authMode,
                clearApiKey=clearApiKey,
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
                await rt.AGENT_WINDOWS.stop_user(scope_key)
            return await agent_harnesses(request)

        if not principal.is_user:
            await agent_provider_handler(
                provider=provider,
                key=apiKey or "",
                model=model or "",
                baseUrl=baseUrl,
                authMode=authMode,
                clearApiKey=clearApiKey,
                request=request,
            )
            await retire_changed_credentials()
            return await agent_harnesses(request)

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
        scope_key, _ = user_auth_scope(principal, create=False)
        if provider == "none":
            await rt.AGENT_WINDOWS.stop_user(scope_key)
        else:
            await retire_changed_credentials()
        return await agent_harnesses(request)

    @router.get("/api/projects/{project_id}/agent/windows")
    async def list_project_agent_windows(
        project_id: str,
        request: Request,
        ensure: bool = False,
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        effective = get_context().web_agent.resolve_llm_config(principal, rt.SETTINGS)
        windows = await rt.AGENT_WINDOWS.list_windows(
            user_scope,
            project_id,
            default_provider=effective.provider,
            ensure=bool(ensure),
            history=get_context().web_agent.harness_history(user_scope, project_id),
            supports_gui=lambda provider: _gui_for(principal, provider),
        )
        return {
            "windows": windows,
            "maxWindows": rt.AGENT_WINDOWS.max_windows_per_project,
        }

    @router.get("/api/projects/{project_id}/agent/history")
    async def project_agent_history(
        project_id: str, request: Request, offset: int = Query(0, ge=0, le=2**31),
        search: str = Query("", max_length=120),
    ):
        rt.session_for(project_id)
        scope, _ = user_auth_scope(current_principal(request), create=False)
        history = get_context().web_agent.harness_history(scope, project_id)
        return await rt.AGENT_WINDOWS.history_page(
            scope, project_id, history, offset=offset, search=search.strip(),
        )

    @router.get("/api/projects/{project_id}/agent/history/{conversation_id}")
    async def project_agent_transcript(
        project_id: str, conversation_id: str, request: Request,
        before: int = Query(0, ge=0, le=2**63 - 1),
    ):
        rt.session_for(project_id)
        scope, _ = user_auth_scope(current_principal(request), create=False)
        history = get_context().web_agent.harness_history(scope, project_id)
        chat = await asyncio.to_thread(history.load, conversation_id)
        if not chat or not chat.title:
            raise HTTPException(404, "Conversation not found.")
        events, cursor = await asyncio.to_thread(history.page, chat.id, before=before)
        return {"events": events, "before": cursor}

    @router.post("/api/projects/{project_id}/agent/windows")
    async def create_project_agent_window(
        project_id: str,
        request: Request,
        provider: str = Body(..., embed=True),
        conversationId: str = Body("", max_length=64),
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        created, windows = await rt.AGENT_WINDOWS.create_window(
            user_scope,
            project_id,
            provider=provider,
            history=get_context().web_agent.harness_history(user_scope, project_id),
            conversation_id=conversationId,
            gui_available=_gui_for(principal, provider),
        )
        return {
            "window": created,
            "windows": windows,
            "maxWindows": rt.AGENT_WINDOWS.max_windows_per_project,
        }

    @router.put("/api/projects/{project_id}/agent/windows/order")
    async def reorder_project_agent_windows(
        project_id: str,
        request: Request,
        order: list[str] = Body(..., embed=True),
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        windows = await rt.AGENT_WINDOWS.reorder_windows(user_scope, project_id, order)
        return {
            "windows": windows,
            "maxWindows": rt.AGENT_WINDOWS.max_windows_per_project,
        }

    @router.patch("/api/projects/{project_id}/agent/windows/{window_id}")
    async def replace_project_agent_window(
        project_id: str,
        window_id: str,
        request: Request,
        provider: str = Body(..., embed=True),
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        updated, windows = await rt.AGENT_WINDOWS.replace_window(
            user_scope,
            project_id,
            window_id,
            provider=provider,
            gui_available=_gui_for(principal, provider),
        )
        return {
            "window": updated,
            "windows": windows,
            "maxWindows": rt.AGENT_WINDOWS.max_windows_per_project,
        }

    @router.put("/api/projects/{project_id}/agent/windows/{window_id}/surface")
    async def set_project_agent_surface(
        project_id: str, window_id: str, request: Request,
        surface: str = Body(..., embed=True),
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        return await rt.AGENT_WINDOWS.set_surface(
            user_scope, project_id, window_id, surface,
            supports_gui=lambda provider: _gui_for(principal, provider),
        )

    @router.post("/api/projects/{project_id}/agent/windows/{window_id}/restart")
    async def restart_project_agent_window(
        project_id: str,
        window_id: str,
        request: Request,
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        window = await rt.AGENT_WINDOWS.restart_window(user_scope, project_id, window_id)
        return {"ok": True, "window": window}

    @router.delete("/api/projects/{project_id}/agent/windows/{window_id}")
    async def close_project_agent_window(
        project_id: str,
        window_id: str,
        request: Request,
    ):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        windows = await rt.AGENT_WINDOWS.close_window(user_scope, project_id, window_id)
        return {
            "ok": True,
            "windows": windows,
            "maxWindows": rt.AGENT_WINDOWS.max_windows_per_project,
        }

    @router.post("/api/agent/harnesses/{harness_id}/login/start")
    async def harness_login_start(
        harness_id: str,
        request: Request,
        console: bool = Body(False, embed=True),
        restart: bool = Body(False, embed=True),
        guided: bool = Body(False, embed=True),
    ):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=True)
        return await pty_auth.start_login(
            harness_id,
            console=console,
            restart=restart,
            guided=guided,
            scope_key=scope_key,
            auth_home=auth_home,
        )

    @router.post("/api/agent/harnesses/{harness_id}/login/input")
    async def harness_login_input(
        harness_id: str,
        request: Request,
        text: str = Body(..., embed=True),
        attempt: str | None = Body(None, embed=True),
    ):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)
        return await pty_auth.send_input(
            harness_id, text, scope_key=scope_key, auth_home=auth_home, attempt=attempt
        )

    @router.get("/api/agent/harnesses/{harness_id}/login/stream")
    async def harness_login_stream(harness_id: str, request: Request, attempt: str | None = None):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)

        async def events():
            async for chunk in pty_auth.stream(
                harness_id, scope_key=scope_key, auth_home=auth_home, attempt=attempt
            ):
                yield f"data: {chunk}\n\n"

        return StreamingResponse(
            events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.post("/api/agent/harnesses/{harness_id}/login/cancel")
    async def harness_login_cancel(
        harness_id: str, request: Request, attempt: str | None = Body(None, embed=True)
    ):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)
        await pty_auth.cancel_login(
            harness_id, scope_key=scope_key, auth_home=auth_home, attempt=attempt
        )
        return {"ok": True}

    @router.post("/api/agent/harnesses/{harness_id}/logout")
    async def harness_logout(harness_id: str, request: Request):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = user_auth_scope(current_principal(request), create=False)
        await pty_auth.cancel_login(
            harness_id, scope_key=scope_key, auth_home=auth_home, force=True
        )
        async with rt.AGENT_WINDOWS.retire_provider(scope_key, harness_id):
            return await asyncio.to_thread(
                pty_auth.logout, harness_id, scope_key=scope_key, auth_home=auth_home
            )

    @router.websocket("/api/agent/harnesses/{harness_id}/login/ws")
    async def harness_login_ws(websocket: WebSocket, harness_id: str):
        principal, _ = await authorise_websocket(
            websocket, f"/api/agent/harnesses/{harness_id}/login/ws"
        )
        if principal is None:
            return
        if harness_id not in CLI_HARNESSES:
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

        attach_tasks: list[asyncio.Task] = []
        revoked = asyncio.Event()

        def _on_login_revoke() -> None:
            revoked.set()
            close_ws_on_revoke(websocket, *attach_tasks)()

        with registered_revocation(
            principal,
            project_id=None,
            write_only=True,
            close_cb=_on_login_revoke,
        ):
            recheck, _ = await authorise_websocket(
                websocket, f"/api/agent/harnesses/{harness_id}/login/ws"
            )
            if recheck is None or revoked.is_set():
                prepared.cleanup()
                shutil.rmtree(temp_dir, ignore_errors=True)
                return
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
            attach_tasks.append(pty_task)
            if revoked.is_set():
                pty_task.cancel()
            try:
                await pty_task
            except asyncio.CancelledError:
                pass

    @router.websocket("/api/projects/{project_id}/agent/cli")
    async def project_agent_cli_ws(websocket: WebSocket, project_id: str):
        await _serve_project_agent(websocket, project_id, gui=False)

    @router.websocket("/api/projects/{project_id}/agent/gui")
    async def project_agent_gui_ws(websocket: WebSocket, project_id: str):
        await _serve_project_agent(websocket, project_id, gui=True)

    async def _serve_project_agent(websocket: WebSocket, project_id: str, *, gui: bool):
        path = f"/api/projects/{project_id}/agent/" + ("gui" if gui else "cli")
        principal, _ = await authorise_websocket(
            websocket,
            path,
            project_id=project_id,
        )
        if principal is None:
            return

        session = await open_ws_session(websocket, project_id)
        if session is None:
            return

        ctx = get_context()

        user_scope, auth_home = user_auth_scope(principal, create=True)
        raw_window_id = (websocket.query_params.get("windowId") or "").strip()
        clean_window_id = ""
        registered_window = None
        if gui and not raw_window_id:
            await websocket.close(code=1008)
            return
        if raw_window_id:
            try:
                clean_window_id = validate_window_id(raw_window_id)
            except ValueError:
                await websocket.close(code=1008)
                return
            registered_window = rt.AGENT_WINDOWS.get_window(user_scope, project_id, clean_window_id)
            if registered_window is None:
                await websocket.accept()
                await websocket.send_text(
                    json.dumps({"type": "error", "message": "Agent window not found."})
                )
                await websocket.close(code=1008)
                return

        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
        requested_provider = (websocket.query_params.get("provider") or "").strip()
        if registered_window is not None:
            harness_id = registered_window.provider
        else:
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
        harness_cfg = (
            effective
            if harness_id == effective.provider
            else ctx.web_agent.resolve_harness_config(principal, harness_id, rt.SETTINGS)
        )
        auth_mode = harness_cfg.auth_mode
        api_key = harness_cfg.api_key
        base_url = harness_cfg.base_url
        model = harness_cfg.model

        try:
            cols = int(websocket.query_params.get("cols") or DEFAULT_COLS)
            rows = int(websocket.query_params.get("rows") or DEFAULT_ROWS)
        except ValueError:
            cols, rows = DEFAULT_COLS, DEFAULT_ROWS

        if clean_window_id:
            assert registered_window is not None
            wanted = "gui" if gui else "terminal"
            if registered_window.surface != wanted or (
                gui and not supports_gui(harness_id, auth_mode, hosted=principal.is_user)
            ):
                await websocket.close(code=1008)
                return
            # Persistent multi-window path: process lives in `rt.PTY_SESSIONS` for up to 24h idle
            # across tab switches, reloads, and disconnects until explicitly closed or reaped.
            attach_tasks: list[asyncio.Task] = []
            revoked = asyncio.Event()

            async def _on_managed_revoke() -> None:
                revoked.set()
                await close_ws_on_revoke(websocket, *attach_tasks)()

            with registered_revocation(
                principal,
                project_id=project_id,
                write_only=True,
                close_cb=_on_managed_revoke,
            ):
                recheck, _ = await authorise_websocket(
                    websocket,
                    path,
                    project_id=project_id,
                )
                if recheck is None or revoked.is_set():
                    return
                try:
                    async with rt.AGENT_WINDOWS.process_slot(
                        user_scope,
                        incoming_project_id=project_id,
                        incoming_window_id=clean_window_id,
                    ):
                        current = rt.AGENT_WINDOWS.get_window(user_scope, project_id, clean_window_id)
                        if (revoked.is_set() or current is not registered_window
                                or current.surface != wanted or current.provider != harness_id):
                            if not revoked.is_set():
                                await websocket.close(code=1008)
                            return
                        # A credential change can finish while this connection
                        # is waiting for the user's process slot.
                        fresh = ctx.web_agent.resolve_harness_config(principal, harness_id, rt.SETTINGS)
                        if gui and not supports_gui(harness_id, fresh.auth_mode, hosted=principal.is_user):
                            await websocket.close(code=1008)
                            return
                        if not current.slot and harness_id != "dsh":
                            history = ctx.web_agent.harness_history(user_scope, project_id)
                            current.slot = ConversationSlot(history.new(harness_id))
                        agent = await rt.PTY_SESSIONS.ensure_running(
                            user_scope,
                            project_id,
                            clean_window_id,
                            harness_id=harness_id,
                            project_root=session.project.root,
                            state_dir=session.project.state_dir,
                            auth_mode=fresh.auth_mode,
                            auth_home=auth_home,
                            api_key=fresh.api_key,
                            base_url=fresh.base_url,
                            model=fresh.model,
                            cols=cols,
                            rows=rows,
                            gui=gui, slot=current.slot,
                        )
                except PtySessionError as exc:
                    if revoked.is_set():
                        return
                    await websocket.accept()
                    await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
                    await websocket.close(code=1011)
                    return

                if revoked.is_set():
                    return
                recheck_after, _ = await authorise_websocket(
                    websocket,
                    path,
                    project_id=project_id,
                )
                if recheck_after is None or revoked.is_set():
                    return

                attach_task = asyncio.create_task(
                    agent.attach_websocket(websocket) if isinstance(agent, ManagedGuiSession)
                    else agent.attach_websocket(websocket, cols=cols, rows=rows)
                )
                attach_tasks.append(attach_task)
                if revoked.is_set():
                    attach_task.cancel()
                try:
                    await attach_task
                except asyncio.CancelledError:
                    pass
            return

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

        attach_tasks_legacy: list[asyncio.Task] = []
        revoked_legacy = asyncio.Event()

        def _on_cli_revoke() -> None:
            revoked_legacy.set()
            close_ws_on_revoke(websocket, *attach_tasks_legacy)()

        with registered_revocation(
            principal,
            project_id=project_id,
            write_only=True,
            close_cb=_on_cli_revoke,
        ):
            recheck, _ = await authorise_websocket(
                websocket,
                path,
                project_id=project_id,
            )
            if recheck is None or revoked_legacy.is_set():
                prepared.cleanup()
                return
            pty_task = asyncio.create_task(
                serve_pty_websocket(websocket, prepared, cols=cols, rows=rows)
            )
            attach_tasks_legacy.append(pty_task)
            if revoked_legacy.is_set():
                pty_task.cancel()
            try:
                await pty_task
            except asyncio.CancelledError:
                pass

    @router.post("/api/agent/provider")
    async def agent_provider(
        provider: str = Body(...),
        key: str = Body(""),
        model: str = Body(""),
        baseUrl: str | None = Body(None),
        authMode: str | None = Body(None),
        clearApiKey: bool = Body(False),
        request: Request = None,  # type: ignore[assignment]
    ):
        return await agent_provider_handler(
            provider=provider,
            key=key,
            model=model,
            baseUrl=baseUrl,
            authMode=authMode,
            request=request,
            clearApiKey=clearApiKey,
        )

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
