"""Tests for multi-user project ACL, lab member sharing, read-only WS, attribution, and per-user preferences."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from pycrdt import Doc, Text, create_sync_message, create_update_message
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nexttex import webbuild
from server import main as server_main
from server.context import reset_context


@pytest.fixture
def lab_multiuser(tmp_path: Path, monkeypatch):
    ctx = reset_context(tmp_path / "lab-state")
    managed_root = tmp_path / "managed-projects"
    managed_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed_root)

    admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "admin-pw-123")
    alice = ctx.auth.create_user("alice@lab.edu", "Alice", "alice-pw-123", role="member")
    bob = ctx.auth.create_user("bob@lab.edu", "Bob", "bob-pw-123", role="member")
    carol = ctx.auth.create_user("carol@lab.edu", "Carol", "carol-pw-123", role="member")
    dave = ctx.auth.create_user("dave@lab.edu", "Dave", "dave-pw-123", role="member")

    yield {
        "ctx": ctx,
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "dave": dave,
        "managed_root": managed_root,
    }

    server_main.SESSIONS.clear()
    server_main.REGISTRY._write([])
    ctx.close()
    reset_context(tmp_path / "lab-state-after")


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

    def put(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.put(url, headers=headers, **kw)

    def patch(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.patch(url, headers=headers, **kw)

    def delete(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.delete(url, headers=headers, **kw)

    def websocket_connect(self, url: str, **kw):
        headers = {**self._headers, **kw.pop("headers", {})}
        return self._client.websocket_connect(url, headers=headers, **kw)


def _close_sessions(client: TestClient) -> None:
    for pid, session in list(server_main.SESSIONS.items()):
        if session._loop is not None and not session._loop.is_closed():
            client.portal.call(server_main._close_session, pid, session)


def _login_as(client: TestClient, email: str, password: str) -> _UserSession:
    client.cookies.clear()
    r = client.post("/api/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    cookie = r.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return _UserSession(client, cookie)


def test_project_isolation_sharing_roles_and_same_title_creation(lab_multiuser, tmp_path: Path) -> None:
    alice = lab_multiuser["alice"]
    carol = lab_multiuser["carol"]

    with TestClient(server_main.app) as client:
        try:
            c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")
            c_bob = _login_as(client, "bob@lab.edu", "bob-pw-123")
            c_carol = _login_as(client, "carol@lab.edu", "carol-pw-123")
            c_dave = _login_as(client, "dave@lab.edu", "dave-pw-123")

            # Regular member cannot create project at arbitrary server path.
            denied_path = c_alice.post(
                "/api/projects/create", json={"name": "Escape", "path": str(tmp_path / "custom")}
            )
            assert denied_path.status_code == 403

            # Alice and Bob can both create managed projects with the same title without collision.
            p_alice = c_alice.post("/api/projects/create", json={"name": "ICML Paper"}).json()
            p_bob = c_bob.post("/api/projects/create", json={"name": "ICML Paper"}).json()
            assert p_alice["id"] != p_bob["id"]
            assert p_alice["myRole"] == "owner"

            # Each user only sees projects they belong to.
            assert [p["id"] for p in c_alice.get("/api/projects").json()["projects"]] == [p_alice["id"]]
            assert [p["id"] for p in c_bob.get("/api/projects").json()["projects"]] == [p_bob["id"]]
            assert c_dave.get("/api/projects").json()["projects"] == []

            # Non-member Dave cannot read or modify Alice's project.
            pid = p_alice["id"]
            assert c_dave.post(f"/api/projects/{pid}/open").status_code == 404
            assert c_dave.get(f"/api/projects/{pid}/tree").status_code == 404
            assert c_dave.put(f"/api/projects/{pid}/file", json={"path": "main.tex", "text": "hack"}).status_code == 404

            # Alice searches lab directory and shares with Bob (viewer) and Carol (editor).
            directory = c_alice.get("/api/lab/members?q=bob").json()["members"]
            assert any(m["email"] == "bob@lab.edu" for m in directory)

            add_bob = c_alice.post(
                f"/api/projects/{pid}/members", json={"email": "bob@lab.edu", "role": "viewer"}
            )
            assert add_bob.status_code == 200
            add_carol = c_alice.post(
                f"/api/projects/{pid}/members", json={"userId": carol.id, "role": "editor"}
            )
            assert add_carol.status_code == 200

            # Bob (viewer) can open and read, but cannot write or manage members.
            opened_bob = c_bob.post(f"/api/projects/{pid}/open")
            assert opened_bob.status_code == 200
            assert opened_bob.json()["myRole"] == "viewer"
            assert opened_bob.json()["canEdit"] is False
            assert c_bob.get(f"/api/projects/{pid}/file?path=main.tex").status_code == 200
            assert c_bob.put(
                f"/api/projects/{pid}/file", json={"path": "main.tex", "text": "viewer edit", "compile": False}
            ).status_code == 403
            assert c_bob.post(
                f"/api/projects/{pid}/members", json={"email": "dave@lab.edu", "role": "viewer"}
            ).status_code == 403

            # Carol (editor) can edit files, but cannot manage members or delete the project.
            opened_carol = c_carol.post(f"/api/projects/{pid}/open")
            assert opened_carol.status_code == 200
            assert opened_carol.json()["myRole"] == "editor"
            assert opened_carol.json()["canEdit"] is True
            edit_carol = c_carol.put(
                f"/api/projects/{pid}/file",
                json={"path": "main.tex", "text": "\\documentclass{article}\\begin{document}Carol\\end{document}", "compile": False},
            )
            assert edit_carol.status_code == 200
            assert c_carol.post(
                f"/api/projects/{pid}/members", json={"email": "dave@lab.edu", "role": "viewer"}
            ).status_code == 403
            assert c_carol.delete(f"/api/projects/{pid}").status_code == 403

            # Cannot remove or demote the last owner.
            assert c_alice.patch(f"/api/projects/{pid}/members/{alice.id}", json={"role": "editor"}).status_code == 409
            assert c_alice.post(f"/api/projects/{pid}/members/leave").status_code == 409

            # Bob can leave voluntarily and loses access immediately.
            assert c_bob.post(f"/api/projects/{pid}/members/leave").status_code == 200
            assert c_bob.get(f"/api/projects/{pid}/file?path=main.tex").status_code == 404

            # Alice promotes Carol to co-owner, then Alice can leave safely.
            assert c_alice.patch(f"/api/projects/{pid}/members/{carol.id}", json={"role": "owner"}).status_code == 200
            assert c_alice.post(f"/api/projects/{pid}/members/leave").status_code == 200
            assert c_alice.get(f"/api/projects/{pid}/file?path=main.tex").status_code == 404
            assert c_carol.get(f"/api/projects/{pid}/members").json()["canManage"] is True
        finally:
            _close_sessions(client)


def test_readonly_websocket_and_realtime_attribution(lab_multiuser) -> None:
    bob = lab_multiuser["bob"]
    carol = lab_multiuser["carol"]

    with TestClient(server_main.app) as client:
        try:
            c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")
            c_bob = _login_as(client, "bob@lab.edu", "bob-pw-123")
            c_carol = _login_as(client, "carol@lab.edu", "carol-pw-123")
            c_dave = _login_as(client, "dave@lab.edu", "dave-pw-123")

            pid = c_alice.post("/api/projects/create", json={"name": "Realtime Paper"}).json()["id"]
            c_alice.post(f"/api/projects/{pid}/members", json={"userId": bob.id, "role": "viewer"})
            c_alice.post(f"/api/projects/{pid}/members", json={"userId": carol.id, "role": "editor"})
            c_alice.post(f"/api/projects/{pid}/open")

            # Resolve file_id and read CRDT body on the portal thread so pycrdt stays single-threaded.
            async def _get_file_id() -> str | None:
                return server_main.SESSIONS[pid].collab.file_id_for("main.tex")

            file_id = client.portal.call(_get_file_id)
            assert file_id is not None

            async def _collab_text() -> str:
                return str(server_main.SESSIONS[pid].collab.body(file_id))

            original = client.portal.call(_collab_text)

            # Non-member Dave is rejected at WebSocket handshake.
            with pytest.raises(WebSocketDisconnect):
                with c_dave.websocket_connect(f"/api/projects/{pid}/sync/text/{file_id}"):
                    pass

            # Viewer Bob can connect and read sync step 1, but his SYNC_UPDATE is ignored by server!
            with c_bob.websocket_connect(f"/api/projects/{pid}/sync/text/{file_id}") as ws_bob:
                _initial = ws_bob.receive_bytes()
                evil_doc = Doc()
                evil_text = evil_doc.get("text", type=Text)
                evil_text += "VIEWER_MUTATION"
                ws_bob.send_bytes(create_update_message(evil_doc.get_update()))
                # Follow up with a benign step-1 sync so server processes previous frame before close.
                ws_bob.send_bytes(create_sync_message(Doc()))
                _reply = ws_bob.receive_bytes()

            after_bob = client.portal.call(_collab_text)
            assert "VIEWER_MUTATION" not in after_bob
            assert after_bob == original

            # Editor Carol sends an actual CRDT update and flushes: history attributes it to Carol!
            with c_carol.websocket_connect(f"/api/projects/{pid}/sync/text/{file_id}") as ws_carol:
                _initial = ws_carol.receive_bytes()
                edit_doc = Doc()
                edit_text = edit_doc.get("text", type=Text)
                edit_text += "% edited by carol\n"
                ws_carol.send_bytes(create_update_message(edit_doc.get_update()))
                ws_carol.send_bytes(create_sync_message(Doc()))
                _reply = ws_carol.receive_bytes()

            after_carol = client.portal.call(_collab_text)
            assert "% edited by carol" in after_carol
            assert c_carol.post(f"/api/projects/{pid}/flush").status_code == 200
            versions = c_alice.get(f"/api/projects/{pid}/history?path=main.tex").json()["versions"]
            assert any(v["who"] == "Carol" and v["peer"] == carol.id for v in versions)
        finally:
            _close_sessions(client)


def test_comments_attribution_and_per_user_preferences(lab_multiuser) -> None:
    alice = lab_multiuser["alice"]
    carol = lab_multiuser["carol"]

    with TestClient(server_main.app) as client:
        try:
            c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")
            c_carol = _login_as(client, "carol@lab.edu", "carol-pw-123")

            # Quick Input rules are completely isolated per lab user!
            rule_a = {
                "id": "rule-a",
                "name": "Alice Highlight",
                "shortcut": "",
                "command": "\\hl",
                "showInMenu": True,
                "prefix": {"enabled": True, "text": "\\hl{", "ownLine": False},
                "suffix": {"enabled": True, "text": "}", "ownLine": False},
            }
            assert c_alice.put("/api/quick-input", json=rule_a).status_code == 200
            assert len(c_alice.get("/api/quick-input").json()) == 1
            assert c_carol.get("/api/quick-input").json() == []

            # Create shared project & verify comment attribution and delete permissions.
            pid = c_alice.post("/api/projects/create", json={"name": "Comments Paper"}).json()["id"]
            c_alice.post(f"/api/projects/{pid}/members", json={"userId": carol.id, "role": "editor"})
            c_alice.post(f"/api/projects/{pid}/open")

            anchor = base64.b64encode(b"").decode("ascii")
            created = c_alice.post(
                f"/api/projects/{pid}/comments",
                json={
                    "path": "main.tex",
                    "start": anchor,
                    "end": anchor,
                    "quote": "\\documentclass",
                    "line": 1,
                    "body": "Please check the class options.",
                },
            )
            assert created.status_code == 200
            tid = created.json()["id"]

            assert c_carol.post(
                f"/api/projects/{pid}/comments/{tid}/reply",
                json={"body": "Looks good to me!"},
            ).status_code == 200

            alice_threads = c_alice.get(f"/api/projects/{pid}/comments").json()["threads"]
            assert len(alice_threads) == 1
            msgs = alice_threads[0]["messages"]
            assert msgs[0]["name"] == "Alice"
            assert msgs[0]["peer"] == alice.id
            assert msgs[1]["name"] == "Carol"
            assert msgs[1]["peer"] == carol.id

            # Carol (editor, not author) cannot delete Alice's thread, while Alice (owner/author) can.
            assert c_carol.delete(f"/api/projects/{pid}/comments/{tid}").status_code == 403
            assert c_carol.delete(f"/api/projects/{pid}/comments/{tid}?confirmed=true").status_code == 403
            assert c_alice.delete(f"/api/projects/{pid}/comments/{tid}").status_code == 409
            assert c_alice.delete(f"/api/projects/{pid}/comments/{tid}?confirmed=true").status_code == 200
        finally:
            _close_sessions(client)


def test_admin_and_member_can_upload_zip_into_managed_projects(lab_multiuser) -> None:
    import io
    import zipfile

    managed_root: Path = lab_multiuser["managed_root"]

    def make_zip(text: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("paper/main.tex", f"\\documentclass{{article}}\\begin{{document}}{text}\\end{{document}}\n")
            zf.writestr("paper/../escape.tex", "blocked")
        return buf.getvalue()

    with TestClient(server_main.app) as client:
        try:
            c_admin = _login_as(client, "admin@lab.edu", "admin-pw-123")
            c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")

            # Admin uploading a zip with empty path lands in managed_root without needing a server path.
            admin_res = c_admin.post(
                "/api/projects/arrive",
                data={"path": "", "source": ""},
                files={"file": ("admin-draft.zip", make_zip("AdminZip"), "application/zip")},
            )
            assert admin_res.status_code == 200, admin_res.text
            admin_proj = admin_res.json()
            assert admin_proj["way"] == "zip"
            assert admin_proj["name"] == "admin-draft"
            assert Path(admin_proj["root"]).resolve().is_relative_to(managed_root.resolve())
            assert "paper/../escape.tex" in admin_proj["skipped"]

            # Regular member uploading a zip with a plain custom title also lands in managed_root and is isolated.
            member_res = c_alice.post(
                "/api/projects/arrive",
                data={"path": "NeurIPS 2026 Draft", "source": ""},
                files={"file": ("submission.zip", make_zip("AliceZip"), "application/zip")},
            )
            assert member_res.status_code == 200, member_res.text
            member_proj = member_res.json()
            assert member_proj["way"] == "zip"
            assert member_proj["name"] == "NeurIPS 2026 Draft"
            assert Path(member_proj["root"]).resolve().is_relative_to(managed_root.resolve())

            # Alice can open her uploaded zip project and read main.tex, and cannot access admin's upload.
            assert c_alice.post(f"/api/projects/{member_proj['id']}/open").status_code == 200
            text = c_alice.get(f"/api/projects/{member_proj['id']}/file?path=main.tex").json()["text"]
            assert "AliceZip" in text
            assert c_alice.get(f"/api/projects/{admin_proj['id']}/file?path=main.tex").status_code == 404
        finally:
            _close_sessions(client)


def test_admin_cannot_view_or_access_other_users_projects(lab_multiuser, tmp_path: Path) -> None:
    admin = lab_multiuser["admin"]
    managed_root: Path = lab_multiuser["managed_root"]

    with TestClient(server_main.app) as client:
        try:
            c_admin = _login_as(client, "admin@lab.edu", "admin-pw-123")
            c_alice = _login_as(client, "alice@lab.edu", "alice-pw-123")

            # Alice creates a private project; Admin creates one of their own.
            alice_proj = c_alice.post("/api/projects/create", json={"name": "Alice Private"}).json()
            admin_proj = c_admin.post("/api/projects/create", json={"name": "Admin Own"}).json()
            alice_pid = alice_proj["id"]
            admin_pid = admin_proj["id"]

            # Alice opens her project so it has a live session.
            assert c_alice.post(f"/api/projects/{alice_pid}/open").status_code == 200

            # Admin's project list only shows Admin's own project, never Alice's.
            admin_list = c_admin.get("/api/projects").json()
            assert [p["id"] for p in admin_list["projects"]] == [admin_pid]
            assert alice_pid not in admin_list["open"]
            assert alice_pid not in admin_list["watched"]

            # Admin retains lab-level administrative endpoints.
            assert c_admin.get("/api/admin/users").status_code == 200
            assert c_admin.get("/api/admin/settings").status_code == 200

            # Admin cannot open, read, edit, share, relocate, install packages for, or delete Alice's project.
            assert c_admin.post(f"/api/projects/{alice_pid}/open").status_code == 404
            assert c_admin.get(f"/api/projects/{alice_pid}/tree").status_code == 404
            assert c_admin.get(f"/api/projects/{alice_pid}/file?path=main.tex").status_code == 404
            assert c_admin.get(f"/api/projects/{alice_pid}/members").status_code == 404
            assert c_admin.get(f"/api/projects/{alice_pid}/comments").status_code == 404
            assert c_admin.get(f"/api/projects/{alice_pid}/agent/conversations").status_code == 404
            assert c_admin.put(
                f"/api/projects/{alice_pid}/file",
                json={"path": "main.tex", "text": "tamper", "compile": False},
            ).status_code == 404
            assert c_admin.delete(f"/api/projects/{alice_pid}").status_code == 404
            assert c_admin.post(
                f"/api/projects/{alice_pid}/relocate",
                json={"path": str(tmp_path)},
            ).status_code == 404
            assert c_admin.post(
                f"/api/projects/{alice_pid}/tex/install",
                json={"package": "amsmath"},
            ).status_code == 404
            assert c_admin.post(
                f"/api/projects/{alice_pid}/scripts/install",
                json={"name": "numpy"},
            ).status_code == 404

            # Admin cannot connect to Alice's CRDT WebSocket.
            async def _alice_file_id() -> str | None:
                return server_main.SESSIONS[alice_pid].collab.file_id_for("main.tex")

            file_id = client.portal.call(_alice_file_id)
            assert file_id is not None
            with pytest.raises(WebSocketDisconnect):
                with c_admin.websocket_connect(f"/api/projects/{alice_pid}/sync/text/{file_id}"):
                    pass

            # Admin cannot hijack Alice's project folder, subdirectory, or managed_root via add/relocate.
            alice_root = Path(alice_proj["root"])
            assert c_admin.post("/api/projects", json={"path": str(alice_root)}).status_code == 409
            assert c_admin.post("/api/projects", json={"path": str(alice_root / "figures")}).status_code == 409
            assert c_admin.post("/api/projects", json={"path": str(managed_root)}).status_code == 409
            assert c_admin.post("/api/projects", json={"path": str(managed_root.parent)}).status_code == 409
            assert c_admin.post(
                f"/api/projects/{admin_pid}/relocate",
                json={"path": str(alice_root / "figures")},
            ).status_code == 409

            # When Alice explicitly shares her project with Admin as viewer, Admin sees it read-only.
            assert c_alice.post(
                f"/api/projects/{alice_pid}/members",
                json={"userId": admin.id, "role": "viewer"},
            ).status_code == 200
            admin_rows = {p["id"]: p for p in c_admin.get("/api/projects").json()["projects"]}
            assert set(admin_rows) == {admin_pid, alice_pid}
            assert admin_rows[alice_pid]["myRole"] == "viewer"

            opened = c_admin.post(f"/api/projects/{alice_pid}/open")
            assert opened.status_code == 200
            assert opened.json()["myRole"] == "viewer"
            assert opened.json()["canEdit"] is False
            assert c_admin.get(f"/api/projects/{alice_pid}/members").json()["canManage"] is False
            assert c_admin.put(
                f"/api/projects/{alice_pid}/file",
                json={"path": "main.tex", "text": "viewer tamper", "compile": False},
            ).status_code == 403
            assert c_admin.delete(f"/api/projects/{alice_pid}").status_code == 403
            assert c_admin.post(
                f"/api/projects/{alice_pid}/relocate",
                json={"path": str(tmp_path)},
            ).status_code == 403

            # Admin as viewer cannot mutate CRDT state over WebSocket.
            async def _alice_text() -> str:
                return str(server_main.SESSIONS[alice_pid].collab.body(file_id))

            before_ws = client.portal.call(_alice_text)
            with c_admin.websocket_connect(f"/api/projects/{alice_pid}/sync/text/{file_id}") as ws_admin:
                _initial = ws_admin.receive_bytes()
                evil_doc = Doc()
                evil_text = evil_doc.get("text", type=Text)
                evil_text += "ADMIN_VIEWER_MUTATION"
                ws_admin.send_bytes(create_update_message(evil_doc.get_update()))
                ws_admin.send_bytes(create_sync_message(Doc()))
                _reply = ws_admin.receive_bytes()
            assert client.portal.call(_alice_text) == before_ws

            # When Alice removes Admin, Admin loses visibility and access immediately.
            assert c_alice.delete(f"/api/projects/{alice_pid}/members/{admin.id}").status_code == 200
            assert [p["id"] for p in c_admin.get("/api/projects").json()["projects"]] == [admin_pid]
            assert c_admin.get(f"/api/projects/{alice_pid}/file?path=main.tex").status_code == 404
        finally:
            _close_sessions(client)
