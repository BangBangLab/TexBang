"""Centralized, default-deny route classification and ACL evaluation for TexBang.

Every `/api/*` HTTP route and WebSocket endpoint must be explicitly classified
here. `tests/texbang/test_db_and_acl.py` walks `app.routes` (recursively across
included routers) and fails if any route lacks a rule or if any rule is phantom,
preventing forgotten authorization checks as the codebase evolves.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Iterable

from texbang.models import Principal, ProjectRole, role_allows


class AccessLevel(str, Enum):
    PUBLIC = "public"
    PAGE_STATE = "page_state"
    AUTH = "auth"
    ADMIN = "admin"
    PROJECT_READ = "project_read"
    PROJECT_WRITE = "project_write"
    PROJECT_ADMIN = "project_admin"
    AGENT_PROTOCOL = "agent_protocol"


@dataclass(frozen=True)
class RouteRule:
    methods: frozenset[str]
    template: str
    level: AccessLevel
    agent_scope: str = ""
    project_role: ProjectRole | None = None
    _regex: re.Pattern[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self._regex is None:
            object.__setattr__(self, "_regex", _compile_template(self.template))


def _compile_template(template: str) -> re.Pattern[str]:
    """Convert a FastAPI path template like `/api/projects/{project_id}/file` to a regex."""
    parts: list[str] = ["^"]
    index = 0
    for match in re.finditer(r"\{([A-Za-z0-9_]+)(?::([A-Za-z0-9_]+))?\}", template):
        parts.append(re.escape(template[index:match.start()]))
        name, converter = match.group(1), match.group(2)
        if converter == "path":
            parts.append(f"(?P<{name}>.+)")
        else:
            parts.append(f"(?P<{name}>[^/]+)")
        index = match.end()
    parts.append(re.escape(template[index:]))
    parts.append("$")
    return re.compile("".join(parts))


def _rule(methods: str | Iterable[str], template: str, level: AccessLevel,
          *, agent_scope: str = "", project_role: ProjectRole | None = None) -> RouteRule:
    if isinstance(methods, str):
        method_set = frozenset({methods.upper()})
    else:
        method_set = frozenset(m.upper() for m in methods)
    return RouteRule(
        methods=method_set,
        template=template,
        level=level,
        agent_scope=agent_scope,
        project_role=project_role,
    )


HTTP_RULES: tuple[RouteRule, ...] = (
    # --- Public / bootstrap / auth entrypoints ----------------------------
    _rule("POST", "/api/login", AccessLevel.PUBLIC),
    _rule("GET", "/api/register/status", AccessLevel.PUBLIC),
    _rule("POST", "/api/register/request", AccessLevel.PUBLIC),
    _rule("GET", "/api/register/preview", AccessLevel.PUBLIC),
    _rule("POST", "/api/register", AccessLevel.PUBLIC),
    _rule("GET", "/api/bootstrap/status", AccessLevel.PUBLIC),
    _rule("POST", "/api/bootstrap/admin", AccessLevel.PUBLIC),

    # --- Sandboxed published-page storage (uses page key, no cookie) ------
    _rule("POST", "/api/projects/{project_id}/pages/{name}/state", AccessLevel.PAGE_STATE),

    # --- Authenticated user self-service & global metadata ----------------
    _rule("POST", "/api/logout", AccessLevel.AUTH),
    _rule("GET", "/api/auth", AccessLevel.AUTH),
    _rule("POST", "/api/auth/password", AccessLevel.AUTH),
    _rule("DELETE", "/api/auth/sessions", AccessLevel.AUTH),
    _rule("POST", "/api/auth/name", AccessLevel.AUTH),
    _rule(("GET", "PUT"), "/api/auth/preferences", AccessLevel.AUTH),
    _rule(("GET", "PUT", "DELETE"), "/api/auth/llm", AccessLevel.AUTH),
    _rule("GET", "/api/lab/members", AccessLevel.AUTH),
    _rule("GET", "/api/projects", AccessLevel.AUTH),
    _rule("POST", "/api/projects/create", AccessLevel.AUTH),
    _rule("POST", "/api/projects/arrive", AccessLevel.AUTH),
    _rule("POST", "/api/projects/ssh", AccessLevel.AUTH),
    _rule(("GET", "PUT"), "/api/quick-input", AccessLevel.AUTH),
    _rule("DELETE", "/api/quick-input/{rule_id}", AccessLevel.AUTH),
    _rule("POST", "/api/quick-input/import", AccessLevel.AUTH),
    _rule("GET", "/api/dictionaries", AccessLevel.AUTH),
    _rule("GET", "/api/dictionaries/{code}/{name}", AccessLevel.AUTH),
    _rule("GET", "/api/tools", AccessLevel.AUTH),
    _rule("GET", "/api/templates", AccessLevel.AUTH),
    _rule("GET", "/api/tex/installing", AccessLevel.AUTH),
    _rule("GET", "/api/instance", AccessLevel.AUTH),
    _rule("POST", "/api/client-log", AccessLevel.AUTH),
    _rule("POST", "/api/report", AccessLevel.AUTH),
    _rule("GET", "/api/agent/status", AccessLevel.AUTH),
    _rule("GET", "/api/agent/harnesses", AccessLevel.AUTH),
    _rule("PUT", "/api/agent/selection", AccessLevel.AUTH),
    _rule("POST", "/api/agent/harnesses/{harness_id}/login/start", AccessLevel.AUTH),
    _rule("POST", "/api/agent/harnesses/{harness_id}/login/input", AccessLevel.AUTH),
    _rule("GET", "/api/agent/harnesses/{harness_id}/login/stream", AccessLevel.AUTH),
    _rule("POST", "/api/agent/harnesses/{harness_id}/login/cancel", AccessLevel.AUTH),
    _rule("POST", "/api/agent/harnesses/{harness_id}/logout", AccessLevel.AUTH),
    _rule("GET", "/api/settings/contact", AccessLevel.AUTH),

    # --- Isolated per-user SSH credentials, hosts and folder browser ------
    _rule("GET", "/api/ssh/git-info", AccessLevel.AUTH),
    _rule(("GET", "POST"), "/api/ssh/client-keys", AccessLevel.AUTH),
    _rule("DELETE", "/api/ssh/client-keys/{key_id}", AccessLevel.AUTH),
    _rule("GET", "/api/ssh/hosts", AccessLevel.AUTH),
    _rule("POST", "/api/ssh/hosts", AccessLevel.AUTH),
    _rule(("PUT", "DELETE"), "/api/ssh/hosts/{host_id}", AccessLevel.AUTH),
    _rule("POST", "/api/ssh/hosts/{host_id}/test", AccessLevel.AUTH),
    _rule(("GET", "POST"), "/api/ssh/keys", AccessLevel.AUTH),
    _rule("DELETE", "/api/ssh/keys/{key_id}", AccessLevel.AUTH),
    _rule("POST", "/api/ssh/connections", AccessLevel.AUTH),
    _rule("GET", "/api/ssh/connections/{key}/folders", AccessLevel.AUTH),
    _rule("DELETE", "/api/ssh/connections/{key}", AccessLevel.AUTH),

    # --- Admin-only server, user, invite and runtime controls -------------
    _rule(("GET", "POST"), "/api/admin/users", AccessLevel.ADMIN),
    _rule("PATCH", "/api/admin/users/{user_id}", AccessLevel.ADMIN),
    _rule(("GET", "POST"), "/api/admin/invites", AccessLevel.ADMIN),
    _rule("DELETE", "/api/admin/invites/{invite_id}", AccessLevel.ADMIN),
    _rule(("GET", "PUT"), "/api/admin/settings", AccessLevel.ADMIN),
    _rule("GET", "/api/admin/audit", AccessLevel.ADMIN),
    _rule("POST", "/api/admin/backup", AccessLevel.ADMIN),
    _rule("GET", "/api/admin/backup/download", AccessLevel.ADMIN),
    _rule("GET", "/api/admin/sandbox", AccessLevel.ADMIN),
    _rule("GET", "/api/browse", AccessLevel.ADMIN),
    _rule("POST", "/api/projects", AccessLevel.ADMIN),
    _rule("POST", "/api/projects/{project_id}/relocate", AccessLevel.ADMIN, project_role="owner"),
    _rule("POST", "/api/projects/{project_id}/tex/install", AccessLevel.ADMIN, project_role="editor"),
    _rule("POST", "/api/projects/{project_id}/scripts/install", AccessLevel.ADMIN, project_role="editor"),
    _rule("POST", "/api/settings/contact", AccessLevel.ADMIN),
    _rule("POST", "/api/agent/provider", AccessLevel.ADMIN),
    _rule("POST", "/api/agent/compact", AccessLevel.ADMIN),
    _rule("GET", "/api/claude/status", AccessLevel.ADMIN),
    _rule("POST", "/api/claude/login/start", AccessLevel.ADMIN),
    _rule("POST", "/api/claude/login/input", AccessLevel.ADMIN),
    _rule("GET", "/api/claude/login/stream", AccessLevel.ADMIN),
    _rule("POST", "/api/claude/login/cancel", AccessLevel.ADMIN),
    _rule("POST", "/api/claude/install", AccessLevel.ADMIN),
    _rule("GET", "/api/claude/install/stream", AccessLevel.ADMIN),
    _rule("POST", "/api/claude/logout", AccessLevel.ADMIN),

    # --- Project admin (owner) --------------------------------------------
    _rule("DELETE", "/api/projects/{project_id}", AccessLevel.PROJECT_ADMIN),
    _rule("POST", "/api/projects/{project_id}/shell-escape", AccessLevel.PROJECT_ADMIN),
    _rule("POST", "/api/projects/{project_id}/members", AccessLevel.PROJECT_ADMIN),
    _rule(("PATCH", "DELETE"), "/api/projects/{project_id}/members/{user_id}", AccessLevel.PROJECT_ADMIN),
    _rule(("GET", "POST"), "/api/projects/{project_id}/agent-tokens", AccessLevel.PROJECT_ADMIN),
    _rule("DELETE", "/api/projects/{project_id}/agent-tokens/{token_id}", AccessLevel.PROJECT_ADMIN),
    _rule(("GET", "PUT"), "/api/projects/{project_id}/ssh-binding", AccessLevel.PROJECT_ADMIN),

    # --- Project read (viewer, editor, owner, or read-scoped Agent) -------
    _rule("POST", "/api/projects/{project_id}/open", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/members", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("POST", "/api/projects/{project_id}/members/leave", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/tree", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/file", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/search", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/references", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/scripts/last", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/scripts/figure", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/tex/package", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/trash", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/highlights", AccessLevel.PROJECT_READ),
    _rule("POST", "/api/projects/{project_id}/highlights/layout", AccessLevel.PROJECT_READ),
    _rule("POST", "/api/projects/{project_id}/highlights", AccessLevel.PROJECT_WRITE),
    _rule("GET", "/api/projects/{project_id}/comments", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/history", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/history/blob", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/history/timeline", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/history/export", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/history/size", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/library", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/library/search", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/log", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/submit", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/submit/records", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/figures", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/headings", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/papers/pdfs", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/papers/pdf", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/context", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/context/memory", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/context/{document_id}/file", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/dictionary", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/grammar-ignored", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/prompts", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/submission-text", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/web-preview/events", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/web-source-map/{build_id}", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/web-builds/{build_id}/{asset:path}", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/download", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/git", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/git/diff", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/git/log", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/git/log/{sha}", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/git/changes/{name}", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/git/blame", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/symbols", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/documents", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule(("POST", "DELETE"), "/api/projects/{project_id}/previews", AccessLevel.PROJECT_READ),
    _rule("POST", "/api/projects/{project_id}/editor", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/pdf", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/synctex/inverse", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/synctex/forward", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/words", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/lint", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/agent/transcript", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/agent/archives", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/agent/archives/{name}", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/agent/usage", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/agent/session", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/agent/conversations", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/agent-presence", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/pages", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/pages/{name}", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/events", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/ssh-sync", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/ssh-sync/conflicts/{record}/{side}", AccessLevel.PROJECT_READ),
    _rule("GET", "/api/projects/{project_id}/pdf-split/settings", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/pdf-splits/{export_id}/full.pdf", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/pdf-splits/{export_id}/parts/{part_id}.pdf", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("GET", "/api/projects/{project_id}/pdf-splits/{export_id}/all.zip", AccessLevel.PROJECT_READ, agent_scope="read"),

    # --- Project write (editor, owner, or matching scoped Agent) ----------
    _rule("POST", "/api/projects/{project_id}/duplicate", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/state", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/name", AccessLevel.PROJECT_WRITE),
    _rule("PUT", "/api/projects/{project_id}/file", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/search/replace", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/rename", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/bib/fix", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/flush", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/file/new", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/file/rename", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/file/duplicate", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("DELETE", "/api/projects/{project_id}/file", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/scripts/run", AccessLevel.PROJECT_WRITE, agent_scope="compile"),
    _rule("POST", "/api/projects/{project_id}/scripts/stop", AccessLevel.PROJECT_WRITE, agent_scope="compile"),
    _rule("POST", "/api/projects/{project_id}/trash/{entry_id}/restore", AccessLevel.PROJECT_WRITE),
    _rule("DELETE", "/api/projects/{project_id}/trash/{entry_id}", AccessLevel.PROJECT_WRITE),
    _rule("DELETE", "/api/projects/{project_id}/trash", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/comments", AccessLevel.PROJECT_WRITE, agent_scope="comment"),
    _rule("POST", "/api/projects/{project_id}/comments/{thread_id}/accept", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/comments/{thread_id}/reply", AccessLevel.PROJECT_WRITE, agent_scope="comment"),
    _rule("POST", "/api/projects/{project_id}/comments/{thread_id}/resolve", AccessLevel.PROJECT_WRITE, agent_scope="comment"),
    _rule("DELETE", "/api/projects/{project_id}/comments/{thread_id}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/history/restore", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/history/label", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/history/changes", AccessLevel.PROJECT_WRITE),
    _rule("DELETE", "/api/projects/{project_id}/history", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/upload", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/library/scan", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/library/stop", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/library/resolve", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/library/add", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/library/checked-by-hand", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/library/verify", AccessLevel.PROJECT_WRITE, agent_scope="read"),
    _rule("DELETE", "/api/projects/{project_id}/library/unidentified", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/submit/records", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/reply", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/equation", AccessLevel.PROJECT_WRITE, agent_scope="compile"),
    _rule("POST", "/api/projects/{project_id}/context", AccessLevel.PROJECT_WRITE),
    _rule("PUT", "/api/projects/{project_id}/context/memory", AccessLevel.PROJECT_WRITE),
    _rule("PUT", "/api/projects/{project_id}/context/summary", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/context/sync", AccessLevel.PROJECT_WRITE),
    _rule("DELETE", "/api/projects/{project_id}/context/{document_id}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/context/distill", AccessLevel.PROJECT_WRITE),
    _rule(("POST", "DELETE"), "/api/projects/{project_id}/dictionary", AccessLevel.PROJECT_WRITE),
    _rule(("POST", "DELETE"), "/api/projects/{project_id}/grammar-ignored", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/prompts/copy", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/web-build", AccessLevel.PROJECT_WRITE, agent_scope="compile"),
    _rule("POST", "/api/projects/{project_id}/git/changes/{sha}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/git/backup/github", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/git/{action}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/template", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/settings", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/compile", AccessLevel.PROJECT_WRITE, agent_scope="compile"),
    _rule("POST", "/api/projects/{project_id}/agent/attachment", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/ask", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/archives/{name}/rename", AccessLevel.PROJECT_WRITE),
    _rule("DELETE", "/api/projects/{project_id}/agent/archives/{name}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/archives/{name}/continue", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/reset", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/mode", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/permission", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/session", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/model", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/interrupt", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/undo", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/conversations", AccessLevel.PROJECT_WRITE),
    _rule(("PATCH", "DELETE"), "/api/projects/{project_id}/agent/conversations/{conv_id}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/conversations/{conv_id}/activate", AccessLevel.PROJECT_WRITE),
    _rule("GET", "/api/projects/{project_id}/agent/history", AccessLevel.PROJECT_WRITE),
    _rule("GET", "/api/projects/{project_id}/agent/history/{conversation_id}", AccessLevel.PROJECT_WRITE),
    _rule(("GET", "POST"), "/api/projects/{project_id}/agent/windows", AccessLevel.PROJECT_WRITE),
    _rule("PUT", "/api/projects/{project_id}/agent/windows/order", AccessLevel.PROJECT_WRITE),
    _rule(("PATCH", "DELETE"), "/api/projects/{project_id}/agent/windows/{window_id}", AccessLevel.PROJECT_WRITE),
    _rule("PUT", "/api/projects/{project_id}/agent/windows/{window_id}/surface", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/windows/{window_id}/restart", AccessLevel.PROJECT_WRITE),
    _rule("GET", "/api/projects/{project_id}/agent/dsh-web-status", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/dsh-web-restart", AccessLevel.PROJECT_WRITE),
    _rule("GET", "/api/projects/{project_id}/agent/dsh-web", AccessLevel.PROJECT_WRITE),
    _rule(
        ("GET", "POST", "PUT", "PATCH", "DELETE"),
        "/api/projects/{project_id}/agent/dsh-web/",
        AccessLevel.PROJECT_WRITE,
    ),
    _rule(
        ("GET", "POST", "PUT", "PATCH", "DELETE"),
        "/api/projects/{project_id}/agent/dsh-web/{subpath:path}",
        AccessLevel.PROJECT_WRITE,
    ),
    _rule("GET", "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/status", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/restart", AccessLevel.PROJECT_WRITE),
    _rule("GET", "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}", AccessLevel.PROJECT_WRITE),
    _rule(
        ("GET", "POST", "PUT", "PATCH", "DELETE"),
        "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/",
        AccessLevel.PROJECT_WRITE,
    ),
    _rule(
        ("GET", "POST", "PUT", "PATCH", "DELETE"),
        "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/{subpath:path}",
        AccessLevel.PROJECT_WRITE,
    ),
    _rule("DELETE", "/api/projects/{project_id}/pages/{name}", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/ssh-sync/retry", AccessLevel.PROJECT_WRITE, agent_scope="write"),
    _rule("POST", "/api/projects/{project_id}/ssh-sync/conflicts/{record}/resolve", AccessLevel.PROJECT_WRITE),
    _rule("PUT", "/api/projects/{project_id}/pdf-split/settings", AccessLevel.PROJECT_WRITE),
    _rule("POST", "/api/projects/{project_id}/pdf-split", AccessLevel.PROJECT_WRITE, agent_scope="compile"),

    # --- Native external SSH / MCP Agent protocol -------------------------
    _rule(("GET", "POST", "DELETE"), "/api/mcp/{project_id}", AccessLevel.AGENT_PROTOCOL),
    _rule("GET", "/api/agent-api/v1/projects/{project_id}/files", AccessLevel.AGENT_PROTOCOL, agent_scope="read"),
    _rule("GET", "/api/agent-api/v1/projects/{project_id}/file", AccessLevel.AGENT_PROTOCOL, agent_scope="read"),
    _rule("POST", "/api/agent-api/v1/projects/{project_id}/edit", AccessLevel.AGENT_PROTOCOL, agent_scope="write"),
    _rule("POST", "/api/agent-api/v1/projects/{project_id}/compile", AccessLevel.AGENT_PROTOCOL, agent_scope="compile"),
    _rule("GET", "/api/agent-api/v1/projects/{project_id}/diagnostics", AccessLevel.AGENT_PROTOCOL, agent_scope="read"),
    _rule("GET", "/api/agent-api/v1/projects/{project_id}/comments", AccessLevel.AGENT_PROTOCOL, agent_scope="read"),
    _rule("POST", "/api/agent-api/v1/projects/{project_id}/comments/{thread_id}/reply", AccessLevel.AGENT_PROTOCOL, agent_scope="comment"),
    _rule("POST", "/api/agent-api/v1/projects/{project_id}/presence", AccessLevel.AGENT_PROTOCOL, agent_scope="read"),
    _rule("POST", "/api/agent-api/v1/projects/{project_id}/sync-notify", AccessLevel.AGENT_PROTOCOL, agent_scope="write"),
)

WS_RULES: tuple[RouteRule, ...] = (
    _rule("WEBSOCKET", "/api/projects/{project_id}/sync/{doc_id:path}", AccessLevel.PROJECT_READ, agent_scope="read"),
    _rule("WEBSOCKET", "/api/agent/harnesses/{harness_id}/login/ws", AccessLevel.AUTH),
    _rule("WEBSOCKET", "/api/projects/{project_id}/agent/gui", AccessLevel.PROJECT_WRITE),
    _rule("WEBSOCKET", "/api/projects/{project_id}/agent/cli", AccessLevel.PROJECT_WRITE),
    _rule("WEBSOCKET", "/api/projects/{project_id}/agent/dsh-web/", AccessLevel.PROJECT_WRITE),
    _rule("WEBSOCKET", "/api/projects/{project_id}/agent/dsh-web/{subpath:path}", AccessLevel.PROJECT_WRITE),
    _rule("WEBSOCKET", "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/", AccessLevel.PROJECT_WRITE),
    _rule("WEBSOCKET", "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/{subpath:path}", AccessLevel.PROJECT_WRITE),
)


def match_http_rule(method: str, path: str) -> tuple[RouteRule | None, dict[str, str]]:
    """Find the first matching HTTP ACL rule and extracted path parameters."""
    upper = method.upper()
    if upper == "HEAD":
        upper = "GET"
    for rule in HTTP_RULES:
        if upper not in rule.methods:
            continue
        matched = rule._regex.match(path)
        if matched is not None:
            return rule, matched.groupdict()
    return None, {}


def match_ws_rule(path: str) -> tuple[RouteRule | None, dict[str, str]]:
    """Find the matching WebSocket ACL rule and extracted path parameters."""
    for rule in WS_RULES:
        matched = rule._regex.match(path)
        if matched is not None:
            return rule, matched.groupdict()
    return None, {}


def evaluate_access(
    principal: Principal | None,
    rule: RouteRule | None,
    *,
    project_id: str | None = None,
    project_role: ProjectRole | None = None,
) -> tuple[bool, int, str]:
    """Pure authorization evaluator returning `(allowed, status_code, message)`."""
    if rule is None:
        return False, 403, "This endpoint is not authorized by policy."

    if rule.level in (AccessLevel.PUBLIC, AccessLevel.PAGE_STATE):
        return True, 200, ""

    if principal is None:
        return False, 401, "Authentication required."

    if rule.level == AccessLevel.AUTH:
        if principal.is_agent:
            return False, 403, "Agent tokens are restricted to their scoped project."
        return True, 200, ""

    if rule.level == AccessLevel.ADMIN:
        if not principal.is_admin:
            return False, 403, "Administrator permission required."
        if project_id:
            required_admin_role: ProjectRole = rule.project_role or "owner"
            if role_allows(project_role, required_admin_role):
                return True, 200, ""
            if project_role is None:
                return False, 404, "Project not found or access denied."
            return False, 403, f"This action requires {required_admin_role} permission on the project."
        return True, 200, ""

    if rule.level == AccessLevel.AGENT_PROTOCOL:
        if not project_id:
            return False, 400, "Missing project identifier."
        if principal.is_agent:
            if principal.can_agent_access(project_id, rule.agent_scope):
                return True, 200, ""
            return False, 403, "Agent token lacks access or scope for this project."
        if role_allows(project_role, "editor"):
            return True, 200, ""
        if rule.agent_scope == "read" and role_allows(project_role, "viewer"):
            return True, 200, ""
        return False, 403, "Insufficient permission for this project."

    # Project-scoped levels.
    if not project_id:
        return False, 400, "Missing project identifier."

    if principal.is_agent:
        if rule.level == AccessLevel.PROJECT_ADMIN:
            return False, 403, "Agent tokens cannot perform project administration."
        if rule.agent_scope and principal.can_agent_access(project_id, rule.agent_scope):
            return True, 200, ""
        return False, 403, "Agent token is not authorized for this operation."

    required: ProjectRole
    if rule.level == AccessLevel.PROJECT_READ:
        required = "viewer"
    elif rule.level == AccessLevel.PROJECT_WRITE:
        required = "editor"
    else:
        required = "owner"

    if role_allows(project_role, required):
        return True, 200, ""

    if project_role is None:
        return False, 404, "Project not found or access denied."
    return False, 403, f"This action requires {required} permission on the project."


def _walk_routes(routes, prefix: str = "") -> list[tuple[str, set[str] | None]]:
    """Recursively flatten FastAPI routes including `_IncludedRouter` wrappers."""
    found: list[tuple[str, set[str] | None]] = []
    for route in routes:
        if hasattr(route, "original_router"):
            inc_prefix = getattr(getattr(route, "include_context", None), "prefix", "") or ""
            found.extend(_walk_routes(route.original_router.routes, prefix + inc_prefix))
            continue
        nested = getattr(route, "routes", None)
        if nested:
            mount_path = getattr(route, "path", "") or ""
            found.extend(_walk_routes(nested, prefix + mount_path))
            continue
        path = getattr(route, "path", None)
        if not path:
            continue
        methods = getattr(route, "methods", None)
        found.append((prefix + path, set(methods) if methods is not None else None))
    return found


def collect_api_routes(app) -> list[tuple[str, str]]:
    """Return every registered `(METHOD_OR_WEBSOCKET, path)` under `/api/` across all routers."""
    collected: list[tuple[str, str]] = []
    for path, methods in _walk_routes(app.routes):
        if not path.startswith("/api/"):
            continue
        if methods is None:
            collected.append(("WEBSOCKET", path))
            continue
        for method in sorted(methods):
            if method in ("HEAD", "OPTIONS"):
                continue
            collected.append((method, path))
    return collected


def uncovered_routes(app) -> list[tuple[str, str]]:
    """Inspect a FastAPI app (including all included routers) for `/api/*` routes missing ACL rules."""
    missing: list[tuple[str, str]] = []
    for method, path in collect_api_routes(app):
        sample = re.sub(r"\{[A-Za-z0-9_]+(?::path)?\}", "sample", path)
        if method == "WEBSOCKET":
            rule, _ = match_ws_rule(sample)
            if rule is None:
                missing.append(("WEBSOCKET", path))
            continue
        rule, _ = match_http_rule(method, sample)
        if rule is None:
            missing.append((method, path))
    return missing


def phantom_rules(app) -> list[tuple[str, str]]:
    """Return any ACL rule in `HTTP_RULES`/`WS_RULES` that matches no registered `/api/*` route."""
    samples: list[tuple[str, str]] = []
    for method, path in collect_api_routes(app):
        sample = re.sub(r"\{[A-Za-z0-9_]+(?::path)?\}", "sample", path)
        samples.append((method, sample))

    stale: list[tuple[str, str]] = []
    for rule in HTTP_RULES:
        for method in sorted(rule.methods):
            if not any(m == method and rule._regex.match(sample) for m, sample in samples):
                stale.append((method, rule.template))
    for rule in WS_RULES:
        if not any(m == "WEBSOCKET" and rule._regex.match(sample) for m, sample in samples):
            stale.append(("WEBSOCKET", rule.template))
    return stale
