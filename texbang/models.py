"""Typed domain models for TexBang multi-user, sharing, SSH and Agent features."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

UserRole = Literal["admin", "member"]
UserStatus = Literal["active", "disabled"]
ProjectRole = Literal["owner", "editor", "viewer"]
PrincipalKind = Literal["user", "agent"]
ProjectSourceKind = Literal["managed", "local", "ssh"]
AgentVisibility = Literal["shared", "private"]

ROLE_RANK: dict[ProjectRole, int] = {
    "viewer": 1,
    "editor": 2,
    "owner": 3,
}

VALID_USER_ROLES: frozenset[str] = frozenset({"admin", "member"})
VALID_USER_STATUSES: frozenset[str] = frozenset({"active", "disabled"})
VALID_PROJECT_ROLES: frozenset[str] = frozenset({"owner", "editor", "viewer"})
VALID_AGENT_SCOPES: frozenset[str] = frozenset({"read", "write", "compile", "comment"})


class TexBangError(ValueError):
    """Base domain error carrying an HTTP status code for API handlers."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def role_allows(actual: ProjectRole | None, required: ProjectRole) -> bool:
    """Whether `actual` project membership meets or exceeds `required`."""
    if actual is None:
        return False
    return ROLE_RANK.get(actual, 0) >= ROLE_RANK[required]


@dataclass(frozen=True)
class User:
    id: str
    email: str
    display_name: str
    role: UserRole
    status: UserStatus
    created_at: float
    last_login_at: float | None = None
    password_hash: str = ""
    password_salt: str = ""
    llm_config_json: str = ""

    def to_public_dict(self) -> dict:
        return {
            "id": self.id,
            "email": self.email,
            "displayName": self.display_name,
            "role": self.role,
            "status": self.status,
            "createdAt": self.created_at,
            "lastLoginAt": self.last_login_at,
        }


@dataclass(frozen=True)
class Principal:
    """Authenticated caller resolved for an HTTP, SSE or WebSocket request."""

    kind: PrincipalKind
    id: str
    email: str
    display_name: str
    role: UserRole
    scopes: frozenset[str] = field(default_factory=frozenset)
    scoped_project_id: str | None = None
    session_id: str | None = None
    agent_token_id: str | None = None

    @property
    def is_admin(self) -> bool:
        return self.kind == "user" and self.role == "admin"

    @property
    def is_user(self) -> bool:
        return self.kind == "user"

    @property
    def is_agent(self) -> bool:
        return self.kind == "agent"

    def can_agent_access(self, project_id: str, required_scope: str) -> bool:
        if not self.is_agent:
            return False
        if self.scoped_project_id != project_id:
            return False
        if not required_scope:
            return True
        if required_scope == "read":
            return bool(self.scopes & {"read", "write", "compile", "comment"})
        return required_scope in self.scopes

    def actor_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.display_name or self.email or "Unnamed",
            "email": self.email,
            "role": self.role,
        }


@dataclass(frozen=True)
class Invite:
    id: str
    email: str
    role: UserRole
    created_by: str | None
    created_at: float
    expires_at: float
    used_at: float | None = None
    used_by: str | None = None
    revoked_at: float | None = None

    def status_at(self, now: float) -> str:
        if self.revoked_at is not None:
            return "revoked"
        if self.used_at is not None:
            return "used"
        if now >= self.expires_at:
            return "expired"
        return "pending"

    def to_dict(self, now: float) -> dict:
        return {
            "id": self.id,
            "email": self.email,
            "role": self.role,
            "createdBy": self.created_by,
            "createdAt": self.created_at,
            "expiresAt": self.expires_at,
            "usedAt": self.used_at,
            "usedBy": self.used_by,
            "revokedAt": self.revoked_at,
            "status": self.status_at(now),
        }


@dataclass(frozen=True)
class SessionRecord:
    id: str
    user_id: str
    label: str
    created_at: float
    last_seen_at: float
    expires_at: float
    revoked_at: float | None = None


@dataclass(frozen=True)
class ProjectRecord:
    id: str
    name: str
    root_path: str
    owner_id: str | None
    source_kind: ProjectSourceKind
    state: str
    state_at: float
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class ProjectMember:
    project_id: str
    user_id: str
    role: ProjectRole
    email: str
    display_name: str
    added_by: str | None
    created_at: float

    def to_dict(self) -> dict:
        return {
            "projectId": self.project_id,
            "userId": self.user_id,
            "role": self.role,
            "email": self.email,
            "displayName": self.display_name,
            "addedBy": self.added_by,
            "createdAt": self.created_at,
        }


@dataclass(frozen=True)
class SshKeyRecord:
    id: str
    owner_user_id: str
    project_id: str | None
    name: str
    public_key: str
    private_key_path: str
    fingerprint: str
    created_at: float

    def to_public_dict(self) -> dict:
        return {
            "id": self.id,
            "ownerUserId": self.owner_user_id,
            "projectId": self.project_id,
            "name": self.name,
            "publicKey": self.public_key,
            "fingerprint": self.fingerprint,
            "createdAt": self.created_at,
        }


@dataclass(frozen=True)
class ClientSshPublicKeyRecord:
    """User-uploaded client SSH public key used to authenticate inbound Git-over-SSH."""

    id: str
    owner_user_id: str
    name: str
    key_type: str
    public_key: str
    key_blob_b64: str
    fingerprint: str
    created_at: float
    last_used_at: float | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "ownerUserId": self.owner_user_id,
            "name": self.name,
            "keyType": self.key_type,
            "publicKey": self.public_key,
            "fingerprint": self.fingerprint,
            "createdAt": self.created_at,
            "lastUsedAt": self.last_used_at,
        }


@dataclass(frozen=True)
class SshHostRecord:
    id: str
    owner_user_id: str
    alias: str
    hostname: str
    port: int
    username: str
    key_id: str | None
    proxy_jump: str
    host_key_fingerprint: str
    created_at: float

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "ownerUserId": self.owner_user_id,
            "alias": self.alias,
            "hostname": self.hostname,
            "port": self.port,
            "username": self.username,
            "keyId": self.key_id,
            "proxyJump": self.proxy_jump,
            "hostKeyFingerprint": self.host_key_fingerprint,
            "createdAt": self.created_at,
        }


@dataclass(frozen=True)
class AgentTokenRecord:
    id: str
    project_id: str
    created_by: str | None
    agent_name: str
    scopes: frozenset[str]
    created_at: float
    expires_at: float | None
    last_used_at: float | None = None
    revoked_at: float | None = None

    def to_dict(self, now: float) -> dict:
        if self.revoked_at is not None:
            status = "revoked"
        elif self.expires_at is not None and now >= self.expires_at:
            status = "expired"
        else:
            status = "active"
        return {
            "id": self.id,
            "projectId": self.project_id,
            "createdBy": self.created_by,
            "agentName": self.agent_name,
            "scopes": sorted(self.scopes),
            "createdAt": self.created_at,
            "expiresAt": self.expires_at,
            "lastUsedAt": self.last_used_at,
            "revokedAt": self.revoked_at,
            "status": status,
        }


@dataclass(frozen=True)
class AuditEvent:
    id: int
    at: float
    actor_id: str
    actor_type: str
    action: str
    target_type: str
    target_id: str
    ip_address: str
    detail_json: str
