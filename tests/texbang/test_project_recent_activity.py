"""Tests that project recent-use ordering updates only on edit or compile, never on open."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from nexttex.compile import CompileResult, Outcome
from nexttex.project import Project
from server import main as server_main
from server import runtime as rt
from server.context import reset_context


def _seed_two_projects(tmp_path: Path):
    """Create two projects A (newer) and B (older) owned by an active admin."""
    ctx = reset_context(tmp_path / "lab-state")
    admin = ctx.auth.bootstrap_admin("admin@bangbang.lab", "Lab Admin", "admin-pass-123")

    dir_a = tmp_path / "proj-a"
    dir_b = tmp_path / "proj-b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "main.tex").write_text("\\documentclass{article}\n\\begin{document}A\\end{document}\n", encoding="utf-8")
    (dir_b / "main.tex").write_text("\\documentclass{article}\n\\begin{document}B\\end{document}\n", encoding="utf-8")

    proj_a = Project.open(dir_a)
    proj_b = Project.open(dir_b)

    reg_path = tmp_path / "registry.json"
    reg_path.write_text(
        json.dumps(
            [
                {"path": str(proj_a.root), "name": "Project A", "last_opened": 2000.0},
                {"path": str(proj_b.root), "name": "Project B", "last_opened": 1000.0},
            ]
        ),
        encoding="utf-8",
    )
    ctx.projects.register_project(proj_a.id, "Project A", proj_a.root, owner_id=admin.id)
    ctx.projects.register_project(proj_b.id, "Project B", proj_b.root, owner_id=admin.id)
    return ctx, reg_path, proj_a, proj_b


@pytest.fixture
def two_projects_env(tmp_path: Path, monkeypatch):
    ctx, reg_path, proj_a, proj_b = _seed_two_projects(tmp_path)
    old_registry = rt.REGISTRY
    old_sessions = dict(rt.SESSIONS)
    rt.SESSIONS.clear()
    from nexttex.project import Registry

    monkeypatch.setattr(rt, "REGISTRY", Registry(reg_path))
    try:
        yield ctx, proj_a, proj_b
    finally:
        for s in list(rt.SESSIONS.values()):
            try:
                s.collab.close()
            except Exception:
                pass
        rt.SESSIONS.clear()
        rt.SESSIONS.update(old_sessions)
        monkeypatch.setattr(rt, "REGISTRY", old_registry)
        ctx.close()
        reset_context(tmp_path / "after-state")


def _list_order(client: TestClient) -> list[tuple[str, float]]:
    res = client.get("/api/projects")
    assert res.status_code == 200
    return [(p["id"], float(p["lastOpened"])) for p in res.json()["projects"]]


def test_opening_does_not_bump_recent_order_until_edit_or_compile(two_projects_env) -> None:
    _ctx, proj_a, proj_b = two_projects_env

    fake_ok = CompileResult(
        outcome=Outcome.OK,
        log=None,
        pdf=None,
        duration=0.01,
        scope="full",
        engine_pass="fast",
        engine="pdflatex",
        engine_version="test",
    )

    with TestClient(server_main.app) as client:
        login = client.post(
            "/api/login",
            json={"email": "admin@bangbang.lab", "password": "admin-pass-123"},
        )
        assert login.status_code == 200

        # Initially Project A (2000.0) ranks ahead of Project B (1000.0).
        initial = _list_order(client)
        assert [pid for pid, _ in initial] == [proj_a.id, proj_b.id]
        assert initial[1][1] == 1000.0

        # 1. Merely opening Project B must NOT change its timestamp or list order.
        opened = client.post(f"/api/projects/{proj_b.id}/open")
        assert opened.status_code == 200
        after_open = _list_order(client)
        assert [pid for pid, _ in after_open] == [proj_a.id, proj_b.id]
        assert after_open[1][1] == 1000.0

        # 2. A passive warmup compile triggered on open (`cause="open"`) must NOT bump it either.
        session_b = rt.session_for(proj_b.id)
        with patch.object(session_b.document_for(None).compiler, "build", new=AsyncMock(return_value=fake_ok)):
            warm = client.post(
                f"/api/projects/{proj_b.id}/compile",
                json={"cause": "open"},
            )
            assert warm.status_code == 200
        after_warm = _list_order(client)
        assert [pid for pid, _ in after_warm] == [proj_a.id, proj_b.id]
        assert after_warm[1][1] == 1000.0

        # 3. Editing a file in Project B DOES update its recent-use timestamp and promotes it.
        saved = client.put(
            f"/api/projects/{proj_b.id}/file",
            json={
                "path": "main.tex",
                "text": "\\documentclass{article}\n\\begin{document}B edited\\end{document}\n",
                "compile": False,
            },
        )
        assert saved.status_code == 200
        after_edit = _list_order(client)
        assert [pid for pid, _ in after_edit] == [proj_b.id, proj_a.id]
        assert after_edit[0][1] > 2000.0

        # 4. Explicitly compiling Project A (`cause="rebuild"`) updates Project A and promotes it above B.
        session_a = rt.session_for(proj_a.id)
        with patch.object(session_a.document_for(None).compiler, "build", new=AsyncMock(return_value=fake_ok)):
            rebuilt = client.post(
                f"/api/projects/{proj_a.id}/compile",
                json={"cause": "rebuild"},
            )
            assert rebuilt.status_code == 200
        after_compile = _list_order(client)
        assert [pid for pid, _ in after_compile] == [proj_a.id, proj_b.id]
        assert after_compile[0][1] >= after_edit[0][1]
