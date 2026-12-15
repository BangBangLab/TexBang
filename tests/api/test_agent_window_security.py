"""Path traversal and hostile identifier tests for multi-window agent and DSH slot routes."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nexttex.harness.config_store import persistent_dsh_web_dir, validate_slot_id
from nexttex.harness.pty_manager import validate_window_id
from server import main as server_main
from server.context import reset_context


HOSTILE_IDS = [
    "..",
    "../etc/passwd",
    "..%2f..%2fetc",
    "foo/bar",
    "foo\\bar",
    "slot\x00evil",
    "a" * 64,
    "bad space",
    "bad;cmd",
]


def test_slot_and_window_id_validators_reject_traversal_and_hostile_strings(tmp_path: Path) -> None:
    assert validate_slot_id("") == ""
    assert validate_slot_id("w_0123abcd") == "w_0123abcd"
    assert validate_window_id("w_0123abcd") == "w_0123abcd"

    for bad in HOSTILE_IDS:
        with pytest.raises(ValueError):
            validate_window_id(bad)
        with pytest.raises(ValueError):
            validate_slot_id(bad)
        with pytest.raises(ValueError):
            persistent_dsh_web_dir(auth_home=tmp_path / "ah", project_id="proj-1", slot_id=bad)


def test_agent_window_and_dsh_slot_routes_reject_path_escapes(tmp_path: Path) -> None:
    ctx = reset_context(tmp_path / "sec-state")
    try:
        admin = ctx.auth.bootstrap_admin("sec@lab.edu", "SecAdmin", "AdminPass123!")
        proj_dir = tmp_path / "sec-proj"
        proj_dir.mkdir()
        (proj_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
        reg = server_main.REGISTRY.add(proj_dir)
        pid = reg.id
        ctx.projects.register_project(pid, "sec-proj", proj_dir, owner_id=admin.id)

        with TestClient(server_main.app) as client:
            assert client.post(
                "/api/login", json={"email": "sec@lab.edu", "password": "AdminPass123!"}
            ).status_code == 200

            for bad in ("..%2Fetc", "bad;id", "a" * 50, "bad space"):
                # Window mutation routes reject hostile window_id with 400.
                assert client.patch(
                    f"/api/projects/{pid}/agent/windows/{bad}", json={"provider": "claude"}
                ).status_code in (400, 404)
                assert client.delete(
                    f"/api/projects/{pid}/agent/windows/{bad}"
                ).status_code in (400, 404)
                assert client.post(
                    f"/api/projects/{pid}/agent/windows/{bad}/restart"
                ).status_code in (400, 404)

                # Reorder rejects hostile ids inside the JSON array with 400.
                assert client.put(
                    f"/api/projects/{pid}/agent/windows/order", json={"order": [bad]}
                ).status_code == 400

                # DSH slot routes reject hostile or unregistered slot_ids (400/404).
                assert client.get(
                    f"/api/projects/{pid}/agent/dsh-web-slots/{bad}/status"
                ).status_code in (400, 404)
                assert client.post(
                    f"/api/projects/{pid}/agent/dsh-web-slots/{bad}/restart"
                ).status_code in (400, 404)
                assert client.get(
                    f"/api/projects/{pid}/agent/dsh-web-slots/{bad}/"
                ).status_code in (400, 404)

                # CLI WebSocket rejects hostile windowId query params with close 1008.
                with pytest.raises(WebSocketDisconnect):
                    with client.websocket_connect(
                        f"/api/projects/{pid}/agent/cli?provider=claude&windowId={bad}"
                    ) as ws:
                        ws.receive()

                # DSH slot WebSocket rejects hostile or unregistered slot_id with close 1008.
                with pytest.raises(WebSocketDisconnect):
                    with client.websocket_connect(
                        f"/api/projects/{pid}/agent/dsh-web-slots/{bad}/"
                    ) as ws:
                        ws.receive()

            # Unregistered valid-looking slot_id cannot bypass the 4-window cap.
            assert client.get(
                f"/api/projects/{pid}/agent/dsh-web-slots/unregistered_slot/status"
            ).status_code == 404
            assert client.get(
                f"/api/projects/{pid}/agent/dsh-web-slots/unregistered_slot/"
            ).status_code == 404
    finally:
        asyncio.run(server_main.AGENT_WINDOWS.shutdown())
        server_main.REGISTRY._write([])
        ctx.close()
        reset_context(None)
