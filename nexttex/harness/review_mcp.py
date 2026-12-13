"""Configure native clients in their temporary HOME, outside the manuscript."""
from __future__ import annotations

import json
from pathlib import Path

from .sandbox_exec import PreparedHarnessExec, SANDBOX_HOME, _write_private_bytes

BRIDGE = """import socket, sys
from pathlib import Path
for line in sys.stdin.buffer:
    with socket.socket(socket.AF_UNIX) as stream:
        stream.connect(str(Path(__file__).with_name("review.sock")))
        stream.sendall(line)
        reply = stream.makefile("rb").readline()
        if reply:
            sys.stdout.buffer.write(reply)
            sys.stdout.buffer.flush()
"""


def configure(prepared: PreparedHarnessExec, harness: str) -> Path:
    root = prepared.staging_home
    assert root is not None
    home = Path(SANDBOX_HOME) if prepared.sandboxed else root
    bridge = str(home / "review.py")
    _write_private_bytes(root / "review.py", BRIDGE.encode(), root=root)
    config = {"command": "python3", "args": ["-I", bridge]}
    if harness == "codex":
        prepared.argv.extend(["-c", 'mcp_servers.texbang.command="python3"',
                              "-c", "mcp_servers.texbang.args=" + json.dumps(config["args"])])
    elif harness in ("claude", "agy"):
        path = "review.json" if harness == "claude" else ".gemini/config/mcp_config.json"
        data = json.dumps({"mcpServers": {"texbang": config}})
        _write_private_bytes(root / path, data.encode(), root=root)
        if harness == "claude":
            prepared.argv.extend(["--mcp-config", str(home / path)])
    else:
        config.update(transport="stdio", serverName="texbang", env={}, cwd=prepared.cwd)
        data = [{"insert": [{"id": "texbang-review", "name": "@deepseek-ai/dsh-mcp-client", "config": config}]}]
        _write_private_bytes(root / "review.yml", json.dumps(data).encode(), root=root)
        if harness == "dsh-web":
            at = prepared.argv.index("--profile")+2
            prepared.argv[at:at] = ["--patch", str(home / "review.yml")]
        else:
            prepared.env["TEXBANG_REVIEW_PATCH"] = str(home / "review.yml")
    return root / "review.sock"
