"""Unified SSH router: per-user keys, host configs, bindings, remote browsing and project sync."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, HTTPException, Request

from server import runtime as rt
from server.context import get_context
from server.deps import client_ip, require_user
from texbang.git_ssh_service import GitSshError
from texbang.ssh_service import SshConfigError, connect_isolated_sftp


def build_ssh_router() -> APIRouter:
    router = APIRouter()

    def _owner_id(request: Request) -> str:
        return require_user(request).id

    # --- Inbound Git-over-SSH client public keys & server info ------------

    @router.get("/api/ssh/git-info")
    async def git_ssh_info(request: Request):
        require_user(request)
        return rt.git_ssh_status()

    @router.get("/api/ssh/client-keys")
    async def list_client_keys(request: Request):
        owner_id = _owner_id(request)
        keys = get_context().git_ssh.list_client_keys(owner_id)
        return {"keys": [k.to_dict() for k in keys]}

    @router.post("/api/ssh/client-keys")
    async def add_client_key(
        request: Request,
        name: str = Body(...),
        publicKey: str = Body(...),
    ):
        principal = require_user(request)
        try:
            key = get_context().git_ssh.add_client_key(principal.id, name, publicKey)
        except GitSshError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            principal,
            action="ssh.client_key_added",
            target_type="client_ssh_key",
            target_id=key.id,
            ip_address=client_ip(request),
            detail={"name": key.name, "fingerprint": key.fingerprint},
        )
        return {"key": key.to_dict()}

    @router.delete("/api/ssh/client-keys/{key_id}")
    async def delete_client_key(request: Request, key_id: str):
        principal = require_user(request)
        try:
            get_context().git_ssh.delete_client_key(principal.id, key_id)
        except GitSshError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            principal,
            action="ssh.client_key_deleted",
            target_type="client_ssh_key",
            target_id=key_id,
            ip_address=client_ip(request),
        )
        return {"ok": True}

    # --- Keys (outbound Ed25519 keypairs for lab servers) -----------------

    @router.get("/api/ssh/keys")
    async def list_keys(request: Request):
        owner_id = _owner_id(request)
        keys = get_context().ssh.list_keys(owner_id)
        return {"keys": [k.to_public_dict() for k in keys]}

    @router.post("/api/ssh/keys")
    async def create_key(
        request: Request,
        name: str = Body(..., embed=True),
        projectId: str | None = Body(None, embed=True),
    ):
        principal = require_user(request)
        owner_id = principal.id
        clean_project_id = (projectId or "").strip() or None
        if clean_project_id is not None:
            ctx = get_context()
            if rt.REGISTRY.path_for(clean_project_id) is None and ctx.projects.get_project(clean_project_id) is None:
                raise HTTPException(404, "Project not found.")
            rt.ensure_project_in_db(clean_project_id)
            if not principal.is_admin and ctx.projects.role_for(clean_project_id, principal.id) is None:
                raise HTTPException(403, "You do not have access to this project.")
        try:
            key = await asyncio.to_thread(
                get_context().ssh.generate_key, owner_id, name, project_id=clean_project_id
            )
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            principal,
            action="ssh.key_created",
            target_type="ssh_key",
            target_id=key.id,
            ip_address=client_ip(request),
            detail={"name": key.name},
        )
        return {"key": key.to_public_dict()}

    @router.delete("/api/ssh/keys/{key_id}")
    async def delete_key(request: Request, key_id: str):
        owner_id = _owner_id(request)
        try:
            get_context().ssh.delete_key(owner_id, key_id)
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            require_user(request),
            action="ssh.key_deleted",
            target_type="ssh_key",
            target_id=key_id,
            ip_address=client_ip(request),
        )
        return {"ok": True}

    # --- Hosts ------------------------------------------------------------

    @router.post("/api/ssh/hosts")
    async def create_host(
        request: Request,
        alias: str = Body(...),
        hostname: str = Body(...),
        username: str = Body(...),
        port: int = Body(22),
        keyId: str | None = Body(None),
        proxyJump: str = Body(""),
        hostKeyFingerprint: str = Body(""),
    ):
        owner_id = _owner_id(request)
        try:
            host = get_context().ssh.create_host(
                owner_id,
                alias=alias,
                hostname=hostname,
                username=username,
                port=port,
                key_id=keyId,
                proxy_jump=proxyJump,
                host_key_fingerprint=hostKeyFingerprint,
            )
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            require_user(request),
            action="ssh.host_created",
            target_type="ssh_host",
            target_id=host.id,
            ip_address=client_ip(request),
            detail={"alias": host.alias, "hostname": host.hostname},
        )
        return {"host": host.to_dict()}

    @router.put("/api/ssh/hosts/{host_id}")
    async def update_host(
        request: Request,
        host_id: str,
        alias: str | None = Body(None),
        hostname: str | None = Body(None),
        username: str | None = Body(None),
        port: int | None = Body(None),
        keyId: str | None = Body(None),
        proxyJump: str | None = Body(None),
        hostKeyFingerprint: str | None = Body(None),
    ):
        owner_id = _owner_id(request)
        try:
            host = get_context().ssh.update_host(
                owner_id,
                host_id,
                alias=alias,
                hostname=hostname,
                username=username,
                port=port,
                key_id=keyId,
                proxy_jump=proxyJump,
                host_key_fingerprint=hostKeyFingerprint,
            )
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            require_user(request),
            action="ssh.host_updated",
            target_type="ssh_host",
            target_id=host.id,
            ip_address=client_ip(request),
            detail={"alias": host.alias, "hostname": host.hostname},
        )
        return {"host": host.to_dict()}

    @router.delete("/api/ssh/hosts/{host_id}")
    async def delete_host(request: Request, host_id: str):
        owner_id = _owner_id(request)
        try:
            get_context().ssh.delete_host(owner_id, host_id)
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            require_user(request),
            action="ssh.host_deleted",
            target_type="ssh_host",
            target_id=host_id,
            ip_address=client_ip(request),
        )
        return {"ok": True}

    @router.post("/api/ssh/hosts/{host_id}/test")
    async def test_host(request: Request, host_id: str):
        owner_id = _owner_id(request)
        try:
            target = get_context().ssh.resolve_target(owner_id, host_id=host_id)
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error

        def probe() -> str:
            sftp = connect_isolated_sftp(target)
            try:
                return str(sftp.normalize("."))
            finally:
                sftp.close()

        try:
            home = await asyncio.to_thread(probe)
        except Exception as error:
            raise HTTPException(502, str(error)) from error
        return {"ok": True, "home": home}

    # --- Project SSH binding settings -------------------------------------

    @router.get("/api/projects/{project_id}/ssh-binding")
    async def get_project_binding(project_id: str):
        return {"binding": get_context().ssh.get_project_binding(project_id)}

    @router.put("/api/projects/{project_id}/ssh-binding")
    async def update_project_binding(
        request: Request,
        project_id: str,
        allowRemoteExec: bool = Body(..., embed=True),
    ):
        principal = require_user(request)
        existing_binding = get_context().ssh.get_project_binding(project_id)
        if existing_binding is None:
            raise HTTPException(404, "No SSH binding exists for this project.")
        if allowRemoteExec and existing_binding.get("ownerUserId") != principal.id:
            raise HTTPException(
                403,
                "Only the owner of the bound SSH key may enable remote SSH command execution.",
            )
        try:
            binding = get_context().ssh.set_allow_remote_exec(project_id, allowRemoteExec)
        except SshConfigError as error:
            raise HTTPException(error.status, str(error)) from error
        get_context().audit.record_principal(
            principal,
            action="ssh.binding_updated",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"allowRemoteExec": bool(allowRemoteExec)},
        )
        return {"binding": binding}

    # Include SSH remote browser & bidirectional sync routes on the same unified router.
    router.include_router(rt.SSH_PROJECTS.routes())

    return router
