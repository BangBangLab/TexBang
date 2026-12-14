"""Streamable HTTP JSON-RPC 2.0 MCP server for native SSH / external Coding Agents."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from texbang import TEXBANG_VERSION
from texbang.agent_gateway import AgentGatewayError
from texbang.models import Principal

MCP_PROTOCOL_VERSION = "2025-03-26"

PDF_TARGET = "Assess the final compiled PDF. HTML is only an auxiliary reading view and needs no inspection or optimization."

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "texbang_list_highlights",
        "description": (
            "Read revision requests across the project. Use author=user for all pending requests, including "
            "null comments. Without a filter this also includes modified marks. Discussion-only and resolved "
            "threads are excluded. Read the current round and the message history. A single instruction "
            "can apply to several highlights. Ranges have 1-based lines and Unicode columns (end exclusive), "
            "element identities and the first and last five numbered lines. For generated output, "
            "element.rendered identifies the printed text and the source range names its generating command. "
            + PDF_TARGET
        ),
        "inputSchema": {"type": "object", "properties": {
            "document": {"type": "string"}, "author": {"enum": ["user", "agent"], "type": "string"},
            "id": {"type": "string"},
        }},
    },
    {
        "name": "texbang_complete_highlight",
        "description": (
            "After editing and checking the PDF, mark an open revision request green, keeping the same ID "
            "and conversation. Use its expectedRevision and refresh on conflict. "
            "Supply the new project-relative source ranges, with 1-based lines and optional 1-based Unicode "
            "columns (end exclusive). Each range should cover one complete revised unit, such as a full "
            "paragraph including inline math, an equation, a table or a figure. Combine edits within a unit "
            "into one continuous range. Omit text or supply the entire verified unit, since a short quote "
            "narrows the mark. For a deletion specify its surviving position and deleted=true. " + PDF_TARGET
        ),
        "inputSchema": {"type": "object", "required": ["highlightId", "expectedRevision", "replacements"],
                        "properties": {
            "highlightId": {"type": "string"}, "expectedRevision": {"type": "integer", "minimum": 1},
            "comment": {"type": "string"},
            "replacements": {"type": "array", "minItems": 1, "items": {
                "type": "object", "required": ["file", "startLine", "endLine"],
                "properties": {"file": {"type": "string"}, "text": {"type": "string"},
                               "deleted": {"type": "boolean"},
                               **{key: {"type": "integer", "minimum": 1} for key in
                                  ("startLine", "endLine", "startColumn", "endColumn")}}
            }},
        }},
    },
    {
        "name": "texbang_list_files",
        "description": "List files and folders in the collaborative LaTeX project.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "texbang_read_file",
        "description": "Read the live CRDT text of a project file (including unsaved collaborator typing).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project-relative file path, e.g. main.tex"},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
            },
            "required": ["path"],
        },
    },
    {
        "name": "texbang_edit_file",
        "description": (
            "Apply an exact-match or line-range edit directly into the live CRDT document. "
            "Human collaborators see the edit stream in real time without losing cursor position."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string", "description": "Exact snippet to replace."},
                "new_text": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "default": False},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
                "why": {"type": "string", "description": "Short reason stored in version history."},
                "compile": {"type": "boolean", "default": True},
            },
            "required": ["path", "new_text"],
        },
    },
    {
        "name": "texbang_write_file",
        "description": "Create or overwrite a text file inside the project via the collaborative store.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "text": {"type": "string"},
                "why": {"type": "string"},
                "compile": {"type": "boolean", "default": True},
            },
            "required": ["path", "text"],
        },
    },
    {
        "name": "texbang_compile",
        "description": "Build the document (or join an active build) and return outcome and diagnostics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "document": {"type": "string", "description": "Optional root .tex path."},
                "full": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "texbang_get_diagnostics",
        "description": "Read the latest LaTeX build diagnostics and plain-English error explanations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "document": {"type": "string"},
            },
        },
    },
    {
        "name": "texbang_list_comments",
        "description": "List annotation conversations including discussion-only and resolved threads. Use list_highlights for revision requests.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "texbang_reply_comment",
        "description": "Post a reply to an existing collaborator comment thread as this Agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["thread_id", "body"],
        },
    },
    {
        "name": "texbang_report_presence",
        "description": "Broadcast this agent's active file, line, and action status to human collaborators in the editor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project-relative file path currently being worked on."},
                "line": {"type": "integer", "minimum": 1, "default": 1},
                "action": {"type": "string", "description": "Short activity label, e.g. 'reading', 'editing', 'compiling'."},
            },
        },
    },
]

TOOL_REQUIRED_SCOPE: dict[str, str] = {
    "texbang_list_files": "read",
    "texbang_list_highlights": "read",
    "texbang_complete_highlight": "write",
    "texbang_read_file": "read",
    "texbang_edit_file": "write",
    "texbang_write_file": "write",
    "texbang_compile": "compile",
    "texbang_get_diagnostics": "read",
    "texbang_list_comments": "read",
    "texbang_reply_comment": "comment",
    "texbang_report_presence": "read",
}


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


async def dispatch_mcp_request(
    payload: dict[str, Any],
    *,
    project_id: str,
    principal: Principal,
    allowed_tools: frozenset[str] | None = None,
    executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid JSON-RPC 2.0 request.")

    method = str(payload.get("method") or "")
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    # Notifications carry no id and expect no JSON-RPC reply body.
    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return _rpc_result(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "TexBang", "version": TEXBANG_VERSION},
            },
        )

    if method == "ping":
        return _rpc_result(req_id, {})

    if method == "tools/list":
        visible = []
        for spec in TOOLS_SPEC:
            if allowed_tools is not None and spec["name"] not in allowed_tools:
                continue
            needed = TOOL_REQUIRED_SCOPE[spec["name"]]
            if principal.is_agent and not principal.can_agent_access(project_id, needed):
                continue
            visible.append(spec)
        return _rpc_result(req_id, {"tools": visible})

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if tool_name not in TOOL_REQUIRED_SCOPE or (allowed_tools is not None and tool_name not in allowed_tools):
            return _rpc_error(req_id, -32601, f"Unknown tool: {tool_name}")
        needed = TOOL_REQUIRED_SCOPE[tool_name]
        if principal.is_agent and not principal.can_agent_access(project_id, needed):
            return _rpc_error(req_id, -32001, f"Agent token lacks '{needed}' scope for {tool_name}.")
        try:
            outcome = await executor(tool_name, arguments)
            return _rpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(outcome, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            )
        except AgentGatewayError as error:
            return _rpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": str(error)}],
                    "isError": True,
                },
            )
        except Exception as error:
            return _rpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": f"Tool failed: {error}"}],
                    "isError": True,
                },
            )

    return _rpc_error(req_id, -32601, f"Method not found: {method}")
