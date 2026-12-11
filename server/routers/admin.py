"""Administrator routes for user directory, email-invite links, and lab settings."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from server.context import get_context
from server.deps import client_ip, require_admin, trusted_base_url
from server.revocation import revoke_principal
from texbang.auth_service import AuthError, DEFAULT_INVITE_TTL_HOURS
from texbang.mailer import send_invite_email
from texbang.models import Principal


def build_admin_router() -> APIRouter:
    router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])

    # --- Users ------------------------------------------------------------

    @router.get("/users")
    async def list_users():
        ctx = get_context()
        return {"users": [u.to_public_dict() for u in ctx.auth.list_users()]}

    @router.post("/users")
    async def create_user_directly(
        request: Request,
        email: str = Body(...),
        displayName: str = Body(...),
        password: str = Body(...),
        role: str = Body("member"),
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        try:
            user = await asyncio.to_thread(
                ctx.auth.create_user, email, displayName, password, role=role  # type: ignore[arg-type]
            )
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="admin.user_created",
            target_type="user",
            target_id=user.id,
            ip_address=client_ip(request),
            detail={"email": user.email, "role": user.role},
        )
        return {"user": user.to_public_dict()}

    @router.patch("/users/{user_id}")
    async def update_user(
        request: Request,
        user_id: str,
        role: str | None = Body(None),
        status: str | None = Body(None),
        displayName: str | None = Body(None),
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        try:
            user = ctx.auth.update_user_by_admin(
                user_id,
                role=role,  # type: ignore[arg-type]
                status=status,  # type: ignore[arg-type]
                display_name=displayName,
            )
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="admin.user_updated",
            target_type="user",
            target_id=user.id,
            ip_address=client_ip(request),
            detail={"role": user.role, "status": user.status, "email": user.email},
        )
        if user.status == "disabled":
            await revoke_principal(user.id)
        return {"user": user.to_public_dict()}

    # --- Email-bound single-use invites -----------------------------------

    @router.get("/invites")
    async def list_invites():
        ctx = get_context()
        now = time.time()
        return {"invites": [inv.to_dict(now) for inv in ctx.auth.list_invites()]}

    @router.post("/invites")
    async def create_invite(
        request: Request,
        email: str = Body(...),
        role: str = Body("member"),
        ttlHours: int = Body(DEFAULT_INVITE_TTL_HOURS),
        sendEmail: bool = Body(True),
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        created_by = principal.id
        try:
            raw_token, invite = ctx.auth.create_invite(
                email,
                role=role,  # type: ignore[arg-type]
                created_by=created_by,
                ttl_hours=ttlHours,
            )
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error

        invite_path = f"/register?token={quote(raw_token, safe='')}"
        invite_url = f"{trusted_base_url(request)}{invite_path}"
        mail_sent = False
        mail_detail = "Copy and send this registration link to the invited member."
        if sendEmail:
            smtp = ctx.auth.smtp_config()
            result = await asyncio.to_thread(
                send_invite_email,
                smtp,
                invite.email,
                invite_url,
                invited_by=principal.display_name,
                role=invite.role,
                expires_hours=ttlHours,
            )
            mail_sent = result.sent
            mail_detail = result.detail

        ctx.audit.record_principal(
            principal,
            action="admin.invite_created",
            target_type="invite",
            target_id=invite.id,
            ip_address=client_ip(request),
            detail={"email": invite.email, "role": invite.role, "emailSent": mail_sent},
        )

        return {
            "invite": invite.to_dict(time.time()),
            "invitePath": invite_path,
            "inviteUrl": invite_url,
            "emailSent": mail_sent,
            "emailDetail": mail_detail,
        }

    @router.delete("/invites/{invite_id}")
    async def revoke_invite(
        request: Request,
        invite_id: str,
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        try:
            invite = ctx.auth.revoke_invite(invite_id)
        except AuthError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="admin.invite_revoked",
            target_type="invite",
            target_id=invite.id,
            ip_address=client_ip(request),
            detail={"email": invite.email},
        )
        return {"invite": invite.to_dict(time.time())}

    # --- Lab-wide settings (SMTP, sandbox, LLM gateway) -------------------

    @router.get("/settings")
    async def get_lab_settings():
        ctx = get_context()
        smtp = dict(ctx.auth.get_lab_setting("smtp"))
        has_smtp_password = bool(smtp.pop("password", ""))
        llm = dict(ctx.auth.get_lab_setting("llm_gateway"))
        has_llm_key = bool(llm.pop("apiKey", ""))
        sandbox = ctx.auth.get_lab_setting("sandbox", {"mode": "auto"})
        proxies = ctx.auth.get_lab_setting("trusted_proxies", {"cidrs": "127.0.0.1,::1"})
        return {
            "smtp": {**smtp, "hasPassword": has_smtp_password},
            "llmGateway": {**llm, "hasApiKey": has_llm_key},
            "sandbox": sandbox,
            "trustedProxies": proxies,
            "selfRegistration": {
                "enabled": ctx.allow_self_register,
                "immutable": True,
            },
        }

    @router.put("/settings")
    async def put_lab_settings(
        request: Request,
        payload: dict = Body(...),
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        if "selfRegistration" in payload or "allowSelfRegister" in payload:
            raise HTTPException(
                400,
                "Self-registration is configured at deployment time and cannot be modified after startup.",
            )
        changed_sections: list[str] = []
        if isinstance(payload.get("smtp"), dict):
            existing = ctx.auth.get_lab_setting("smtp")
            incoming = dict(payload["smtp"])
            raw_port = incoming.get("port")
            if raw_port not in (None, ""):
                try:
                    if isinstance(raw_port, bool):
                        raise ValueError
                    port_val = int(raw_port)
                except (TypeError, ValueError):
                    raise HTTPException(400, "SMTP port must be an integer between 1 and 65535.")
                if not (1 <= port_val <= 65535):
                    raise HTTPException(400, "SMTP port must be between 1 and 65535.")
                incoming["port"] = port_val
            clear_password = bool(incoming.pop("clearPassword", False))
            if clear_password:
                incoming["password"] = ""
            elif not incoming.get("password") and existing.get("password"):
                incoming["password"] = existing["password"]
            incoming.pop("hasPassword", None)
            ctx.auth.set_lab_setting("smtp", incoming)
            changed_sections.append("smtp")
        if isinstance(payload.get("llmGateway"), dict):
            existing = ctx.auth.get_lab_setting("llm_gateway")
            incoming = dict(payload["llmGateway"])
            clear_key = bool(incoming.pop("clearApiKey", False))
            if clear_key:
                incoming["apiKey"] = ""
            elif not incoming.get("apiKey") and existing.get("apiKey"):
                incoming["apiKey"] = existing["apiKey"]
            incoming.pop("hasApiKey", None)
            ctx.auth.set_lab_setting("llm_gateway", incoming)
            changed_sections.append("llmGateway")
        if isinstance(payload.get("sandbox"), dict):
            mode = str(payload["sandbox"].get("mode", "auto"))
            if mode not in ("strict", "auto", "off"):
                raise HTTPException(400, "Sandbox mode must be 'strict', 'auto', or 'off'.")
            ctx.auth.set_lab_setting("sandbox", {"mode": mode})
            changed_sections.append("sandbox")
        if isinstance(payload.get("trustedProxies"), dict):
            cidrs = str(payload["trustedProxies"].get("cidrs", "127.0.0.1,::1"))
            ctx.auth.set_lab_setting("trusted_proxies", {"cidrs": cidrs})
            changed_sections.append("trustedProxies")
        ctx.audit.record_principal(
            principal,
            action="admin.settings_updated",
            target_type="lab_settings",
            target_id=",".join(changed_sections),
            ip_address=client_ip(request),
            detail={"sections": changed_sections},
        )
        return await get_lab_settings()

    @router.get("/sandbox")
    async def get_sandbox_status():
        from nexttex.sandbox import probe_sandbox

        return probe_sandbox().to_dict()

    # --- Audit log & SQLite online backup ---------------------------------

    @router.get("/audit")
    async def list_audit_logs(
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        action: str = Query(""),
        actorId: str = Query(""),
    ):
        ctx = get_context()
        entries = ctx.audit.query(limit=limit, offset=offset, action=action, actor_id=actorId)
        total = ctx.audit.count(action=action, actor_id=actorId)
        return {
            "entries": [e.to_dict() for e in entries],
            "total": total,
        }

    @router.post("/backup")
    async def create_backup(
        request: Request,
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_dir = ctx.state_dir / "backups"
        dest = backup_dir / f"texbang-{stamp}.db"
        await asyncio.to_thread(ctx.db.backup_to, dest)
        size = dest.stat().st_size if dest.exists() else 0
        ctx.audit.record_principal(
            principal,
            action="admin.backup_created",
            target_type="backup",
            target_id=dest.name,
            ip_address=client_ip(request),
            detail={"sizeBytes": size},
        )
        return {
            "ok": True,
            "filename": dest.name,
            "path": str(dest),
            "sizeBytes": size,
            "createdAt": time.time(),
        }

    @router.get("/backup/download")
    async def download_backup(
        request: Request,
        principal: Principal = Depends(require_admin),
    ):
        ctx = get_context()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        filename = f"texbang-{stamp}.db"
        tmp_dir = Path(tempfile.mkdtemp(prefix="texbang-dl-"))
        dest = tmp_dir / filename
        await asyncio.to_thread(ctx.db.backup_to, dest)
        size = dest.stat().st_size if dest.exists() else 0
        ctx.audit.record_principal(
            principal,
            action="admin.backup_downloaded",
            target_type="backup",
            target_id=filename,
            ip_address=client_ip(request),
            detail={"sizeBytes": size},
        )

        def _cleanup() -> None:
            try:
                dest.unlink(missing_ok=True)
                tmp_dir.rmdir()
            except OSError:
                pass

        return FileResponse(
            path=str(dest),
            media_type="application/x-sqlite3",
            filename=filename,
            background=BackgroundTask(_cleanup),
        )

    return router
