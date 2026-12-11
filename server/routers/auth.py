"""Authentication, email-invite registration, self-service profile, and lab directory routes."""

from __future__ import annotations

import asyncio
from typing import Callable
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from nexttex import auth as crypto_auth
from server import runtime as rt
from server.auth_pages import bootstrap_page, register_page, self_register_page
from server.context import get_context
from server.deps import client_ip, current_principal, require_user, trusted_base_url
from server.revocation import revoke_principal
from texbang.auth_service import AuthError, SELF_REGISTER_TTL_HOURS, normalize_email
from texbang.mailer import send_self_register_email


def build_auth_router(
    *,
    cookie_name: str,
    supplied_token: Callable[[Request], str],
) -> APIRouter:
    router = APIRouter()

    def _set_session_cookie(response: JSONResponse, request: Request, raw_token: str) -> None:
        is_https = trusted_base_url(request).startswith("https://")
        response.set_cookie(
            cookie_name,
            raw_token,
            httponly=True,
            samesite="lax",
            secure=is_https,
            max_age=crypto_auth.SESSION_TTL_SECONDS,
        )

    # --- Standalone registration page & bootstrap -------------------------

    @router.get("/signup", include_in_schema=False)
    async def signup_html():
        ctx = get_context()
        if not ctx.auth.has_users():
            return RedirectResponse("/bootstrap", status_code=302)
        if not ctx.allow_self_register:
            raise HTTPException(403, "Self-registration is disabled on this server.")
        return HTMLResponse(self_register_page())

    @router.get("/register", include_in_schema=False)
    async def register_html():
        return HTMLResponse(register_page())

    @router.get("/bootstrap", include_in_schema=False)
    async def bootstrap_html():
        ctx = get_context()
        if ctx.auth.has_users():
            return RedirectResponse("/", status_code=302)
        return HTMLResponse(bootstrap_page())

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
        """Create the first lab admin when no users exist yet using the one-time bootstrap token."""
        ctx = get_context()
        if ctx.auth.has_users():
            raise HTTPException(409, "An administrator account already exists.")
        supplied = setupToken.strip() or supplied_token(request)
        if not ctx.auth.verify_bootstrap_token(supplied):
            raise HTTPException(403, "Provide the one-time server setup token to initialize the first administrator.")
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
            ip_address=client_ip(request),
            detail={"email": user.email},
        )
        response = JSONResponse({"ok": True, "user": user.to_public_dict()})
        _set_session_cookie(response, request, raw_session)
        return response

    # --- Invite preview & registration ------------------------------------

    @router.get("/api/register/status")
    async def registration_status():
        ctx = get_context()
        return {
            "allowSelfRegister": ctx.allow_self_register,
            "smtpConfigured": ctx.auth.smtp_config().configured,
        }

    @router.post("/api/register/request")
    async def request_self_registration(
        request: Request,
        email: str = Body(..., embed=True),
    ):
        """Request a one-time non-admin (`member`) registration link by email when open registration is enabled at deploy time."""
        ctx = get_context()
        if not ctx.allow_self_register:
            raise HTTPException(403, "Self-registration is disabled on this server.")
        if not ctx.auth.has_users():
            raise HTTPException(
                403,
                "No administrator account exists yet. Initialize the first administrator before self-registration.",
            )
        ip = client_ip(request)
        try:
            clean_email = normalize_email(email)
            ctx.auth.signup_throttle.check_and_record(ip, clean_email)
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error

        smtp = ctx.auth.smtp_config()
        if not smtp.configured:
            raise HTTPException(
                503,
                "Email delivery (SMTP) is not configured on this server. Contact your administrator.",
            )

        generic_message = (
            "If this email is eligible, a one-time registration link has been sent to your inbox."
        )
        # Avoid account enumeration: return the same generic response if the email is already registered.
        if ctx.auth.get_user_by_email(clean_email) is not None:
            ctx.audit.record(
                actor_id=clean_email,
                actor_type="anonymous",
                action="auth.self_register_ignored_existing",
                ip_address=ip,
            )
            return {"ok": True, "message": generic_message}

        try:
            issued = ctx.auth.create_self_register_invite(
                clean_email,
                ttl_hours=SELF_REGISTER_TTL_HOURS,
            )
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        if issued is None:
            ctx.audit.record(
                actor_id=clean_email,
                actor_type="anonymous",
                action="auth.self_register_ignored_admin_invite",
                ip_address=ip,
            )
            return {"ok": True, "message": generic_message}
        raw_token, invite = issued

        register_url = f"{trusted_base_url(request)}/register?token={quote(raw_token, safe='')}"
        result = await asyncio.to_thread(
            send_self_register_email,
            smtp,
            invite.email,
            register_url,
            expires_hours=SELF_REGISTER_TTL_HOURS,
        )
        if not result.sent:
            try:
                ctx.auth.revoke_invite(invite.id)
            except AuthError:
                pass
            ctx.audit.record(
                actor_id=clean_email,
                actor_type="anonymous",
                action="auth.self_register_mail_failed",
                target_type="invite",
                target_id=invite.id,
                ip_address=ip,
                detail={"reason": result.detail},
            )
            raise HTTPException(
                502,
                "Could not send the registration email. Please try again later or contact your administrator.",
            )

        ctx.audit.record(
            actor_id=clean_email,
            actor_type="anonymous",
            action="auth.self_register_requested",
            target_type="invite",
            target_id=invite.id,
            ip_address=ip,
            detail={"role": invite.role},
        )
        return {"ok": True, "message": generic_message}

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
        ip = client_ip(request)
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
        ip = client_ip(request)
        if not ctx.auth.has_users():
            return JSONResponse(
                {"error": "No administrator account exists yet. Initialize the first admin via /bootstrap or texbang-cli init-admin."},
                status_code=403,
            )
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

    @router.post("/api/logout")
    async def logout(request: Request):
        ctx = get_context()
        principal = current_principal(request)
        supplied = supplied_token(request)
        ctx.auth.revoke_session_token(supplied)
        if principal is not None:
            if getattr(principal, "is_user", False):
                await revoke_principal(
                    str(principal.id),
                    only_session_id=principal.session_id,
                    stop_dsh=False,
                )
                await rt.DSH_WEB.stop_user(str(principal.id))
            ctx.audit.record_principal(
                principal,
                action="auth.logout",
                ip_address=client_ip(request),
            )
        response = JSONResponse({"ok": True})
        response.delete_cookie(cookie_name)
        return response

    # --- Self-service account state & profile -----------------------------

    @router.get("/api/auth")
    async def auth_state(request: Request):
        ctx = get_context()
        principal = require_user(request)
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

    @router.post("/api/auth/password")
    async def set_password(
        request: Request,
        password: str = Body(..., embed=True),
        current: str = Body("", embed=True),
        display_name: str | None = Body(None, embed=True),
    ):
        ctx = get_context()
        principal = require_user(request)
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
        raw_session, new_session = ctx.auth.issue_session(
            user.id, crypto_auth.label_for(request.headers.get("user-agent", ""))
        )
        await revoke_principal(
            user.id,
            keep_session_id=new_session.id,
            stop_dsh=False,
        )
        await rt.DSH_WEB.stop_user(user.id)
        ctx.audit.record_principal(
            principal,
            action="auth.password_changed",
            target_type="user",
            target_id=user.id,
            ip_address=client_ip(request),
        )
        response = JSONResponse({"ok": True, "displayName": user.display_name})
        _set_session_cookie(response, request, raw_session)
        return response

    @router.delete("/api/auth/sessions")
    async def sign_out_others(request: Request):
        ctx = get_context()
        principal = require_user(request)
        ctx.auth.revoke_other_sessions(principal.id, principal.session_id)
        await revoke_principal(
            principal.id,
            keep_session_id=principal.session_id,
            stop_dsh=False,
        )
        return {
            "ok": True,
            "sessions": ctx.auth.list_user_sessions(principal.id, principal.session_id),
        }

    @router.post("/api/auth/name")
    async def set_display_name(request: Request, display_name: str = Body("", embed=True)):
        ctx = get_context()
        principal = require_user(request)
        try:
            user = ctx.auth.update_display_name(principal.id, display_name)
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        return {"ok": True, "displayName": user.display_name}

    @router.get("/api/auth/preferences")
    async def get_preferences(request: Request, scope: str = Query("global"), key: str = Query("ui")):
        ctx = get_context()
        principal = require_user(request)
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
        ctx.auth.set_preference(principal.id, scope, key, value)
        return {"ok": True}

    @router.get("/api/lab/members")
    async def list_lab_members(request: Request, q: str = Query(""), limit: int = Query(50)):
        """Search active lab members so project owners can add collaborators."""
        require_user(request)
        ctx = get_context()
        return {"members": ctx.auth.search_active_members(q, limit=limit)}

    return router
