"""Lab project member sharing routes."""

from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Body, HTTPException, Request

from server.context import get_context
from server.deps import client_ip, require_user
from texbang.project_service import ProjectError


def build_projects_router(
    *,
    ensure_project_registered: Callable[[str], None],
    publish_members_changed: Callable[[str], None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/projects/{project_id}")

    @router.get("/members")
    async def list_members(request: Request, project_id: str):
        principal = require_user(request)
        ensure_project_registered(project_id)
        ctx = get_context()
        members = ctx.projects.list_members(project_id)
        my_role = (
            ctx.projects.role_for(project_id, principal.id)
            if principal.is_user
            else "owner"
        )
        if principal.is_admin and my_role is None:
            my_role = "owner"
        return {
            "projectId": project_id,
            "myRole": my_role,
            "canManage": principal.is_admin or my_role == "owner",
            "members": [m.to_dict() for m in members],
        }

    @router.post("/members")
    async def add_member(
        request: Request,
        project_id: str,
        userId: str | None = Body(None),
        email: str | None = Body(None),
        role: str = Body("editor"),
    ):
        principal = require_user(request)
        ensure_project_registered(project_id)
        ctx = get_context()
        try:
            member = ctx.projects.add_or_update_member(
                project_id,
                user_id=userId,
                email=email,
                role=role,  # type: ignore[arg-type]
                added_by=principal.id if principal.is_user else None,
            )
        except ProjectError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="project.member_added",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"memberId": member.user_id, "email": member.email, "role": member.role},
        )
        if publish_members_changed:
            publish_members_changed(project_id)
        return {
            "member": member.to_dict(),
            "members": [m.to_dict() for m in ctx.projects.list_members(project_id)],
        }

    @router.patch("/members/{user_id}")
    async def update_member_role(
        request: Request,
        project_id: str,
        user_id: str,
        role: str = Body(..., embed=True),
    ):
        principal = require_user(request)
        ensure_project_registered(project_id)
        ctx = get_context()
        try:
            member = ctx.projects.add_or_update_member(
                project_id,
                user_id=user_id,
                role=role,  # type: ignore[arg-type]
                added_by=principal.id if principal.is_user else None,
            )
        except ProjectError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="project.member_updated",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"memberId": member.user_id, "role": member.role},
        )
        if publish_members_changed:
            publish_members_changed(project_id)
        return {
            "member": member.to_dict(),
            "members": [m.to_dict() for m in ctx.projects.list_members(project_id)],
        }

    @router.delete("/members/{user_id}")
    async def remove_member(request: Request, project_id: str, user_id: str):
        principal = require_user(request)
        ensure_project_registered(project_id)
        ctx = get_context()
        try:
            ctx.projects.remove_member(project_id, user_id)
        except ProjectError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="project.member_removed",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"memberId": user_id},
        )
        if publish_members_changed:
            publish_members_changed(project_id)
        return {
            "ok": True,
            "members": [m.to_dict() for m in ctx.projects.list_members(project_id)],
        }

    @router.post("/members/leave")
    async def leave_project(request: Request, project_id: str):
        principal = require_user(request)
        if not principal.is_user:
            raise HTTPException(400, "Instance credentials cannot leave a project.")
        ensure_project_registered(project_id)
        ctx = get_context()
        try:
            ctx.projects.remove_member(project_id, principal.id)
        except ProjectError as error:
            raise HTTPException(error.status, str(error)) from error
        ctx.audit.record_principal(
            principal,
            action="project.member_left",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
        )
        if publish_members_changed:
            publish_members_changed(project_id)
        return {"ok": True}

    return router
