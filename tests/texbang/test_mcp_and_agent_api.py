"""End-to-end tests for project Agent tokens, Streamable HTTP MCP, CRDT sync, comments and Presence."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from nexttex import webbuild
from server import main as server_main
from server.context import reset_context


@pytest.fixture
def agent_lab(tmp_path: Path, monkeypatch):
    ctx = reset_context(tmp_path / "lab-agent")
    managed_root = tmp_path / "managed-projects"
    managed_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed_root)

    alice = ctx.auth.bootstrap_admin("alice@lab.edu", "Alice", "alice-pw-123")
    bob = ctx.auth.create_user("bob@lab.edu", "Bob", "bob-pw-123", role="member")
    yield {"ctx": ctx, "alice": alice, "bob": bob}

    server_main.SESSIONS.clear()
    server_main.REGISTRY._write([])
    ctx.close()
    reset_context(tmp_path / "lab-agent-after")


class _UserSession:
    """Thin wrapper sharing one TestClient event loop with isolated per-user session cookies."""

    def __init__(self, client: TestClient, cookie_value: str) -> None:
        self._client = client
        self._headers = {"Cookie": f"{server_main.COOKIE}={cookie_value}"}

    def get(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.get(url, headers=headers, **kw)

    def post(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.post(url, headers=headers, **kw)

    def delete(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.delete(url, headers=headers, **kw)


def _login_as(client: TestClient, email: str, password: str) -> _UserSession:
    client.cookies.clear()
    r = client.post("/api/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    cookie = r.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return _UserSession(client, cookie)


def _close_sessions(client: TestClient) -> None:
    for pid, session in list(server_main.SESSIONS.items()):
        if session._loop is not None and not session._loop.is_closed():
            client.portal.call(server_main._close_session, pid, session)


def test_mcp_agent_token_crdt_edit_comments_presence_and_scope_isolation(agent_lab) -> None:
    with TestClient(server_main.app) as client:
        try:
            c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")

            p1 = c_alice.post("/api/projects/create", json={"name": "Paper One"}).json()["id"]
            p2 = c_alice.post("/api/projects/create", json={"name": "Paper Two"}).json()["id"]
            c_alice.post(f"/api/projects/{p1}/open")

            # Seed a human comment thread for the Agent to read and answer.
            anchor = base64.b64encode(b"").decode("ascii")
            tid = c_alice.post(
                f"/api/projects/{p1}/comments",
                json={
                    "path": "main.tex",
                    "start": anchor,
                    "end": anchor,
                    "quote": "\\begin{document}",
                    "line": 3,
                    "body": "Please add a title and abstract.",
                },
            ).json()["id"]

            # Issue full-access Agent token scoped ONLY to Paper One.
            issued = c_alice.post(
                f"/api/projects/{p1}/agent-tokens",
                json={"agentName": "Claude Code (gpu01)", "scopes": ["read", "write", "compile", "comment"], "ttlDays": 14},
            )
            assert issued.status_code == 200
            raw_token = issued.json()["token"]
            token_id = issued.json()["record"]["id"]
            assert raw_token.startswith("tb_agt_")
            headers = {"Authorization": f"Bearer {raw_token}"}

            # Cross-project access is strictly forbidden (403), and admin routes are blocked.
            assert client.get(f"/api/agent-api/v1/projects/{p2}/files", headers=headers).status_code == 403
            assert client.post(f"/api/mcp/{p2}", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=headers).status_code == 403
            assert client.get("/api/admin/users", headers=headers).status_code == 403

            # MCP initialize + tools/list work cleanly.
            init_res = client.post(
                f"/api/mcp/{p1}",
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                headers=headers,
            )
            assert init_res.status_code == 200
            assert init_res.json()["result"]["serverInfo"]["name"] == "TexBang"

            notif = client.post(
                f"/api/mcp/{p1}",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=headers,
            )
            assert notif.status_code == 202

            tools = client.post(
                f"/api/mcp/{p1}",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers=headers,
            ).json()["result"]["tools"]
            names = {t["name"] for t in tools}
            assert {
                "texbang_read_file",
                "texbang_edit_file",
                "texbang_list_comments",
                "texbang_reply_comment",
                "texbang_report_presence",
            }.issubset(names)

            # Agent reports custom presence via MCP tool.
            pres_res = client.post(
                f"/api/mcp/{p1}",
                json={
                    "jsonrpc": "2.0",
                    "id": 25,
                    "method": "tools/call",
                    "params": {
                        "name": "texbang_report_presence",
                        "arguments": {"path": "sections/intro.tex", "line": 42, "action": "drafting"},
                    },
                },
                headers=headers,
            )
            assert pres_res.status_code == 200
            assert pres_res.json()["result"]["isError"] is False
            pres_now = c_alice.get(f"/api/projects/{p1}/agent-presence").json()["agents"]
            assert pres_now[0]["path"] == "sections/intro.tex"
            assert pres_now[0]["line"] == 42
            assert pres_now[0]["action"] == "drafting"

            # Agent reads live main.tex and applies an exact-match edit via MCP.
            edit_res = client.post(
                f"/api/mcp/{p1}",
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "texbang_edit_file",
                        "arguments": {
                            "path": "main.tex",
                            "old_text": "\\begin{document}",
                            "new_text": "\\begin{document}\n\\section{Introduction}\nWritten via SSH MCP.",
                            "why": "Draft introduction section",
                            "compile": False,
                        },
                    },
                },
                headers=headers,
            )
            assert edit_res.status_code == 200
            assert edit_res.json()["result"]["isError"] is False

            # Live CRDT text immediately reflects the Agent's edit, and History attributes it to the Agent!
            live_text = c_alice.get(f"/api/projects/{p1}/file?path=main.tex").json()["text"]
            assert "Written via SSH MCP." in live_text
            versions = c_alice.get(f"/api/projects/{p1}/history?path=main.tex").json()["versions"]
            assert any(v["agent"] == "Claude Code (gpu01)" and v["who"] == "Claude Code (gpu01)" for v in versions)

            # Agent presence is visible to Alice.
            presence = c_alice.get(f"/api/projects/{p1}/agent-presence").json()["agents"]
            assert len(presence) == 1
            assert presence[0]["agentName"] == "Claude Code (gpu01)"
            assert presence[0]["path"] == "main.tex"

            # Agent replies to Alice's comment thread via MCP, marked with agent=True!
            reply_res = client.post(
                f"/api/mcp/{p1}",
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "texbang_reply_comment",
                        "arguments": {"thread_id": tid, "body": "Added the Introduction section."},
                    },
                },
                headers=headers,
            )
            assert reply_res.status_code == 200
            assert reply_res.json()["result"]["isError"] is False
            threads = c_alice.get(f"/api/projects/{p1}/comments").json()["threads"]
            assert threads[0]["messages"][1]["name"] == "Claude Code (gpu01)"
            assert threads[0]["messages"][1]["agent"] is True

            # Read-only Agent token cannot call write tools!
            ro_token = c_alice.post(
                f"/api/projects/{p1}/agent-tokens",
                json={"agentName": "ReadOnly Bot", "scopes": ["read"]},
            ).json()["token"]
            ro_headers = {"Authorization": f"Bearer {ro_token}"}
            assert client.get(f"/api/agent-api/v1/projects/{p1}/file?path=main.tex", headers=ro_headers).status_code == 200
            assert client.post(
                f"/api/agent-api/v1/projects/{p1}/edit",
                json={"path": "main.tex", "old_text": "Introduction", "new_text": "Nope"},
                headers=ro_headers,
            ).status_code == 403
            mcp_ro_edit = client.post(
                f"/api/mcp/{p1}",
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "texbang_edit_file",
                        "arguments": {"path": "main.tex", "old_text": "Introduction", "new_text": "Nope"},
                    },
                },
                headers=ro_headers,
            ).json()
            assert "error" in mcp_ro_edit

            # Revoking the token immediately cuts off access.
            assert c_alice.delete(f"/api/projects/{p1}/agent-tokens/{token_id}").status_code == 200
            assert client.get(f"/api/agent-api/v1/projects/{p1}/files", headers=headers).status_code == 401
        finally:
            _close_sessions(client)
