"""TexBang domain service container.

Lives in the `texbang` domain layer so both `server/` and `texbang_cli.py`
share one dependency container without introducing upward imports into `server`.
Also injects the persisted sandbox mode resolver into `nexttex.sandbox`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from nexttex import sandbox as nexttex_sandbox
from texbang.agent_gateway import AgentGatewayService
from texbang.audit import AuditService
from texbang.auth_service import AuthService
from texbang.crypto import SecretBox
from texbang.db import Database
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
    agent_gw: AgentGatewayService
    web_agent: WebAgentManager
    audit: AuditService

    def close(self) -> None:
        self.db.close()


_CURRENT: LabContext | None = None


def _resolve_sandbox_from_current() -> str | None:
    ctx = _CURRENT
    if ctx is None:
        return None
    stored = ctx.auth.get_lab_setting("sandbox", {"mode": "auto"})
    return str(stored.get("mode", "auto"))


def build_context(state_dir: Path | None = None) -> LabContext:
    target_dir = Path(state_dir) if state_dir is not None else texbang_state_dir()
    target_db = Database(target_dir / "texbang.db" if state_dir is not None else db_path())
    secrets_box = SecretBox(target_dir)
    auth = AuthService(target_db, secrets_box=secrets_box)
    ssh = SshService(target_db, target_dir)
    return LabContext(
        state_dir=target_dir,
        db=target_db,
        secrets=secrets_box,
        auth=auth,
        projects=ProjectService(target_db),
        ssh=ssh,
        agent_gw=AgentGatewayService(target_db),
        web_agent=WebAgentManager(target_db, auth, ssh),
        audit=AuditService(target_db),
    )


def get_context() -> LabContext:
    global _CURRENT
    if _CURRENT is None:
        _CURRENT = build_context()
        nexttex_sandbox.set_mode_resolver(_resolve_sandbox_from_current)
    return _CURRENT


def reset_context(state_dir: Path | None = None) -> LabContext:
    """Tear down any open DB handle and initialize a fresh LabContext."""
    global _CURRENT
    if _CURRENT is not None:
        _CURRENT.close()
    _CURRENT = build_context(state_dir)
    nexttex_sandbox.set_mode_resolver(_resolve_sandbox_from_current)
    return _CURRENT
