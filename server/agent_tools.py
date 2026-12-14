"""Shared tool implementations for external and sandboxed project agents."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from nexttex.atomic import read_text
from nexttex.project import CONTROL_DIRS, PathRefused, is_control_path
from server import highlights, runtime as rt
from server.collab.comments import CommentError
from server.context import get_context
from texbang.agent_gateway import AgentGatewayError, compute_patched_text
from texbang.models import Principal


def tools_for(*, session_for, safe_resolve, save_text, comments_for, wake_ssh_sync):
    async def _broadcast_presence(
        project_id: str,
        principal: Principal,
        *,
        path: str = "",
        line: int = 1,
        action: str = "working",
    ) -> list[dict]:
        ctx = get_context()
        agents = ctx.agent_gw.presence.touch(
            project_id,
            principal.id,
            principal.display_name,
            path=path,
            line=line,
            action=action,
        )
        session = session_for(project_id)
        await session.events.publish({"type": "agent_presence", "agents": agents})
        return agents

    async def _live_text(session: Any, relative: str, target: Path) -> str:
        live = session.collab.open_texts().get(relative)
        if live is not None:
            return live
        if not target.is_file():
            raise AgentGatewayError(f"File not found: {relative}", status=404)
        text = await asyncio.to_thread(read_text, target)
        if text is None:
            raise AgentGatewayError(f"File is binary or unreadable: {relative}", status=400)
        return text

    async def _execute_tool(
        project_id: str,
        principal: Principal,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        session = session_for(project_id)

        if tool_name == "texbang_list_highlights":
            return {"reviewTarget": "PDF", "highlights": highlights.listing(
                session, args.get("document", ""), agent=True, author=args.get("author", ""),
                mark_id=args.get("id", ""))}
        if tool_name == "texbang_complete_highlight":
            if not principal.is_agent:
                raise AgentGatewayError("An Agent identity is required for completion.", status=403)
            result = highlights.complete(session, args, principal)
            await highlights.changed(session)
            return result

        if tool_name == "texbang_list_files":
            await _broadcast_presence(project_id, principal, action="browsing files")
            tree = await asyncio.to_thread(session.project.tree)
            return {"projectId": project_id, "tree": tree}

        def _resolve_agent_file(rel: str, *, for_write: bool) -> tuple[Path, str]:
            if for_write:
                try:
                    target = session.project.resolve_for_write(rel)
                except PathRefused as exc:
                    raise AgentGatewayError(str(exc), status=403) from exc
                except PermissionError as exc:
                    raise AgentGatewayError("path is outside the project", status=403) from exc
                except (OSError, ValueError) as exc:
                    raise AgentGatewayError("bad path", status=400) from exc
            else:
                target = safe_resolve(session, rel)
            try:
                relative = session.project.relative(target)
            except (OSError, ValueError) as exc:
                raise AgentGatewayError("bad path", status=400) from exc
            parts = [p for p in relative.replace("\\", "/").split("/") if p]
            if not for_write and parts and parts[0].lower() in CONTROL_DIRS:
                raise AgentGatewayError(f"access to control directory '{parts[0]}' is not allowed", status=403)
            if for_write and is_control_path(relative):
                raise AgentGatewayError(f"writing control path '{relative}' is not allowed", status=403)
            return target, relative

        if tool_name == "texbang_read_file":
            rel = str(args.get("path") or "").strip()
            if not rel:
                raise AgentGatewayError("path is required.", status=400)
            target, relative = _resolve_agent_file(rel, for_write=False)
            content = await _live_text(session, relative, target)
            start_line = args.get("start_line")
            end_line = args.get("end_line")
            try:
                lo_raw = int(start_line) if start_line is not None else None
                hi_raw = int(end_line) if end_line is not None else None
            except (TypeError, ValueError) as exc:
                raise AgentGatewayError("start_line and end_line must be integers.", status=400) from exc
            await _broadcast_presence(
                project_id, principal, path=relative, line=max(1, lo_raw or 1), action="reading"
            )
            lines = content.splitlines()
            if lo_raw is not None or hi_raw is not None:
                lo = max(1, lo_raw or 1)
                hi = min(len(lines), hi_raw if hi_raw is not None else len(lines))
                sliced = "\n".join(lines[lo - 1 : hi])
                return {"path": relative, "startLine": lo, "endLine": hi, "totalLines": len(lines), "text": sliced}
            return {"path": relative, "totalLines": len(lines), "text": content}

        if tool_name == "texbang_edit_file":
            rel = str(args.get("path") or "").strip()
            if not rel:
                raise AgentGatewayError("path is required.", status=400)
            target, relative = _resolve_agent_file(rel, for_write=True)
            current = await _live_text(session, relative, target)
            updated, landing_line = compute_patched_text(
                current,
                old_text=args.get("old_text"),
                new_text=str(args.get("new_text") or ""),
                replace_all=bool(args.get("replace_all", False)),
                start_line=args.get("start_line"),
                end_line=args.get("end_line"),
            )
            encoded_len = len(updated.encode("utf-8"))
            if encoded_len > rt.MAX_TEXT_BYTES:
                raise AgentGatewayError("File exceeds maximum allowed text size.", status=413)
            why = str(args.get("why") or f"Edited by {principal.display_name}")
            await save_text(session, target, updated, why=why, principal=principal)
            if args.get("compile", True):
                session.schedule_compile()
            wake_ssh_sync(project_id)
            await session.events.publish({
                "type": "files_changed", "paths": [relative], "origin": principal.id, "structural": False,
            })
            await _broadcast_presence(project_id, principal, path=relative, line=landing_line, action="editing")
            return {"ok": True, "path": relative, "line": landing_line, "bytes": encoded_len}

        if tool_name == "texbang_write_file":
            rel = str(args.get("path") or "").strip()
            if not rel:
                raise AgentGatewayError("path is required.", status=400)
            target, relative = _resolve_agent_file(rel, for_write=True)
            existed = target.exists()
            text = str(args.get("text") or "")
            encoded_len = len(text.encode("utf-8"))
            if encoded_len > rt.MAX_TEXT_BYTES:
                raise AgentGatewayError("File exceeds maximum allowed text size.", status=413)
            why = str(args.get("why") or f"Written by {principal.display_name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            await save_text(session, target, text, why=why, principal=principal)
            if args.get("compile", True):
                session.schedule_compile()
            wake_ssh_sync(project_id)
            await session.events.publish({
                "type": "files_changed", "paths": [relative], "origin": principal.id, "structural": not existed,
            })
            await _broadcast_presence(project_id, principal, path=relative, line=1, action="writing")
            return {"ok": True, "path": relative, "created": not existed, "bytes": encoded_len}

        if tool_name == "texbang_compile":
            doc = str(args.get("document") or "").strip() or None
            full = bool(args.get("full", False))
            await _broadcast_presence(project_id, principal, path=doc or "", action="compiling")
            try:
                result = await session.compile(document=doc, force_full=full, cause="agent")
            except LookupError as exc:
                raise AgentGatewayError(str(exc), status=404) from exc
            duration_s = (
                result.duration
                if hasattr(result, "duration")
                else getattr(result, "duration_s", 0.0)
            )
            raw_diags = (
                result.log.diagnostics
                if getattr(result, "log", None) is not None
                else getattr(result, "diagnostics", None) or []
            )

            def _diag_rel(raw_file: Any) -> str | None:
                if not raw_file:
                    return None
                try:
                    return session.project.relative(Path(raw_file))
                except (OSError, ValueError):
                    return str(raw_file)

            return {
                "outcome": result.outcome.value if hasattr(result.outcome, "value") else str(result.outcome),
                "durationMs": round(float(duration_s or 0.0) * 1000),
                "diagnostics": [
                    {
                        "severity": d.severity,
                        "message": d.message,
                        "file": _diag_rel(d.file),
                        "line": d.line,
                    }
                    for d in raw_diags[:100]
                ],
            }

        if tool_name == "texbang_get_diagnostics":
            doc = str(args.get("document") or "").strip()
            state = session.documents.get(doc) if doc else next(iter(session.documents.values()), None)
            if state is None:
                return {"document": "", "diagnostics": []}
            return {"document": state.path, "diagnostics": state.diagnostics[:100]}

        if tool_name == "texbang_list_comments":
            await _broadcast_presence(project_id, principal, action="reading comments")
            threads = comments_for(session, principal).listing()
            return {"threads": threads}

        if tool_name == "texbang_reply_comment":
            thread_id = str(args.get("thread_id") or "").strip()
            body = str(args.get("body") or "").strip()
            if not thread_id or not body:
                raise AgentGatewayError("thread_id and body are required.", status=400)
            try:
                comments_for(session, principal).reply(thread_id, body, agent=True)
            except CommentError as exc:
                raise AgentGatewayError(str(exc), status=400) from exc
            except LookupError as exc:
                raise AgentGatewayError(str(exc), status=404) from exc
            await _broadcast_presence(project_id, principal, action="replying to comment")
            return {"ok": True, "threadId": thread_id}

        if tool_name == "texbang_report_presence":
            rel = str(args.get("path") or "").strip()
            try:
                line = max(1, int(args.get("line") or 1))
            except (TypeError, ValueError):
                line = 1
            action = str(args.get("action") or "working").strip()[:80] or "working"
            agents = await _broadcast_presence(
                project_id, principal, path=rel, line=line, action=action
            )
            return {"ok": True, "agents": agents}

        raise AgentGatewayError(f"Unsupported tool: {tool_name}", status=400)

    return _broadcast_presence, _execute_tool
