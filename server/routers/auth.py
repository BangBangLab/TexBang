"""Authentication, email-invite registration, self-service profile, and lab directory routes."""

from __future__ import annotations

import asyncio
from typing import Callable

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from nexttex import auth as crypto_auth
from server.auth_pages import register_page
from server.context import get_context
from server.deps import client_ip, current_principal, require_user
from texbang.auth_service import AuthError


def build_auth_router(
    *,
    cookie_name: str,
    get_settings: Callable,
    save_settings: Callable[[], None],
    supplied_token: Callable[[Request], str],
    issue_legacy_session: Callable,
) -> APIRouter:
    router = APIRouter()

    def _set_session_cookie(response: JSONResponse, request: Request, raw_token: str) -> None:
        response.set_cookie(
            cookie_name,
            raw_token,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            max_age=crypto_auth.SESSION_TTL_SECONDS,
        )

    def _client_ip(request: Request) -> str:
        return client_ip(request)

    # --- Standalone registration page & bootstrap -------------------------

    @router.get("/register", include_in_schema=False)
    async def register_html():
        return HTMLResponse(register_page())

    @router.get("/api/bootstrap/status")
    async def bootstrap_status():
        ctx = get_context()
        return {"needsAdmin": not ctx.auth.has_users()}

    @router.post("/api/bootstrap/admin")
    async def bootstrap_admin(
        request: Request,
        email: str = Body(...),
        displayName: str = Body(...),
        password: str = Body(...),
        setupToken: str = Body(""),
    ):
        """Create the first lab admin when no users exist yet.

        Requires either the server's instance token (in `setupToken`, query or header)
        so a remote unauthenticated visitor cannot hijack an uninitialized server.
        """
        ctx = get_context()
        settings = get_settings()
        supplied = setupToken.strip() or supplied_token(request)
        if not supplied or not crypto_auth.same_secret(supplied, settings.token):
            raise HTTPException(403, "Provide the server setup token to initialize the first administrator.")
        try:
            user = await asyncio.to_thread(ctx.auth.bootstrap_admin, email, displayName, password)
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        raw_session, _ = ctx.auth.issue_session(
            user.id, crypto_auth.label_for(request.headers.get("user-agent", ""))
        )
        ctx.audit.record(
            actor_id=user.email,
            actor_type="user",
            action="auth.bootstrap_admin",
            target_type="user",
            target_id=user.id,
            ip_address=_client_ip(request),
            detail={"email": user.email},
        )
        response = JSONResponse({"ok": True, "user": user.to_public_dict()})
        _set_session_cookie(response, request, raw_session)
        return response

    # --- Invite preview & registration ------------------------------------

    @router.get("/api/register/preview")
    async def preview_invite(token: str = Query("")):
        ctx = get_context()
        try:
            invite = ctx.auth.preview_invite(token.strip())
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        return {
            "email": invite.email,
            "role": invite.role,
            "expiresAt": invite.expires_at,
        }

    @router.post("/api/register")
    async def register_with_invite(
        request: Request,
        token: str = Body(...),
        displayName: str = Body(...),
        password: str = Body(...),
    ):
        ctx = get_context()
        ip = _client_ip(request)
        try:
            user = await asyncio.to_thread(
                ctx.auth.register_with_invite, token.strip(), displayName, password
            )
        except AuthError as error:
            delay = ctx.auth.limiter.note_failure(f"register:{ip}")
            ctx.audit.record(
                actor_id="anonymous",
                actor_type="anonymous",
                action="auth.register_failed",
                ip_address=ip,
                detail={"reason": str(error)},
            )
            if delay:
                await asyncio.sleep(delay)
            raise HTTPException(error.status, str(error)) from error
        ctx.auth.limiter.note_success(f"register:{ip}")
        ctx.audit.record(
            actor_id=user.email,
            actor_type="user",
            action="auth.register",
            target_type="user",
            target_id=user.id,
            ip_address=ip,
            detail={"role": user.role},
        )
        raw_session, _ = ctx.auth.issue_session(
            user.id, crypto_auth.label_for(request.headers.get("user-agent", ""))
        )
        response = JSONResponse({"ok": True, "user": user.to_public_dict()})
        _set_session_cookie(response, request, raw_session)
        return response

    # --- Login / logout ---------------------------------------------------

    @router.post("/api/login")
    async def login(
        request: Request,
        password: str = Body(""),
        email: str = Body(""),
    ):
        ctx = get_context()
        settings = get_settings()
        ip = _client_ip(request)
        lab_mode = ctx.auth.has_users()

        if lab_mode or email.strip():
            clean_email = email.strip().lower()
            if not clean_email:
                return JSONResponse({"error": "Enter your email address."}, status_code=400)
            bucket = f"login:{ip}:{clean_email}"
            delay = ctx.auth.limiter.note_failure(bucket)
            if delay:
                await asyncio.sleep(delay)
            user = await asyncio.to_thread(ctx.auth.authenticate_user, clean_email, password)
            if user is None:
                ctx.audit.record(
                    actor_id=clean_email,
                    actor_type="anonymous",
                    action="auth.login_failed",
                    ip_address=ip,
                )
                return JSONResponse({"error": "Incorrect email or password."}, status_code=401)
            ctx.auth.limiter.note_success(bucket)
            raw_session, _ = ctx.auth.issue_session(
                user.id, crypto_auth.label_for(request.headers.get("user-agent", ""))
            )
            ctx.audit.record(
                actor_id=user.email,
                actor_type="user",
                action="auth.login",
                target_type="user",
                target_id=user.id,
                ip_address=ip,
            )
            response = JSONResponse({"ok": True, "user": user.to_public_dict()})
            _set_session_cookie(response, request, raw_session)
            return response

        # Legacy single-user password flow when no lab users exist yet.
        address = request.client.host if request.client else "unknown"
        if not settings.password_hash:
            return JSONResponse(
                {
                    "error": "No password is set on this install. Open the link the "
                    "server printed when it started."
                },
                status_code=403,
            )
        crypto_auth.note_failure(address)
        delay = crypto_auth.failure_delay(address)
        if delay:
            await asyncio.sleep(delay)
        if not await asyncio.to_thread(
            crypto_auth.verify_password,
            password,
            settings.password_hash,
            settings.password_salt,
        ):
            return JSONResponse({"error": "That is not the password."}, status_code=401)
        crypto_auth.note_success(address)
        response = JSONResponse({"ok": True})
        issue_legacy_session(response, request)
        return response

    @router.post("/api/logout")
    async def logout(request: Request):
        ctx = get_context()
        settings = get_settings()
        principal = current_principal(request)
        supplied = supplied_token(request)
        ctx.auth.revoke_session_token(supplied)
        if principal is not None:
            ctx.audit.record_principal(
                principal,
                action="auth.logout",
                ip_address=_client_ip(request),
            )
        record = crypto_auth.find_session(settings.sessions, supplied)
        if record is not None:
            settings.sessions = [s for s in settings.sessions if s is not record]
            save_settings()
        response = JSONResponse({"ok": True})
        response.delete_cookie(cookie_name)
        return response

    # --- Self-service account state & profile -----------------------------

    @router.get("/api/auth")
    async def auth_state(request: Request):
        ctx = get_context()
        settings = get_settings()
        principal = current_principal(request)
        supplied = supplied_token(request)
        lab_mode = ctx.auth.has_users()

        if principal is not None and principal.is_user:
            user = ctx.auth.get_user(principal.id)
            if user is None:
                raise HTTPException(401, "Session is no longer valid.")
            return {
                "mode": "lab",
                "hasPassword": True,
                "displayName": user.display_name,
                "user": user.to_public_dict(),
                "sessions": ctx.auth.list_user_sessions(user.id, principal.session_id),
            }

        return {
            "mode": "lab" if lab_mode else "single",
            "hasPassword": bool(settings.password_hash) or lab_mode,
            "displayName": settings.display_name,
            "user": {
                "id": "instance",
                "email": "",
                "displayName": settings.display_name or "Admin",
                "role": "admin",
                "status": "active",
            },
            "sessions": crypto_auth.describe(settings.sessions, supplied),
        }

    @router.post("/api/auth/password")
    async def set_password(
        request: Request,
        password: str = Body(..., embed=True),
        current: str = Body("", embed=True),
        display_name: str | None = Body(None, embed=True),
    ):
        ctx = get_context()
        settings = get_settings()
        principal = require_user(request)

        if principal.is_user:
            try:
                user = await asyncio.to_thread(
                    ctx.auth.change_password,
                    principal.id,
                    current,
                    password,
                    display_name=display_name,
                )
            except AuthError as error:
                return JSONResponse({"error": str(error)}, status_code=error.status)
            raw_session, _ = ctx.auth.issue_session(
                user.id, crypto_auth.label_for(request.headers.get("user-agent", ""))
            )
            ctx.audit.record_principal(
                principal,
                action="auth.password_changed",
                target_type="user",
                target_id=user.id,
                ip_address=_client_ip(request),
            )
            response = JSONResponse({"ok": True, "displayName": user.display_name})
            _set_session_cookie(response, request, raw_session)
            return response

        # Legacy instance-level password flow.
        if len(password) < 8:
            return JSONResponse({"error": "Use at least eight characters."}, status_code=400)
        if settings.password_hash:
            by_token = crypto_auth.same_secret(
                request.query_params.get("token", "")
                or request.headers.get("x-nexttex-token", ""),
                settings.token,
            )
            if not by_token and not await asyncio.to_thread(
                crypto_auth.verify_password,
                current,
                settings.password_hash,
                settings.password_salt,
            ):
                address = request.client.host if request.client else "unknown"
                crypto_auth.note_failure(address)
                return JSONResponse({"error": "That is not the current password."}, status_code=403)
        settings.password_hash, settings.password_salt = await asyncio.to_thread(
            crypto_auth.hash_password, password
        )
        settings.sessions = []
        if display_name is not None:
            settings.display_name = display_name.strip()[:60]
        save_settings()
        response = JSONResponse({"ok": True, "displayName": settings.display_name})
        issue_legacy_session(response, request)
        return response

    @router.delete("/api/auth/sessions")
    async def sign_out_others(request: Request):
        ctx = get_context()
        settings = get_settings()
        principal = require_user(request)
        if principal.is_user:
            ctx.auth.revoke_other_sessions(principal.id, principal.session_id)
            return {
                "ok": True,
                "sessions": ctx.auth.list_user_sessions(principal.id, principal.session_id),
            }
        supplied = supplied_token(request)
        record = crypto_auth.find_session(settings.sessions, supplied)
        settings.sessions = [record] if record is not None else []
        save_settings()
        return {"ok": True, "sessions": crypto_auth.describe(settings.sessions, supplied)}

    @router.post("/api/auth/name")
    async def set_display_name(request: Request, display_name: str = Body("", embed=True)):
        ctx = get_context()
        settings = get_settings()
        principal = require_user(request)
        if principal.is_user:
            try:
                user = ctx.auth.update_display_name(principal.id, display_name)
            except AuthError as error:
                raise HTTPException(error.status, str(error)) from error
            return {"ok": True, "displayName": user.display_name}
        settings.display_name = display_name.strip()[:60]
        save_settings()
        return {"ok": True, "displayName": settings.display_name}

    @router.get("/api/auth/preferences")
    async def get_preferences(request: Request, scope: str = Query("global"), key: str = Query("ui")):
        ctx = get_context()
        principal = require_user(request)
        if not principal.is_user:
            return {"value": {}}
        value = ctx.auth.get_preference(principal.id, scope, key, default={})
        return {"value": value}

    @router.put("/api/auth/preferences")
    async def put_preferences(
        request: Request,
        scope: str = Body("global"),
        key: str = Body("ui"),
        value: dict | list = Body(...),
    ):
        ctx = get_context()
        principal = require_user(request)
        if principal.is_user:
            ctx.auth.set_preference(principal.id, scope, key, value)
        return {"ok": True}

    @router.get("/api/lab/members")
    async def list_lab_members(request: Request, q: str = Query(""), limit: int = Query(50)):
        """Search active lab members so project owners can add collaborators."""
        require_user(request)
        ctx = get_context()
        return {"members": ctx.auth.search_active_members(q, limit=limit)}

    return router
