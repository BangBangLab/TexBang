#!/usr/bin/env python3
"""Zero-dependency stdio-to-HTTP MCP bridge for SSH Coding Agents.

Allows any terminal Coding Agent that only supports stdio MCP servers to
connect to a TexBang project's Streamable HTTP MCP endpoint over HTTPS/HTTP:

    python3 -m texbang.mcp_bridge --url https://tex.lab.edu/api/mcp/<project_id> --token tb_agt_...
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def forward_once(url: str, token: str, line: str) -> str | None:
    data = line.encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            if resp.status == 202 or resp.status == 204:
                return None
            body = resp.read().decode("utf-8", errors="replace").strip()
            return body or None
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(line)
            req_id = parsed.get("id")
        except Exception:
            req_id = None
        if req_id is None:
            return None
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"HTTP {err.code}: {detail}"},
            }
        )
    except urllib.error.URLError as err:
        try:
            parsed = json.loads(line)
            req_id = parsed.get("id")
        except Exception:
            req_id = None
        if req_id is None:
            return None
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"Network error: {err.reason}"},
            }
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TexBang stdio-to-HTTP MCP bridge")
    parser.add_argument("--url", default=os.environ.get("TEXBANG_MCP_URL", ""), required=False)
    parser.add_argument("--token", default=os.environ.get("TEXBANG_AGENT_TOKEN", ""), required=False)
    args = parser.parse_args(argv)
    if not args.url or not args.token:
        print("Provide --url and --token (or TEXBANG_MCP_URL / TEXBANG_AGENT_TOKEN).", file=sys.stderr)
        return 2

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        reply = forward_once(args.url, args.token, line)
        if reply is not None:
            sys.stdout.write(reply + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
