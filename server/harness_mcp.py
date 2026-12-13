"""A private, process-lifetime MCP socket for one sandbox and one project."""
from __future__ import annotations

import asyncio
import json
import secrets

from nexttex.harness.review_mcp import configure
from server import runtime as rt
from server.agent_tools import tools_for
from texbang.mcp_server import dispatch_mcp_request
from texbang.models import Principal

HIGHLIGHT_TOOLS = frozenset(("texbang_list_highlights", "texbang_complete_highlight"))


async def attach(prepared, project_id: str, harness: str):
    if not getattr(prepared, "staging_home", None) or not hasattr(asyncio, "start_unix_server"):
        return
    principal = Principal(kind="agent", id="harness:" + secrets.token_hex(10), display_name=harness,
                          email="", role="member", scoped_project_id=project_id,
                          scopes=frozenset(("read", "write")))
    _, execute = tools_for(session_for=rt.session_for, safe_resolve=rt.safe_resolve, save_text=rt.save_text,
                           comments_for=rt.comments_for, wake_ssh_sync=rt.SSH_PROJECTS.wake)
    active = set()

    async def handle(reader, writer):
        active.add(writer)
        try:
            data = json.loads(await asyncio.wait_for(reader.readline(), 30))
            if not isinstance(data, dict) or prepared._cleaned:
                return
            reply = await dispatch_mcp_request(
                data, project_id=project_id, principal=principal, allowed_tools=HIGHLIGHT_TOOLS,
                executor=lambda name, args: execute(project_id, principal, name, args),
            )
            if reply:
                writer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
                await writer.drain()
        except (OSError, ValueError, asyncio.TimeoutError):
            pass
        finally:
            active.discard(writer)
            writer.close()

    try:
        socket = configure(prepared, harness)
        server = await asyncio.start_unix_server(handle, path=socket, limit=rt.MAX_TEXT_BYTES)
    except BaseException:
        prepared.cleanup()
        raise

    def close():
        server.close()
        for writer in active:
            writer.close()

    loop = asyncio.get_running_loop()
    prepared.close_mcp = lambda: loop.call_soon_threadsafe(close) if not loop.is_closed() else None
