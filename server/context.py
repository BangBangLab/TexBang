"""Application service container for TexBang lab features.

Centralizes stateful singletons (SQLite Database and domain services) instead
of scattering globals across `server/main.py`, while offering a clean
`reset_context()` hook for isolated tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from texbang.agent_gateway import AgentGatewayService
from texbang.audit import AuditService
from texbang.auth_service import AuthService
from texbang.db import Database
from texbang.paths import db_path, texbang_state_dir
from texbang.project_service import ProjectService
from texbang.ssh_service import SshService
from texbang.web_agent_manager import WebAgentManager


@dataclass
class LabContext:
    state_dir: Path
    db: Database
    auth: AuthService
    projects: ProjectService
    ssh: SshService
    agent_gw: AgentGatewayService
    web_agent: WebAgentManager
    audit: AuditService

    def close(self) -> None:
        self.db.close()


_CURRENT: LabContext | None = None


def build_context(state_dir: Path | None = None) -> LabContext:
    target_dir = Path(state_dir) if state_dir is not None else texbang_state_dir()
    target_db = Database(target_dir / "texbang.db" if state_dir is not None else db_path())
    auth = AuthService(target_db)
    ssh = SshService(target_db, target_dir)
    return LabContext(
        state_dir=target_dir,
        db=target_db,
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
    return _CURRENT


def reset_context(state_dir: Path | None = None) -> LabContext:
    """Tear down any open DB handle and initialize a fresh LabContext."""
    global _CURRENT
    if _CURRENT is not None:
        _CURRENT.close()
    _CURRENT = build_context(state_dir)
    return _CURRENT
