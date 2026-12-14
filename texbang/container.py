"""TexBang domain service container.

Lives in the `texbang` domain layer so both `server/` and `texbang_cli.py`
share one dependency container without introducing upward imports into `server`.
Also injects the persisted sandbox mode resolver into `nexttex.sandbox`.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from nexttex import sandbox as nexttex_sandbox
from texbang.agent_gateway import AgentGatewayService
from texbang.audit import AuditService
from texbang.auth_service import AuthService, parse_bool_flag
from texbang.crypto import SecretBox
from texbang.db import Database
from texbang.git_ssh_service import GitSshService
from texbang.paths import db_path, texbang_state_dir
from texbang.project_service import ProjectService
from texbang.ssh_service import SshService
from texbang.web_agent_manager import WebAgentManager


@dataclass
class LabContext:
    state_dir: Path
    db: Database
    secrets: SecretBox
    auth: AuthService
    projects: ProjectService
    ssh: SshService
    git_ssh: GitSshService
    agent_gw: AgentGatewayService
    web_agent: WebAgentManager
    audit: AuditService
    _allow_self_register: bool = False

    @property
    def allow_self_register(self) -> bool:
        """Deployment-time self-registration policy, immutable after startup."""
        return self._allow_self_register

    def close(self) -> None:
        self.db.close()


_CURRENT: LabContext | None = None


def _resolve_sandbox_from_current() -> str | None:
    ctx = _CURRENT
    if ctx is None:
        return None
    stored = ctx.auth.get_lab_setting("sandbox", {"mode": "auto"})
    return str(stored.get("mode", "auto"))


def _resolve_multiuser_from_current() -> bool:
    ctx = _CURRENT
    if ctx is None:
        return False
    return ctx.auth.has_users()


def build_context(
    state_dir: Path | None = None,
    *,
    allow_self_register: bool | None = None,
) -> LabContext:
    target_dir = Path(state_dir) if state_dir is not None else texbang_state_dir()
    target_db = Database(target_dir / "texbang.db" if state_dir is not None else db_path())
    secrets_box = SecretBox(target_dir)
    auth = AuthService(target_db, secrets_box=secrets_box)
    projects = ProjectService(target_db)
    ssh = SshService(target_db, target_dir)
    git_ssh = GitSshService(target_db, auth, projects, target_dir)
    self_reg = (
        bool(allow_self_register)
        if allow_self_register is not None
        else parse_bool_flag(os.environ.get("TEXBANG_ALLOW_SELF_REGISTER"))
    )
    return LabContext(
        state_dir=target_dir,
        db=target_db,
        secrets=secrets_box,
        auth=auth,
        projects=projects,
        ssh=ssh,
        git_ssh=git_ssh,
        agent_gw=AgentGatewayService(target_db),
        web_agent=WebAgentManager(target_db, auth, ssh, state_dir=target_dir),
        audit=AuditService(target_db),
        _allow_self_register=self_reg,
    )


def get_context() -> LabContext:
    global _CURRENT
    if _CURRENT is None:
        _CURRENT = build_context()
        nexttex_sandbox.set_mode_resolver(_resolve_sandbox_from_current)
        nexttex_sandbox.set_multiuser_resolver(_resolve_multiuser_from_current)
    return _CURRENT


def reset_context(
    state_dir: Path | None = None,
    *,
    allow_self_register: bool | None = None,
) -> LabContext:
    """Tear down any open DB handle and initialize a fresh LabContext."""
    global _CURRENT
    if _CURRENT is not None:
        _CURRENT.close()
    _CURRENT = build_context(state_dir, allow_self_register=allow_self_register)
    nexttex_sandbox.set_mode_resolver(_resolve_sandbox_from_current)
    nexttex_sandbox.set_multiuser_resolver(_resolve_multiuser_from_current)
    return _CURRENT
