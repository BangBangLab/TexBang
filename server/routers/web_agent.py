"""Web Agent router: per-user LLM settings, project conversations, turns, usage, and undo.

Harness selection/CLI PTY routes live in `server/routers/harness_cli.py`,
published HTML pages live in `server/routers/agent_pages.py`, and shared
stateless helpers live in `server/agent_helpers.py`.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Body, File, HTTPException, Request, UploadFile

from nexttex import attachments, prompts
from nexttex.atomic import NotAFile, write_atomically
from nexttex.project import is_control_path
from server import runtime as rt
from server.agent_helpers import (
    AGY_MODELS,
    CLAUDE_MODELS,
    CODEX_MODELS,
    DSH_MODELS,
    SELECTION_CHARS,
    SELECTION_LINES,
    agent_provider_handler,
    agent_status_handler,
    http_error,
    model_is_wrong_provider,
    models_for,
    selected_context,
    user_auth_scope,
)
from server.context import get_context
from server.deps import current_principal
from server.session import spawn
from server.transcript import TranscriptError
from texbang.web_agent_manager import WebAgentError

__all__ = [
    "AGY_MODELS",
    "CLAUDE_MODELS",
    "CODEX_MODELS",
    "DSH_MODELS",
    "SELECTION_CHARS",
    "SELECTION_LINES",
    "agent_provider_handler",
    "agent_status_handler",
    "build_web_agent_router",
    "selected_context",
]


def build_web_agent_router() -> APIRouter:
    router = APIRouter()

    # --- Per-user LLM API key / gateway override --------------------------

    @router.get("/api/auth/llm")
    async def get_user_llm(request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        return get_context().web_agent.user_llm_summary(principal, rt.SETTINGS)

    @router.put("/api/auth/llm")
    async def put_user_llm(
        request: Request,
        provider: str = Body("codex"),
        authMode: str | None = Body(None),
        baseUrl: str | None = Body(None),
        model: str | None = Body(None),
        apiKey: str | None = Body(None),
        clearApiKey: bool = Body(False),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        try:
            get_context().web_agent.update_user_harness_selection(
                principal,
                provider=provider,
                auth_mode=authMode,
                base_url=baseUrl,
                model=model,
                api_key=apiKey,
                clear_api_key=bool(clearApiKey),
                instance_settings=rt.SETTINGS,
            )
            if provider == "dsh" or clearApiKey:
                scope, _ = user_auth_scope(principal, create=False)
                await rt.DSH_WEB.stop_user(scope)
            return get_context().web_agent.user_llm_summary(principal, rt.SETTINGS)
        except WebAgentError as exc:
            raise http_error(exc)

    @router.delete("/api/auth/llm")
    async def delete_user_llm(request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        try:
            summary = get_context().web_agent.clear_user_llm_config(principal, rt.SETTINGS)
            scope, _ = user_auth_scope(principal, create=False)
            await rt.DSH_WEB.stop_user(scope)
            return summary
        except WebAgentError as exc:
            raise http_error(exc)

    # --- Multi-conversation threads (shared & private) --------------------

    @router.get("/api/projects/{project_id}/agent/conversations")
    async def list_conversations(project_id: str, request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = rt.session_for(project_id)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        convs = ctx.web_agent.list_conversations(project_id, principal)
        active = ctx.web_agent.get_active_conversation(project_id, principal)
        remote = ctx.web_agent.remote_exec_status(project_id)
        return {
            "conversations": [c.to_dict(principal) for c in convs],
            "activeConversationId": active.id,
            "busy": session.is_conversation_busy(active.id, is_default=active.is_default),
            "busyIds": [
                c.id for c in convs if session.is_conversation_busy(c.id, is_default=c.is_default)
            ],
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
        session = rt.session_for(project_id)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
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
            raise http_error(exc)
        if conv.visibility == "shared":
            await session.events.publish({
                "type": "agent_conversations_changed",
                "projectId": project_id,
            })
        return {
            "conversation": conv.to_dict(principal),
            "activeConversationId": (
                conv.id if activate else ctx.web_agent.get_active_conversation(project_id, principal).id
            ),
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
        session = rt.session_for(project_id)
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
            raise http_error(exc)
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
        session = rt.session_for(project_id)
        if session.is_conversation_busy(conv_id):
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
            raise http_error(exc)
        await session.drop_conversation_runtime(conv_id)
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
        session = rt.session_for(project_id)
        ctx = get_context()
        try:
            conv = ctx.web_agent.set_active_conversation(project_id, conv_id, principal)
            tpath = ctx.web_agent.transcript_path(session.project.state_dir, conv)
        except WebAgentError as exc:
            raise http_error(exc)
        transcript = session.transcript_for(conv.id, tpath)
        items = await asyncio.to_thread(transcript.items)
        busy = session.is_conversation_busy(conv.id, is_default=conv.is_default)
        return {
            "conversation": conv.to_dict(principal),
            "items": items,
            "busy": busy,
        }

    # --- Per-project Web Agent execution, archives, permissions, usage ----

    @router.post("/api/projects/{project_id}/agent/attachment")
    async def agent_attachment(project_id: str, file: UploadFile = File(...)):
        session = rt.session_for(project_id)
        suffix = attachments.suffix_for(file.filename or "", file.content_type or "")
        if suffix is None:
            raise HTTPException(
                400,
                f"{Path(file.filename or 'That file').name} cannot go with a question. "
                "The agent takes documents (PDF, Word, Excel, PowerPoint), "
                "pictures and text files such as Markdown and Python.",
            )
        kind = attachments.SUFFIXES[suffix]
        limit = attachments.LIMITS[kind]
        noun = {"picture": "That picture", "document": "That document"}.get(kind, "That file")
        declared = getattr(file, "size", None)
        if declared is not None and declared > limit:
            raise HTTPException(
                413,
                f"{noun} is {declared // (1024 * 1024)} MB, and the agent "
                f"takes up to {limit // (1024 * 1024)}.",
            )
        data = await file.read()
        if not data:
            raise HTTPException(400, "That file is empty.")
        if len(data) > limit:
            raise HTTPException(
                413,
                f"{noun} is {len(data) // (1024 * 1024)} MB, and the agent "
                f"takes up to {limit // (1024 * 1024)}.",
            )
        path, name = await asyncio.to_thread(
            attachments.keep, session.project.state_dir, data, suffix, file.filename or ""
        )
        effective_rel = path
        png_companion = session.project.state_dir / "attachments" / f"{name}.png"
        if png_companion.is_file():
            effective_rel = f".nexttex/attachments/{name}.png"
        abs_path = str(session.project.root.resolve() / effective_rel)
        return {"path": path, "absPath": abs_path, "name": name, "bytes": len(data)}

    @router.post("/api/projects/{project_id}/agent/ask")
    async def agent_ask(
        project_id: str,
        request: Request,
        prompt: str = Body(..., embed=True),
        selection: dict | None = Body(None, embed=True),
        attached: list[str] | None = Body(None, embed=True),
        files: list[str] | None = Body(None, embed=True),
        conversationId: str | None = Body(None, embed=True),
    ):
        session = rt.session_for(project_id)
        principal = current_principal(request)
        ctx = get_context()
        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)

        active_conv_id = ""
        target_agent = session.agent
        if principal is not None and (principal.is_user or conversationId):
            rt.ensure_project_in_db(project_id)
            try:
                if conversationId:
                    conv = ctx.web_agent.get_conversation(project_id, conversationId, principal)
                    ctx.web_agent.set_active_conversation(project_id, conv.id, principal)
                else:
                    conv = ctx.web_agent.get_active_conversation(project_id, principal)
                tpath = ctx.web_agent.transcript_path(session.project.state_dir, conv)
            except WebAgentError as exc:
                raise http_error(exc)
            active_conv_id = conv.id

            def _save_curr(meta: dict) -> None:
                ctx.web_agent.save_conversation_meta(
                    project_id, conv.id, session.project.state_dir, meta
                )
                ctx.web_agent.touch_conversation(conv.id)

            _, auth_home = user_auth_scope(principal, create=True)
            try:
                runtime = await session.agent_runtimes.acquire_for_turn(
                    conv_id=conv.id,
                    is_default=conv.is_default,
                    transcript_path=tpath,
                    provider=effective.provider,
                    model=effective.model,
                    api_key=effective.api_key,
                    base_url=effective.base_url,
                    auth_mode=effective.auth_mode,
                    auth_home=auth_home,
                    source=effective.source,
                    load_meta=lambda: ctx.web_agent.load_meta(session.project.state_dir, conv),
                    save_meta=_save_curr,
                    turn_meta={
                        "userId": principal.id,
                        "userName": principal.display_name,
                        "conversationId": conv.id,
                        "visibility": conv.visibility,
                        "privateFor": (
                            principal.id if conv.visibility == "private" and principal.is_user else ""
                        ),
                    },
                )
                target_agent = runtime.agent
            except RuntimeError as exc:
                raise HTTPException(409, str(exc))
        else:
            session.start_agent_pump()

        if selection and str(selection.get("text") or "").strip():
            session.note_selection(selection)

        state_dir = session.project.state_dir
        given = await asyncio.to_thread(attachments.attached, state_dir, list(attached or []))
        resolved: list[tuple[Path, str]] = []
        for name in files or []:
            if not isinstance(name, str) or not name.strip():
                continue
            try:
                target = session.project.resolve(name)
                relative = session.project.relative(target)
            except (PermissionError, OSError, ValueError):
                continue
            if is_control_path(Path(relative)) or not target.exists():
                continue
            resolved.append((target, relative))
        pointed = await asyncio.to_thread(
            attachments.pointed, state_dir, session.project.root, resolved[: attachments.MOST]
        )
        paths = [item.path for item in given]
        preamble = selected_context(selection)
        note = attachments.sentence(given, pointed)
        if note:
            preamble = f"{note}\n\n{preamble}" if preamble else note
        named, remainder = prompts.expand(
            prompt, await asyncio.to_thread(prompts.available, session.project.root)
        )
        if named is not None:
            instruction = prompts.instruction(named, remainder)
            preamble = f"{instruction}\n\n{preamble}" if preamble else instruction
        try:
            await target_agent.ask(prompt, context=preamble)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        out = {"ok": True, "attached": paths, "files": [item.path for item in pointed]}
        if active_conv_id:
            out["conversationId"] = active_conv_id
        return out

    @router.get("/api/projects/{project_id}/agent/transcript")
    async def agent_transcript(project_id: str, request: Request, convId: str | None = None):
        session = rt.session_for(project_id)
        principal = current_principal(request)
        if principal is not None and (principal.is_user or convId):
            ctx = get_context()
            rt.ensure_project_in_db(project_id)
            try:
                conv = (
                    ctx.web_agent.get_conversation(project_id, convId, principal)
                    if convId
                    else ctx.web_agent.get_active_conversation(project_id, principal)
                )
                tpath = ctx.web_agent.transcript_path(session.project.state_dir, conv)
            except WebAgentError as exc:
                raise http_error(exc)
            tr = session.transcript_for(conv.id, tpath)
            items = await asyncio.to_thread(tr.items)
            busy = session.is_conversation_busy(conv.id, is_default=conv.is_default)
            return {"items": items, "busy": busy, "conversationId": conv.id}
        items = await asyncio.to_thread(session.transcript.items)
        return {"items": items, "busy": bool(session.agent.busy)}

    @router.get("/api/projects/{project_id}/agent/archives")
    async def agent_archives(project_id: str):
        session = rt.session_for(project_id)
        return {"archives": await asyncio.to_thread(session.transcript.archives)}

    @router.get("/api/projects/{project_id}/agent/archives/{name}")
    async def agent_archive(project_id: str, name: str):
        session = rt.session_for(project_id)
        items = await asyncio.to_thread(session.transcript.archived, name)
        if items is None:
            raise HTTPException(404, "no such conversation")
        return {"name": name, "items": items}

    @router.post("/api/projects/{project_id}/agent/archives/{name}/rename")
    async def agent_archive_rename(project_id: str, name: str, title: str = Body(..., embed=True)):
        session = rt.session_for(project_id)
        if len(title) > 200:
            raise HTTPException(400, "a conversation's name is at most 80 characters")
        named = await asyncio.to_thread(session.transcript.rename_archive, name, title)
        if named is None:
            raise HTTPException(404, "no such conversation")
        return {"name": name, "conversation": named}

    @router.delete("/api/projects/{project_id}/agent/archives/{name}")
    async def agent_archive_delete(project_id: str, name: str):
        session = rt.session_for(project_id)
        try:
            deleted = await asyncio.to_thread(session.transcript.delete_archive, name)
        except TranscriptError as failure:
            raise HTTPException(409, f"The conversation could not be deleted: {failure}")
        if not deleted:
            raise HTTPException(404, "no such conversation")
        return {"ok": True}

    @router.post("/api/projects/{project_id}/agent/archives/{name}/continue")
    async def agent_archive_continue(project_id: str, name: str):
        session = rt.session_for(project_id)
        try:
            answer = await session.continue_conversation(name)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        except TranscriptError as failure:
            raise HTTPException(409, f"The conversation could not be continued: {failure}")
        if answer is None:
            raise HTTPException(404, "no such conversation")
        return {"ok": True, **answer}

    @router.post("/api/projects/{project_id}/agent/reset")
    async def agent_reset(project_id: str):
        session = rt.session_for(project_id)
        try:
            archived = await session.file_conversation()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        except TranscriptError as failure:
            raise HTTPException(409, f"The conversation could not be filed away: {failure}")
        await session.events.publish({"type": "conversation_reset"})
        return {"ok": True, "archived": archived}

    @router.post("/api/projects/{project_id}/agent/mode")
    async def agent_mode(project_id: str, mode: str = Body(..., embed=True)):
        session = rt.session_for(project_id)
        setter = getattr(session.agent, "set_mode", None)
        if not callable(setter):
            raise HTTPException(400, "this agent does not ask permission")
        try:
            setter(mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        await session.events.publish({
            "type": "agent_settings",
            "mode": mode,
            "auto": mode != "ask",
        })
        return {"mode": mode, "auto": mode != "ask"}

    @router.post("/api/projects/{project_id}/agent/permission")
    async def agent_permission(
        project_id: str,
        request: Request,
        id: str = Body(...),
        decision: str = Body(...),
        conversationId: str | None = Body(None),
    ):
        if decision not in {"allow", "always", "conversation", "deny"}:
            raise HTTPException(
                400, "decision must be allow, always, conversation or deny"
            )
        session = rt.session_for(project_id)
        principal = current_principal(request)
        runtime = session.agent_runtimes.find_permission_runtime(id, conv_id=conversationId)
        turn_meta = runtime.turn_meta if runtime is not None else None
        if turn_meta and principal is not None and principal.is_user:
            initiator_id = str(turn_meta.get("userId") or "")
            visibility = str(turn_meta.get("visibility") or "shared")
            if visibility == "private" and initiator_id and principal.id != initiator_id:
                raise HTTPException(
                    403,
                    "Only the owner of this private conversation can answer its permission cards.",
                )
            if initiator_id and principal.id != initiator_id and not principal.is_admin:
                role = get_context().projects.role_for(project_id, principal.id)
                if role != "owner":
                    raise HTTPException(
                        403,
                        "Only the turn initiator or a project owner can answer this permission card.",
                    )
        target_agent = runtime.agent if runtime is not None else session.agent
        target_transcript = runtime.transcript if runtime is not None else session.transcript
        resolved = target_agent.resolve_permission(id, decision)
        if resolved:
            decided_by = principal.display_name if principal is not None and principal.is_user else ""
            target_transcript.note_decision(id, decision, decided_by=decided_by)
        return {"resolved": resolved}

    @router.get("/api/projects/{project_id}/agent/usage")
    async def agent_usage(project_id: str, request: Request):
        session = rt.session_for(project_id)
        principal = current_principal(request)
        ctx = get_context()
        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
        visible_ids: set[str] | None = None
        visible_convs = None
        if principal is not None and principal.is_user:
            visible_convs = ctx.web_agent.list_conversations(project_id, principal)
            visible_ids = {c.id for c in visible_convs}
        target_agent = session.agent
        if effective.provider != session.provider:
            for conv_id, runtime in session.agent_runtimes._runtimes.items():
                if visible_ids is not None and conv_id not in visible_ids:
                    continue
                private_for = str((runtime.turn_meta or {}).get("privateFor") or "")
                if private_for and (
                    principal is None or not principal.is_user or principal.id != private_for
                ):
                    continue
                if runtime.provider == effective.provider:
                    target_agent = runtime.agent
                    break
        if visible_convs is not None:
            busy = any(
                session.is_conversation_busy(c.id, is_default=c.is_default)
                for c in visible_convs
            )
        else:
            busy = session.any_agent_busy()
        return {
            "usage": target_agent.usage,
            "model": effective.model or target_agent.model or "",
            "models": models_for(effective.provider, target_agent),
            "busy": busy,
            "mode": str(getattr(target_agent, "mode", "ask")),
            "auto": bool(getattr(target_agent, "auto", False)),
            "asks": callable(getattr(target_agent, "set_mode", None)),
            "pending": session.agent_runtimes.pending_cards_for(visible_ids),
        }

    @router.get("/api/projects/{project_id}/agent/session")
    async def agent_session(project_id: str):
        session = rt.session_for(project_id)
        view = getattr(session.agent, "session_view", None)
        if view is None:
            return {"available": False}
        settings = getattr(session.agent, "session_settings", {}) or {}
        if settings.get("remote") and not session.agent.busy:
            spawn(session.agent.connect_now(), "starting a session open to remote control")
        return {"available": True, **view()}

    @router.post("/api/projects/{project_id}/agent/session")
    async def agent_session_set(
        project_id: str,
        name: str | None = Body(None),
        remote: bool | None = Body(None),
    ):
        session = rt.session_for(project_id)
        setter = getattr(session.agent, "set_session", None)
        if setter is None:
            raise HTTPException(400, "this agent has no session to change")
        if name is not None and len(name) > 200:
            raise HTTPException(400, "a session's name is at most 80 characters")
        await setter(name=name, remote=remote)
        return {"available": True, **session.agent.session_view()}

    @router.post("/api/projects/{project_id}/agent/model")
    async def agent_model(project_id: str, request: Request, model: str = Body("", embed=True)):
        session = rt.session_for(project_id)
        principal = current_principal(request)
        ctx = get_context()
        effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
        active_provider = effective.provider
        if model_is_wrong_provider(active_provider, model, auth_mode=effective.auth_mode):
            raise HTTPException(400, "that model belongs to a different provider")
        if (
            model
            and active_provider in ("claude", "none")
            and effective.auth_mode != "api_key"
            and not any(entry["id"] == model for entry in CLAUDE_MODELS)
        ):
            raise HTTPException(400, "unknown model")

        is_non_admin_user = bool(principal is not None and principal.is_user and not principal.is_admin)
        if is_non_admin_user:
            # Non-admin members only mutate their own personal config and runtimes,
            # never global `rt.SETTINGS` or another member's active runtime.
            assert principal is not None
            deferred = False
            for runtime in session.agent_runtimes._runtimes.values():
                owner_id = str((runtime.turn_meta or {}).get("userId") or "")
                if owner_id == principal.id and runtime.provider == active_provider:
                    await runtime.agent.set_model(model)
                    if runtime.agent.model != (model or None):
                        deferred = True
            ctx.web_agent.update_user_harness_selection(
                principal,
                provider=active_provider,
                model=model,
                instance_settings=rt.SETTINGS,
            )
            return {"ok": True, "model": model, "deferred": deferred}

        if active_provider == session.provider:
            await session.agent.set_model(model)
        for runtime in session.agent_runtimes._runtimes.values():
            if runtime.provider == active_provider:
                await runtime.agent.set_model(model)
        if principal is not None and principal.is_user and effective.source == "personal":
            ctx.web_agent.update_user_harness_selection(
                principal,
                provider=active_provider,
                model=model,
                instance_settings=rt.SETTINGS,
            )
        else:
            rt.SETTINGS.model = model
            rt.SETTINGS.save()
        deferred = active_provider == session.provider and session.agent.model != (model or None)
        return {"ok": True, "model": model, "deferred": deferred}

    @router.post("/api/projects/{project_id}/agent/interrupt")
    async def agent_interrupt(project_id: str, request: Request):
        session = rt.session_for(project_id)
        conv_id: str | None = None
        try:
            raw = await request.body()
            if raw:
                payload = json.loads(raw)
                if isinstance(payload, dict) and payload.get("conversationId"):
                    conv_id = str(payload["conversationId"])
        except Exception:
            conv_id = None
        if conv_id:
            principal = current_principal(request)
            if principal is not None and principal.is_user:
                try:
                    get_context().web_agent.get_conversation(project_id, conv_id, principal)
                except WebAgentError as exc:
                    raise http_error(exc)
        await session.agent_runtimes.interrupt(conv_id)
        return {"ok": True}

    @router.post("/api/projects/{project_id}/agent/undo")
    async def agent_undo(
        project_id: str,
        path: str = Body(...),
        before: str = Body(...),
        after: str = Body(...),
        edit_id: str = Body(""),
        state: str = Body("reverted"),
    ):
        session = rt.session_for(project_id)
        target = rt.safe_resolve_user_path(session, path, for_write=True)
        try:
            current = target.read_text(encoding="utf-8")
        except OSError:
            raise HTTPException(404, "no such file")
        if current != after:
            return {"ok": False, "reason": "changed since"}
        try:
            write_atomically(target, before)
        except (NotAFile, OSError) as error:
            raise HTTPException(400, str(error))
        session.mark_written(target)
        session.collab.ingest(session.project.relative(target), before)
        undoing = state != "live"
        session.record_version(
            target,
            before,
            by="you",
            why="undid one of Claude's edits" if undoing else "put Claude's edit back",
            op="undo" if undoing else "redo",
        )
        if edit_id:
            session.transcript.note_revert(edit_id, state)
        session.note_edit(target, before, current)
        session.schedule_compile()
        return {"ok": True}

    return router
