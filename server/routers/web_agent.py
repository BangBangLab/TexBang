"""Unified Web Agent router: LLM settings, conversations, turns, pages, provider, and Claude CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Body, File, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse

from nexttex import attachments, auth, claude_auth, prompts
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
from nexttex.atomic import NotAFile, write_atomically
from nexttex.pages import (
    MAX_STATE_BYTES,
    Pages,
    policy as page_policy,
    stored as page_stored,
    themed,
)
from nexttex.project import is_control_path
from nexttex.providers import OPENAI_DEFAULT_MODEL, PROVIDERS
from server import runtime as rt
from server.acl import AccessLevel, evaluate_access, match_ws_rule
from server.context import get_context
from server.deps import current_principal
from server.middleware import authorise_socket_principal
from server.session import spawn
from server.transcript import TranscriptError
from texbang.web_agent_manager import WebAgentError

SELECTION_LINES = 200
SELECTION_CHARS = 24_000

CLAUDE_MODELS = [
    {"id": "", "name": "Default", "note": "Whatever your Claude plan gives"},
    {"id": "claude-opus-5-5", "name": "Opus 5.5", "note": "The most careful"},
    {"id": "claude-sonnet-5", "name": "Sonnet 5", "note": "Quick, and good at prose"},
    {"id": "claude-haiku-4-5", "name": "Haiku 4.5", "note": "Fastest, for small edits"},
]

OPENAI_MODELS = [
    {"id": "", "name": "Default", "note": f"{OPENAI_DEFAULT_MODEL}"},
    {"id": "gpt-4o", "name": "GPT-4o", "note": "The general one"},
    {"id": "gpt-4o-mini", "name": "GPT-4o mini", "note": "Cheaper, for small edits"},
]

CODEX_MODELS = [
    {"id": "", "name": "Default", "note": "CodeX default"},
]

AGY_MODELS = [
    {"id": "", "name": "Default", "note": "Agy account default"},
]

DSH_MODELS = [
    {"id": "", "name": "Default", "note": "deepseek-v4-flash"},
    {"id": "deepseek-v4-flash", "name": "DeepSeek V4 Flash", "note": "Fast default"},
    {"id": "deepseek-v4-pro", "name": "DeepSeek V4 Pro", "note": "Deep reasoning"},
    {"id": "deepseek-chat", "name": "DeepSeek Chat", "note": "General chat"},
    {"id": "deepseek-reasoner", "name": "DeepSeek Reasoner", "note": "Reasoning"},
]


def _http_error(exc: WebAgentError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def _user_auth_scope(principal: object, *, create: bool = False) -> tuple[str, Path | None]:
    """Return `(scope_key, isolated_auth_home)` for the authenticated principal.

    In multi-user mode (`principal.is_user`), every user gets their own private
    `<state_dir>/harness-auth/<user_id>` directory and isolated PTY scope so
    accounts, logins, and billing never leak across users or touch host `/root`.
    In single-user standalone mode (`principal is None` or legacy token), returns
    `("host", None)`.
    """
    if principal is not None and getattr(principal, "is_user", False):
        auth_home = get_context().web_agent.user_auth_home(principal, create=create)  # type: ignore[arg-type]
        return str(getattr(principal, "id", "host")), auth_home
    return "host", None


def _models_for(provider: str, agent: object = None) -> list[dict]:
    if agent is not None:
        getter = getattr(agent, "available_models", None)
        if callable(getter):
            live = getter()
            if live:
                return list(live)
    if provider == "openai":
        return OPENAI_MODELS
    if provider == "codex":
        return CODEX_MODELS
    if provider == "agy":
        return AGY_MODELS
    if provider == "dsh":
        return DSH_MODELS
    return CLAUDE_MODELS


def _model_is_wrong_provider(provider: str, model: str, *, auth_mode: str = "") -> bool:
    if not model:
        return False
    if provider == "openai":
        return model.startswith("claude-")
    if provider in ("codex", "agy", "dsh"):
        return False
    if provider == "claude" and auth_mode == "api_key":
        return False
    return not model.startswith("claude-")


def selected_context(selection: dict | None) -> str:
    """Format the highlighted editor passage as a preamble for the model."""
    if not selection:
        return ""
    text = str(selection.get("text") or "")
    if not text.strip():
        return ""
    name = str(selection.get("file") or "the open file")
    first = selection.get("fromLine")
    last = selection.get("toLine")

    lines = text.split("\n")
    dropped = 0
    if len(lines) > SELECTION_LINES:
        dropped = len(lines) - SELECTION_LINES
        lines = lines[:SELECTION_LINES]
        text = "\n".join(lines)
    if len(text) > SELECTION_CHARS:
        text = text[:SELECTION_CHARS]
        dropped = max(dropped, 1)

    where = (
        f"{name}, lines {first}\u2013{last}"
        if isinstance(first, int) and isinstance(last, int) and last != first
        else f"{name}, line {first}" if isinstance(first, int) else name
    )
    tail = f"\n[\u2026and {dropped} more lines, not shown]" if dropped else ""
    return (
        "The writer has this passage selected in the editor "
        f"({where}). Their question is most likely about it.\n"
        f"<selection>\n{text}{tail}\n</selection>"
    )


async def agent_status_handler(request: Request | None = None):
    principal = current_principal(request) if request is not None else None
    _, auth_home = _user_auth_scope(principal, create=False)
    effective = get_context().web_agent.resolve_llm_config(principal, rt.SETTINGS)
    provider = effective.provider if effective.provider in PROVIDERS else "claude"
    source_extra = {"source": effective.source} if effective.source != "instance" else {}
    if provider == "none":
        return {"provider": "none", "ready": True, **source_extra}
    if provider == "openai":
        return {
            "provider": "openai",
            "authMode": "api_key",
            "ready": bool(effective.api_key or effective.base_url),
            "model": effective.model or OPENAI_DEFAULT_MODEL,
            "keyTail": effective.api_key[-4:] if effective.api_key else "",
            "baseUrl": effective.base_url,
            **source_extra,
        }
    if provider == "claude":
        if effective.auth_mode == "api_key":
            probe = await asyncio.to_thread(
                probe_harness, "claude", include_version=False, auth_home=auth_home
            )
            ready = bool(probe.installed and (effective.api_key or effective.base_url))
            return {
                "provider": "claude",
                "authMode": "api_key",
                "installed": probe.installed,
                "ready": ready,
                "model": effective.model,
                "baseUrl": effective.base_url,
                "keyTail": effective.api_key[-4:] if effective.api_key else "",
                "compactPercent": rt.SETTINGS.compact_percent,
                **source_extra,
            }
        def _claude_status_for(home: Path | None) -> dict:
            try:
                return claude_auth.status(auth_home=home)
            except TypeError:
                return claude_auth.status()

        status = await asyncio.to_thread(_claude_status_for, auth_home)
        return {
            "provider": "claude",
            "authMode": "account",
            "ready": bool(status.get("loggedIn")),
            **status,
            "compactPercent": rt.SETTINGS.compact_percent,
            **source_extra,
        }

    # External CLI harnesses: `codex`, `agy`, `dsh`.
    probe = await asyncio.to_thread(
        probe_harness, provider, include_version=False, auth_home=auth_home
    )
    auth_mode = effective.auth_mode or HARNESS_SPECS[provider].default_auth_mode()
    if auth_mode == "api_key":
        ready = bool(probe.installed and (effective.api_key or effective.base_url))
    else:
        ready = bool(probe.installed and probe.account_logged_in)
    return {
        "provider": provider,
        "authMode": auth_mode,
        "installed": probe.installed,
        "loggedIn": probe.account_logged_in,
        "accountLabel": probe.account_label,
        "email": probe.account_label,
        "ready": ready,
        "model": effective.model,
        "baseUrl": effective.base_url if auth_mode == "api_key" else "",
        "keyTail": effective.api_key[-4:] if (auth_mode == "api_key" and effective.api_key) else "",
        "reason": probe.reason,
        **source_extra,
    }


def _instance_harness_summary(provider: str) -> dict:
    if provider == "openai":
        key = str(rt.SETTINGS.openai_key or "").strip()
        return {
            "authMode": "api_key",
            "hasApiKey": bool(key),
            "keyTail": key[-4:] if len(key) >= 4 else "",
            "baseUrl": str(rt.SETTINGS.openai_base_url or "").strip(),
            "model": str(rt.SETTINGS.model or "").strip(),
        }
    configs = rt.SETTINGS.harness_configs if isinstance(rt.SETTINGS.harness_configs, dict) else {}
    entry = configs.get(provider) if isinstance(configs.get(provider), dict) else {}
    key = str(entry.get("apiKey") or "").strip()
    base = str(entry.get("baseUrl") or "").strip()
    model = str(entry.get("model") or "").strip()
    mode = str(entry.get("authMode") or "").strip()
    if not mode and provider in HARNESS_SPECS:
        mode = "api_key" if (key or base or not HARNESS_SPECS[provider].supports_account) else "account"
    return {
        "authMode": mode,
        "hasApiKey": bool(key),
        "keyTail": key[-4:] if len(key) >= 4 else "",
        "baseUrl": base,
        "model": model,
    }


async def agent_provider_handler(
    provider: str = Body(...),
    key: str = Body(""),
    model: str = Body(""),
    baseUrl: str | None = Body(None),
    authMode: str | None = Body(None),
    request: Request = None,  # type: ignore[assignment]
):
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {', '.join(PROVIDERS)}")
    clean_base = (baseUrl or "").strip() if baseUrl is not None else None
    if clean_base is not None:
        if clean_base and not clean_base.lower().startswith(("http://", "https://")):
            raise HTTPException(400, "the base URL must start with http:// or https://")
        if provider == "openai" and clean_base and not (model.strip() or rt.SETTINGS.model):
            raise HTTPException(400, "a local server needs the model named")
    if provider == "agy" and (key.strip() or clean_base):
        raise HTTPException(400, "Agy uses account sign-in only.")

    changed = rt.SETTINGS.provider != provider
    rt.SETTINGS.provider = provider
    if changed and not model.strip():
        rt.SETTINGS.model = ""
    if not isinstance(rt.SETTINGS.harness_configs, dict):
        rt.SETTINGS.harness_configs = {}

    if provider == "openai":
        if key.strip():
            rt.SETTINGS.openai_key = key.strip()
        if clean_base is not None:
            rt.SETTINGS.openai_base_url = clean_base
        rt.SETTINGS.model = model.strip() or rt.SETTINGS.model or OPENAI_DEFAULT_MODEL
    elif provider in CLI_HARNESSES:
        prev = dict(rt.SETTINGS.harness_configs.get(provider) or {})
        next_key = key.strip() if key.strip() else str(prev.get("apiKey") or "")
        next_base = clean_base if clean_base is not None else str(prev.get("baseUrl") or "")
        next_model = model.strip() if model.strip() else str(prev.get("model") or "")
        if provider == "dsh":
            next_mode = "api_key"
        elif provider == "agy":
            next_mode = "account"
            next_key = ""
            next_base = ""
        elif authMode in ("account", "api_key"):
            next_mode = authMode
        elif key.strip() or clean_base:
            next_mode = "api_key"
        else:
            next_mode = str(prev.get("authMode") or ("api_key" if (next_key or next_base) else "account"))
        rt.SETTINGS.harness_configs[provider] = {
            "authMode": next_mode,
            "apiKey": next_key,
            "baseUrl": next_base,
            "model": next_model,
        }
        if next_model:
            rt.SETTINGS.model = next_model
    elif provider == "none":
        rt.SETTINGS.openai_key = ""
        rt.SETTINGS.openai_base_url = ""

    try:
        rt.SETTINGS.save()
    except OSError as error:
        raise HTTPException(500, f"could not save settings: {error}")

    open_sessions = list(rt.SESSIONS.values())
    for session in open_sessions:
        if session.any_agent_busy():
            await session.agent_runtimes.interrupt_all()
    await asyncio.sleep(0)
    for project_id, session in [(i, s) for i, s in rt.SESSIONS.items() if s in open_sessions]:
        await rt.close_session(project_id, session)
    rt.SESSIONS.clear()
    return await agent_status_handler(request)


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
        baseUrl: str | None = Body(None),
        model: str | None = Body(None),
        apiKey: str | None = Body(None),
        clearApiKey: bool = Body(False),
    ):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        try:
            return get_context().web_agent.update_user_llm_config(
                principal,
                base_url=baseUrl,
                model=model,
                api_key=apiKey,
                clear_api_key=bool(clearApiKey),
                instance_settings=rt.SETTINGS,
            )
        except WebAgentError as exc:
            raise _http_error(exc)

    @router.delete("/api/auth/llm")
    async def delete_user_llm(request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        try:
            return get_context().web_agent.clear_user_llm_config(principal, rt.SETTINGS)
        except WebAgentError as exc:
            raise _http_error(exc)

    # --- Multi-conversation threads (shared & private) --------------------

    @router.get("/api/projects/{project_id}/agent/conversations")
    async def list_conversations(project_id: str, request: Request):
        principal = current_principal(request)
        if principal is None:
            raise HTTPException(401, "Authentication required.")
        session = rt.session_for(project_id)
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
            raise _http_error(exc)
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
            raise _http_error(exc)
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
            raise _http_error(exc)
        transcript = session.transcript_for(conv.id, tpath)
        items = await asyncio.to_thread(transcript.items)
        busy = session.is_conversation_busy(conv.id, is_default=conv.is_default)
        return {
            "conversation": conv.to_dict(principal),
            "items": items,
            "busy": busy,
        }

    # --- Per-project Web Agent execution, archives, permissions, pages ----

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
        return {"path": path, "name": name, "bytes": len(data)}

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
                raise _http_error(exc)
            active_conv_id = conv.id

            def _save_curr(meta: dict) -> None:
                ctx.web_agent.save_conversation_meta(
                    project_id, conv.id, session.project.state_dir, meta
                )
                ctx.web_agent.touch_conversation(conv.id)

            _, auth_home = _user_auth_scope(principal, create=True)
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
                raise _http_error(exc)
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
        if principal is not None and principal.is_user:
            visible_ids = {c.id for c in ctx.web_agent.list_conversations(project_id, principal)}
        target_agent = session.agent
        if effective.provider != session.provider:
            for runtime in session.agent_runtimes._runtimes.values():
                if runtime.provider == effective.provider:
                    target_agent = runtime.agent
                    break
        return {
            "usage": target_agent.usage,
            "model": effective.model or target_agent.model or "",
            "models": _models_for(effective.provider, target_agent),
            "busy": session.any_agent_busy(),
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
        if _model_is_wrong_provider(active_provider, model, auth_mode=effective.auth_mode):
            raise HTTPException(400, "that model belongs to a different provider")
        if (
            model
            and active_provider in ("claude", "none")
            and effective.auth_mode != "api_key"
            and not any(entry["id"] == model for entry in CLAUDE_MODELS)
        ):
            raise HTTPException(400, "unknown model")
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
                    raise _http_error(exc)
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
        target = rt.safe_resolve(session, path)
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

    # --- Agent-published sandboxed HTML pages -----------------------------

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
        state_url = f"{str(request.base_url).rstrip('/')}/api/projects/{project_id}/pages/{name}/state"
        body = page_stored(themed(body, theme), pages.state(name), f"{state_url}?key={pages.key(name)}")
        return Response(
            content=body,
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Security-Policy": page_policy(str(request.base_url), state_url),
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

    # --- Global agent provider, compaction, and Claude CLI auth -----------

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
        _, auth_home = _user_auth_scope(principal, create=False)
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
            cfg = u_cfg if is_multiuser else (u_cfg if u_cfg else _instance_harness_summary(hid))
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

        # Bang Harness (built-in OpenAI-compatible direct harness).
        u_openai = user_cfgs.get("openai") or {}
        inst_openai = {} if is_multiuser else _instance_harness_summary("openai")
        lab_gw = ctx.auth.get_lab_setting("llm_gateway") or {}
        lab_openai_ready = bool(
            (str(lab_gw.get("provider") or "openai") == "openai")
            and (lab_gw.get("apiKey") or lab_gw.get("baseUrl"))
        )
        o_cfg = u_openai if (u_openai.get("hasApiKey") or u_openai.get("baseUrl")) else inst_openai
        items.append({
            "id": "openai",
            "name": "Bang Harness",
            "kind": "builtin",
            "installed": True,
            "version": "",
            "supportsAccount": False,
            "supportsApiKey": True,
            "accountLoggedIn": False,
            "accountLabel": "",
            "reason": "",
            "authMode": "api_key",
            "hasApiKey": bool(o_cfg.get("hasApiKey")) or lab_openai_ready,
            "keyTail": str(o_cfg.get("keyTail") or ""),
            "baseUrl": str(o_cfg.get("baseUrl") or ""),
            "model": str(o_cfg.get("model") or ""),
            "defaultBaseUrl": "",
            "defaultModel": OPENAI_DEFAULT_MODEL,
            "ready": bool(o_cfg.get("hasApiKey") or o_cfg.get("baseUrl") or lab_openai_ready),
        })

        # No agent option at the end.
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
            return await agent_harnesses(request)

        if not principal.is_user:
            # Legacy single-user token mode updates instance settings directly.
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
            raise _http_error(exc)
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
        scope_key, auth_home = _user_auth_scope(current_principal(request), create=True)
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
        scope_key, auth_home = _user_auth_scope(current_principal(request), create=False)
        return await pty_auth.send_input(
            harness_id, text, scope_key=scope_key, auth_home=auth_home
        )

    @router.get("/api/agent/harnesses/{harness_id}/login/stream")
    async def harness_login_stream(harness_id: str, request: Request):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = _user_auth_scope(current_principal(request), create=False)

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
        scope_key, auth_home = _user_auth_scope(current_principal(request), create=False)
        await pty_auth.cancel_login(harness_id, scope_key=scope_key, auth_home=auth_home)
        return {"ok": True}

    @router.post("/api/agent/harnesses/{harness_id}/logout")
    async def harness_logout(harness_id: str, request: Request):
        if harness_id not in CLI_HARNESSES:
            raise HTTPException(404, f"Unknown harness: {harness_id}")
        scope_key, auth_home = _user_auth_scope(current_principal(request), create=False)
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

        _, auth_home = _user_auth_scope(principal, create=True)
        console_flag = websocket.query_params.get("console", "").lower() in ("1", "true", "yes")
        try:
            cols = int(websocket.query_params.get("cols") or DEFAULT_COLS)
            rows = int(websocket.query_params.get("rows") or DEFAULT_ROWS)
        except ValueError:
            cols, rows = DEFAULT_COLS, DEFAULT_ROWS

        try:
            prepared, temp_dir, url_file = build_login_terminal_exec(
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

        await serve_pty_websocket(
            websocket,
            prepared,
            cols=cols,
            rows=rows,
            temp_dir=temp_dir,
            url_capture_file=url_file,
            on_exit=_on_login_exit,
        )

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
            # Look up the caller's own saved config for `harness_id`.
            raw_store = (
                ctx.auth.get_user_llm_config(principal.id)
                if principal is not None and principal.is_user
                else {}
            )
            p_map = (raw_store or {}).get("providers") if isinstance(raw_store, dict) else {}
            entry = p_map.get(harness_id) if isinstance(p_map, dict) and isinstance(p_map.get(harness_id), dict) else {}
            api_key = str(entry.get("apiKey") or "")
            base_url = str(entry.get("baseUrl") or "")
            model = str(entry.get("model") or "")
            auth_mode = str(entry.get("authMode") or "")

        _, auth_home = _user_auth_scope(principal, create=True)
        try:
            cols = int(websocket.query_params.get("cols") or DEFAULT_COLS)
            rows = int(websocket.query_params.get("rows") or DEFAULT_ROWS)
        except ValueError:
            cols, rows = DEFAULT_COLS, DEFAULT_ROWS

        try:
            prepared = build_project_cli_exec(
                harness_id,
                project_root=session.project.root,
                state_dir=session.project.state_dir,
                auth_mode=auth_mode,
                auth_home=auth_home,
                api_key=api_key,
                base_url=base_url,
                model=model,
            )
        except Exception as exc:
            await websocket.accept()
            await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
            await websocket.close(code=1011)
            return

        await serve_pty_websocket(websocket, prepared, cols=cols, rows=rows)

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
