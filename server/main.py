"""The TexBang server entrypoint and FastAPI application assembly.

Runtime state, lifecycle, watcher, and file helpers live in `server/runtime.py`;
HTTP middleware, authentication, ACL enforcement, CSP headers, and CRDT sync
WebSockets live in `server/middleware.py`; all domain routes live under
`server/routers/`.
"""

from __future__ import annotations

from fastapi import FastAPI

from nexttex.context import KINDS
from server import runtime as rt
from server.harness_mcp import attach as attach_harness_mcp
from server.middleware import (
    authorise_socket,
    authorise_socket_principal,
    register_middleware,
    same_origin_request,
    secure,
    sign_in_page,
    supplied_token,
)
from server.agent_helpers import (
    CLAUDE_MODELS,
    agent_provider_handler,
    agent_status_handler,
    selected_context,
)
from server.routers.highlights import router as highlights_router
from server.quick_input import router as quick_input_router
from server.routers.admin import build_admin_router
from server.routers.agent_api import build_agent_api_router
from server.routers.agent_pages import build_agent_pages_router
from server.routers.auth import build_auth_router
from server.routers.build import build_build_router
from server.routers.comments import build_comments_router
from server.routers.context import build_context_router
from server.routers.dsh_web_proxy import build_dsh_web_router
from server.routers.export import _source_newer_than, build_export_router
from server.routers.files import build_files_router
from server.routers.git import build_git_router
from server.routers.harness_cli import build_harness_cli_router
from server.routers.history import build_history_router
from server.routers.library import _bib_for, build_library_router, library_scan
from server.routers.projects import (
    BLANK_DOCUMENT,
    PROJECT_NAME_LIMIT,
    build_projects_router,
    template_scaffolds,
)
from server.routers.ssh import build_ssh_router
from server.routers.system import (
    PrecompressedStatic,
    build_system_router,
    mount_frontend,
)
from server.routers.templates import build_templates_router
from server.routers.trash import build_trash_router
from server.routers.web_agent import build_web_agent_router

# Shared runtime re-exports for callers (`server/run.py`) and test suites.
log = rt.log
SESSIONS = rt.SESSIONS
CLOSING = rt.CLOSING
LIBRARY_JOBS = rt.LIBRARY_JOBS
WATCH_RESTART = rt.WATCH_RESTART
SETTINGS = rt.SETTINGS
REGISTRY = rt.REGISTRY
SSH_PROJECTS = rt.SSH_PROJECTS
DSH_WEB = rt.DSH_WEB
DSH_WEB.attach_mcp = attach_harness_mcp
PTY_SESSIONS = rt.PTY_SESSIONS
PTY_SESSIONS.attach_mcp = attach_harness_mcp
AGENT_WINDOWS = rt.AGENT_WINDOWS
STOPPING = rt.STOPPING
STOPPED = rt.STOPPED
COOKIE = rt.COOKIE
FRONTEND = rt.FRONTEND
INSTALL_ROOT = rt.INSTALL_ROOT
BOOT = rt.BOOT
HEAD_AT_BOOT = rt.HEAD_AT_BOOT
CLOSE_WAIT_SECONDS = rt.CLOSE_WAIT_SECONDS
SESSION_IDLE_TIMEOUT = rt.SESSION_IDLE_TIMEOUT
COLLECT_EVERY = rt.COLLECT_EVERY
MAX_BODY_BYTES = rt.MAX_BODY_BYTES
MAX_UPLOAD_BYTES = rt.MAX_UPLOAD_BYTES
MAX_UPLOAD_TOTAL = rt.MAX_UPLOAD_TOTAL
MAX_UPLOAD_FILES = rt.MAX_UPLOAD_FILES
MAX_TEXT_BYTES = rt.MAX_TEXT_BYTES
MAX_LOG_BYTES = rt.MAX_LOG_BYTES

lifespan = rt.lifespan
session_for = rt.session_for
_open_session = rt.open_session
_close_session = rt.close_session
_wait_for_close = rt.wait_for_close
_ingest_on_loop = rt.ingest_on_loop
_ingest = rt.ingest
_safe = rt.safe_resolve
_safe_rel = rt.safe_rel
_document = rt.document
_save_text = rt.save_text
_comments = rt.comments_for
_tag = rt.tag
_size = rt.size_label
_copy_tree_skips = rt.copy_tree_skips
_project_settings = rt.project_settings_payload
_next_or_stop = rt.next_or_stop
_restart_watch = rt.restart_watch
_reap_once = rt.reap_once
_adopt_what_appeared = rt.adopt_what_appeared
_fold_tick = rt.fold_tick
_head_now = rt.head_now
_sign_in_page = sign_in_page
_same_origin_request = same_origin_request
_secure = secure
_supplied_token = supplied_token
_selected_context = selected_context
agent_status = agent_status_handler
agent_provider = agent_provider_handler

app = FastAPI(title="TexBang", lifespan=rt.lifespan, docs_url=None, redoc_url=None)
register_middleware(app)

app.include_router(quick_input_router)
app.include_router(highlights_router)
app.include_router(build_auth_router(cookie_name=rt.COOKIE, supplied_token=supplied_token))
app.include_router(build_admin_router())
app.include_router(build_projects_router())
app.include_router(build_ssh_router())
app.include_router(
    build_agent_api_router(
        session_for=rt.session_for,
        safe_resolve=rt.safe_resolve,
        save_text=rt.save_text,
        comments_for=rt.comments_for,
        wake_ssh_sync=rt.SSH_PROJECTS.wake,
        ensure_project_registered=rt.ensure_project_in_db,
    )
)
app.include_router(build_web_agent_router())
app.include_router(build_harness_cli_router())
app.include_router(build_agent_pages_router())
app.include_router(build_dsh_web_router())
app.include_router(build_files_router())
app.include_router(build_trash_router())
app.include_router(build_templates_router())
app.include_router(build_comments_router())
app.include_router(build_history_router())
app.include_router(build_library_router())
app.include_router(build_context_router())
app.include_router(build_git_router())
app.include_router(build_build_router())
app.include_router(build_export_router())
app.include_router(build_system_router())
mount_frontend(app)
