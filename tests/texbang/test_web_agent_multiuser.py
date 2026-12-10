"""Milestone 7 tests: multi-user Web Agent conversations, layered LLM credentials, permissions, and SSH exec."""

from __future__ import annotations

import asyncio
from pathlib import Path
import time

import pytest
from starlette.testclient import TestClient

from nexttex import webbuild
from nexttex.openai_agent import GATED_TOOLS, OpenAIAgent
from server import main as server_main
from server.context import get_context, reset_context
from texbang.web_agent_manager import WebAgentError


@pytest.fixture
def lab_app(tmp_path: Path, monkeypatch):
    state_dir = tmp_path / "lab-web-agent"
    ctx = reset_context(state_dir)
    managed_root = tmp_path / "managed-projects"
    managed_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(webbuild, "managed_root", lambda: managed_root)
    yield server_main, state_dir
    for pid, session in list(server_main.SESSIONS.items()):
        server_main.SESSIONS.pop(pid, None)
        try:
            session.collab.close()
        except Exception:
            pass
    server_main.REGISTRY._write([])
    ctx.close()
    reset_context(tmp_path / "lab-web-agent-after")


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


def _login_as(client: TestClient, email: str, password: str) -> _UserSession:
    client.cookies.clear()
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    cookie = res.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return _UserSession(client, cookie)


def _register_and_login(
    client: TestClient,
    admin_session: _UserSession,
    email: str,
    name: str,
    password: str = "Passw0rd123!",
) -> tuple[_UserSession, str]:
    inv = admin_session.post(
        "/api/admin/invites",
        json={"email": email, "role": "member", "sendEmail": False},
    )
    assert inv.status_code == 200, inv.text
    token = inv.json()["invitePath"].split("token=")[1]
    client.cookies.clear()
    reg = client.post(
        "/api/register",
        json={"token": token, "displayName": name, "password": password},
    )
    assert reg.status_code == 200, reg.text
    cookie = reg.cookies.get(server_main.COOKIE)
    assert cookie
    client.cookies.clear()
    return _UserSession(client, cookie), reg.json()["user"]["id"]


def _close_all_sessions(client: TestClient, server_main) -> None:
    for pid, sess in list(server_main.SESSIONS.items()):
        client.portal.call(server_main._close_session, pid, sess)


def test_layered_llm_config_isolation_and_secret_redaction(lab_app):
    """Lab gateway -> personal user override -> clear; raw keys never leak and never bleed across users."""
    server_main, _state_dir = lab_app
    ctx = get_context()
    ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    with TestClient(server_main.app) as client:
        admin_c = _login_as(client, "admin@lab.edu", "AdminPass123!")
        alice_c, _alice_id = _register_and_login(client, admin_c, "alice@lab.edu", "Alice")
        bob_c, _bob_id = _register_and_login(client, admin_c, "bob@lab.edu", "Bob")

        try:
            # 1. Admin configures lab-wide LLM gateway.
            upd = admin_c.put(
                "/api/admin/settings",
                json={
                    "llmGateway": {
                        "provider": "openai",
                        "baseUrl": "https://gateway.lab.internal/v1",
                        "model": "gpt-4o-mini",
                        "apiKey": "sk-lab-secret-9999",
                    }
                },
            )
            assert upd.status_code == 200, upd.text
            assert "sk-lab-secret-9999" not in upd.text

            # Both Alice and Bob inherit the lab gateway without ever seeing the raw key.
            a_llm = alice_c.get("/api/auth/llm")
            assert a_llm.status_code == 200
            a_data = a_llm.json()
            assert a_data["hasPersonalOverride"] is False
            assert a_data["effective"]["source"] == "lab"
            assert a_data["effective"]["model"] == "gpt-4o-mini"
            assert a_data["effective"]["hasApiKey"] is True
            assert a_data["effective"]["keyTail"] == "9999"
            assert "sk-lab-secret-9999" not in a_llm.text

            # /api/agent/status reflects the lab gateway for members.
            st = alice_c.get("/api/agent/status")
            assert st.status_code == 200
            assert st.json()["provider"] == "openai"
            assert st.json()["ready"] is True
            assert st.json()["source"] == "lab"

            # 2. Alice sets a personal API override.
            put_a = alice_c.put(
                "/api/auth/llm",
                json={
                    "baseUrl": "https://api.openai.com/v1",
                    "model": "gpt-4o",
                    "apiKey": "sk-alice-personal-1234",
                },
            )
            assert put_a.status_code == 200, put_a.text
            assert "sk-alice-personal-1234" not in put_a.text
            assert put_a.json()["hasPersonalOverride"] is True
            assert put_a.json()["effective"]["source"] == "personal"
            assert put_a.json()["effective"]["model"] == "gpt-4o"
            assert put_a.json()["personal"]["keyTail"] == "1234"

            # Bob is completely unaffected and still uses the lab gateway.
            b_llm = bob_c.get("/api/auth/llm")
            assert b_llm.status_code == 200
            assert b_llm.json()["hasPersonalOverride"] is False
            assert b_llm.json()["effective"]["source"] == "lab"
            assert b_llm.json()["effective"]["model"] == "gpt-4o-mini"
            assert "1234" not in b_llm.text

            # 3. Alice deletes personal override and reverts cleanly to lab gateway.
            del_a = alice_c.delete("/api/auth/llm")
            assert del_a.status_code == 200
            assert del_a.json()["hasPersonalOverride"] is False
            assert del_a.json()["effective"]["source"] == "lab"
        finally:
            _close_all_sessions(client, server_main)


def test_openai_agent_turn_credentials_cleared_after_turn(tmp_path: Path):
    """Per-turn personal API key is used during the turn and scrubbed immediately afterwards."""
    root = tmp_path / "proj"
    state = tmp_path / "state"
    root.mkdir()
    state.mkdir()

    seen_auth: list[tuple[str, str, str]] = []

    class StubOpenAIAgent(OpenAIAgent):
        def _request(self, messages):
            api_key, base_url, model = self._effective_credentials()
            seen_auth.append((api_key, base_url, model))
            yield {"delta": {"content": "Done."}}

    async def scenario():
        agent = StubOpenAIAgent(
            root,
            state,
            api_key="sk-lab-default",
            base_url="https://lab.example/v1",
            model="lab-model",
        )
        # User A applies personal override for one turn.
        agent.set_turn_credentials(
            api_key="sk-alice-only",
            base_url="https://personal.example/v1",
            model="alice-model",
        )
        await agent.ask("Hi from Alice")
        assert agent._turn is not None
        await agent._turn

        # Immediately after turn, personal override must be scrubbed.
        assert agent._turn_api_key is None
        assert agent._turn_base_url is None
        assert agent._turn_model is None

        # User B asks without personal override -> must use lab default, never Alice's key.
        await agent.ask("Hi from Bob")
        assert agent._turn is not None
        await agent._turn

    asyncio.run(scenario())
    assert seen_auth == [
        ("sk-alice-only", "https://personal.example/v1", "alice-model"),
        ("sk-lab-default", "https://lab.example/v1", "lab-model"),
    ]


def test_shared_vs_private_conversations_and_permission_enforcement(lab_app, monkeypatch):
    """Private threads stay invisible to peers, attribution records askedBy, and permission cards enforce initiator/owner."""
    server_main, _state_dir = lab_app
    monkeypatch.setenv("NEXTTEX_SCRIPTED_AGENT", "1")
    ctx = get_context()
    ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    with TestClient(server_main.app) as client:
        admin_c = _login_as(client, "admin@lab.edu", "AdminPass123!")
        owner_c, owner_id = _register_and_login(client, admin_c, "owner@lab.edu", "Owner One")
        editor_c, editor_id = _register_and_login(client, admin_c, "editor@lab.edu", "Editor Two")
        viewer_c, viewer_id = _register_and_login(client, admin_c, "viewer@lab.edu", "Viewer Three")

        try:
            created = owner_c.post("/api/projects/create", json={"name": "MultiAgentPaper", "template": "blank"})
            assert created.status_code == 200, created.text
            pid = created.json()["id"]

            # Share with Editor Two and Viewer Three.
            assert owner_c.post(f"/api/projects/{pid}/members", json={"userId": editor_id, "role": "editor"}).status_code == 200
            assert owner_c.post(f"/api/projects/{pid}/members", json={"userId": viewer_id, "role": "viewer"}).status_code == 200

            # Listing conversations auto-seeds the default shared conversation.
            convs0 = owner_c.get(f"/api/projects/{pid}/agent/conversations")
            assert convs0.status_code == 200
            shared_default_id = convs0.json()["conversations"][0]["id"]

            # Editor creates a private thread.
            priv = editor_c.post(
                f"/api/projects/{pid}/agent/conversations",
                json={"title": "Editor Private Draft", "visibility": "private", "activate": True},
            )
            assert priv.status_code == 200, priv.text
            priv_id = priv.json()["conversation"]["id"]

            # Editor sees both shared and private; owner and viewer see ONLY shared.
            e_list = editor_c.get(f"/api/projects/{pid}/agent/conversations").json()["conversations"]
            o_list = owner_c.get(f"/api/projects/{pid}/agent/conversations").json()["conversations"]
            v_list = viewer_c.get(f"/api/projects/{pid}/agent/conversations").json()["conversations"]
            assert any(c["id"] == priv_id for c in e_list)
            assert not any(c["id"] == priv_id for c in o_list)
            assert not any(c["id"] == priv_id for c in v_list)

            # Owner cannot peek at, activate, patch, or delete Editor's private thread.
            assert owner_c.get(f"/api/projects/{pid}/agent/transcript?convId={priv_id}").status_code == 404
            assert owner_c.post(f"/api/projects/{pid}/agent/conversations/{priv_id}/activate").status_code == 404
            assert owner_c.patch(f"/api/projects/{pid}/agent/conversations/{priv_id}", json={"title": "Stolen"}).status_code == 404
            assert owner_c.delete(f"/api/projects/{pid}/agent/conversations/{priv_id}").status_code == 404

            # Viewer cannot create conversations or ask the agent.
            assert viewer_c.post(
                f"/api/projects/{pid}/agent/conversations",
                json={"title": "Nope", "visibility": "shared"},
            ).status_code == 403
            assert viewer_c.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "Hello"}).status_code == 403

            # Owner asks a question in the shared conversation -> transcript stamps askedBy="Owner One".
            ask_shared = owner_c.post(
                f"/api/projects/{pid}/agent/ask",
                json={"prompt": "Check abstract clarity", "conversationId": shared_default_id},
            )
            assert ask_shared.status_code == 200, ask_shared.text
            # Wait briefly for ScriptedAgent turn to finish.
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                tr = owner_c.get(f"/api/projects/{pid}/agent/transcript?convId={shared_default_id}").json()
                if not tr["busy"] and any(it.get("kind") == "user" for it in tr["items"]):
                    break
                time.sleep(0.05)
            shared_items = owner_c.get(f"/api/projects/{pid}/agent/transcript?convId={shared_default_id}").json()["items"]
            user_rows = [it for it in shared_items if it.get("kind") == "user"]
            assert user_rows and user_rows[-1]["text"] == "Check abstract clarity"
            assert user_rows[-1].get("askedBy") == "Owner One"

            # Editor asks a question in the private thread -> does NOT pollute shared transcript.
            ask_priv = editor_c.post(
                f"/api/projects/{pid}/agent/ask",
                json={"prompt": "Secret private question", "conversationId": priv_id},
            )
            assert ask_priv.status_code == 200, ask_priv.text
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                tr = editor_c.get(f"/api/projects/{pid}/agent/transcript?convId={priv_id}").json()
                if not tr["busy"] and any(it.get("kind") == "user" for it in tr["items"]):
                    break
                time.sleep(0.05)
            priv_items = editor_c.get(f"/api/projects/{pid}/agent/transcript?convId={priv_id}").json()["items"]
            assert any(it.get("text") == "Secret private question" for it in priv_items)
            shared_after = owner_c.get(f"/api/projects/{pid}/agent/transcript?convId={shared_default_id}").json()["items"]
            assert not any("Secret private question" in str(it) for it in shared_after)

            # Permission card authorization checks:
            session = server_main.SESSIONS[pid]
            # Case A: private conversation turn initiated by Editor Two -> Owner One is blocked (403), Viewer is blocked (403), Editor Two is allowed.
            session.agent_runtimes.set_turn_meta(
                priv_id,
                {
                    "userId": editor_id,
                    "userName": "Editor Two",
                    "conversationId": priv_id,
                    "visibility": "private",
                    "privateFor": editor_id,
                },
            )
            assert viewer_c.post(
                f"/api/projects/{pid}/agent/permission",
                json={"id": "req-1", "decision": "allow", "conversationId": priv_id},
            ).status_code == 403
            assert owner_c.post(
                f"/api/projects/{pid}/agent/permission",
                json={"id": "req-1", "decision": "allow", "conversationId": priv_id},
            ).status_code == 403
            assert editor_c.post(
                f"/api/projects/{pid}/agent/permission",
                json={"id": "req-1", "decision": "allow", "conversationId": priv_id},
            ).status_code == 200
            session.agent_runtimes.set_turn_meta(priv_id, None)

            # Case B: shared conversation turn initiated by Owner One -> another Editor is blocked (403), Owner is allowed.
            session.agent_runtimes.set_turn_meta(
                shared_default_id,
                {
                    "userId": owner_id,
                    "userName": "Owner One",
                    "conversationId": shared_default_id,
                    "visibility": "shared",
                    "privateFor": "",
                },
            )
            assert editor_c.post(
                f"/api/projects/{pid}/agent/permission",
                json={"id": "req-2", "decision": "allow", "conversationId": shared_default_id},
            ).status_code == 403
            assert owner_c.post(
                f"/api/projects/{pid}/agent/permission",
                json={"id": "req-2", "decision": "allow", "conversationId": shared_default_id},
            ).status_code == 200
            session.agent_runtimes.set_turn_meta(shared_default_id, None)

            # Primary shared conversation cannot be deleted; secondary private one can be deleted by creator.
            assert owner_c.delete(f"/api/projects/{pid}/agent/conversations/{shared_default_id}").status_code == 409
            assert editor_c.delete(f"/api/projects/{pid}/agent/conversations/{priv_id}").status_code == 200
        finally:
            _close_all_sessions(client, server_main)


def test_remote_ssh_exec_opt_in_and_tool_gating(lab_app, tmp_path: Path):
    """Remote SSH tool is strictly opt-in via allow_remote_exec and gated by PermissionGate."""
    server_main, _state_dir = lab_app
    ctx = get_context()
    admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    proj_root = tmp_path / "ssh_paper"
    proj_root.mkdir()
    proj = ctx.projects.register_project(
        project_id="proj_ssh_1",
        name="SSH Paper",
        root_path=str(proj_root),
        owner_id=admin.id,
        source_kind="ssh",
    )
    key = ctx.ssh.generate_key(admin.id, "gpu-key")
    host = ctx.ssh.create_host(
        admin.id,
        alias="lab-gpu",
        hostname="10.0.0.5",
        username="researcher",
        key_id=key.id,
    )
    ctx.ssh.bind_project(proj.id, admin.id, host.id, "/home/researcher/paper", allow_remote_exec=False)

    # Disabled by default -> status says allowed=False, run_remote_ssh_command refuses 403.
    st0 = ctx.web_agent.remote_exec_status(proj.id)
    assert st0["bound"] is True
    assert st0["allowed"] is False

    try:
        ctx.web_agent.run_remote_ssh_command(proj.id, "echo hi")
        assert False, "Expected WebAgentError when allow_remote_exec is False"
    except WebAgentError as exc:
        assert exc.status == 403

    agent = OpenAIAgent(
        proj_root,
        tmp_path / "state",
        api_key="sk-test",
        run_remote=lambda cmd: ctx.web_agent.run_remote_ssh_command(proj.id, cmd),
        remote_allowed=lambda: bool(ctx.web_agent.remote_exec_status(proj.id).get("allowed")),
    )
    assert "run_remote_command" not in [t["function"]["name"] for t in agent._active_tools()]

    # Owner opts in -> tool appears and is strictly gated in GATED_TOOLS.
    ctx.ssh.set_allow_remote_exec(proj.id, True)
    st1 = ctx.web_agent.remote_exec_status(proj.id)
    assert st1["allowed"] is True
    assert "run_remote_command" in [t["function"]["name"] for t in agent._active_tools()]
    assert "run_remote_command" in GATED_TOOLS
    card = agent.describe("run_remote_command", {"command": "python train.py"})
    assert "remote SSH" in card["headline"]
    assert "python train.py" in card["detail"]


def test_concurrent_private_conversations_and_provider_isolation(lab_app, monkeypatch):
    """Two users run concurrent private turns with different providers without blocking or hijacking each other."""
    server_main, _state_dir = lab_app
    monkeypatch.delenv("NEXTTEX_SCRIPTED_AGENT", raising=False)
    monkeypatch.setattr(server_main.SETTINGS, "provider", "claude")

    ctx = get_context()
    ctx.auth.bootstrap_admin("admin@lab.edu", "Lab Admin", "AdminPass123!")

    created_agents: list[dict] = []

    class FakeIsolatedAgent:
        def __init__(self, provider: str, model: str | None = None, api_key: str = "", base_url: str = ""):
            self.provider = provider
            self.model = model or ""
            self.api_key = api_key
            self.base_url = base_url
            self._turn_creds: tuple[str, str, str] | None = None
            self._queue: asyncio.Queue = asyncio.Queue()
            self._busy = False
            self._task: asyncio.Task | None = None
            self.pending_cards: list[dict] = []
            self.usage: dict = {"turns": 0}
            self.mode = "ask"
            self.auto = False
            self.idle_seconds = 0.0
            self.conversation_record = lambda: None
            self.gate_release = asyncio.Event()
            self.started = asyncio.Event()

        @property
        def busy(self) -> bool:
            return self._busy

        def set_turn_credentials(self, *, api_key: str = "", base_url: str = "", model: str = "") -> None:
            self._turn_creds = (api_key, base_url, model)

        def conversation_state(self) -> dict:
            return {"provider": self.provider}

        async def restore_conversation(self, state: dict) -> bool:
            return True

        async def events(self):
            while True:
                item = await self._queue.get()
                if item is None:
                    return
                yield item

        async def ask(self, prompt: str, *, context: str = "") -> None:
            if self._busy:
                raise RuntimeError("a turn is already running")
            self._busy = True

            async def _run():
                try:
                    await self._queue.put({"type": "turn_start", "text": prompt})
                    self.started.set()
                    await self.gate_release.wait()
                    await self._queue.put({"type": "text", "text": f"[{self.provider}] reply to: {prompt}"})
                    await self._queue.put({"type": "done", "subtype": "success"})
                finally:
                    self._busy = False

            self._task = asyncio.create_task(_run())

        async def interrupt(self) -> None:
            self.gate_release.set()

        async def disconnect(self) -> None:
            self.gate_release.set()
            await self._queue.put(None)

    from server.session import ProjectSession

    def fake_build_agent(self, *, provider: str, model=None, api_key: str = "", base_url: str = ""):
        ag = FakeIsolatedAgent(provider, model=model, api_key=api_key, base_url=base_url)
        created_agents.append({"provider": provider, "agent": ag})
        return ag

    monkeypatch.setattr(ProjectSession, "_build_agent", fake_build_agent)

    with TestClient(server_main.app) as client:
        admin_c = _login_as(client, "admin@lab.edu", "AdminPass123!")
        alice_c, _alice_id = _register_and_login(client, admin_c, "alice@lab.edu", "Alice")
        bob_c, bob_id = _register_and_login(client, admin_c, "bob@lab.edu", "Bob")

        try:
            # Alice sets a personal OpenAI override; Bob stays on default Claude.
            assert alice_c.put(
                "/api/auth/llm",
                json={"baseUrl": "https://api.openai.com/v1", "model": "gpt-4o", "apiKey": "sk-alice-key-9999"},
            ).status_code == 200

            pid = alice_c.post("/api/projects/create", json={"name": "ConcurrentPaper", "template": "blank"}).json()["id"]
            assert alice_c.post(f"/api/projects/{pid}/members", json={"userId": bob_id, "role": "editor"}).status_code == 200
            assert alice_c.post(f"/api/projects/{pid}/open").status_code == 200

            conv_a = alice_c.post(
                f"/api/projects/{pid}/agent/conversations",
                json={"title": "Alice OpenAI Private", "visibility": "private", "activate": True},
            ).json()["conversation"]["id"]
            conv_b = bob_c.post(
                f"/api/projects/{pid}/agent/conversations",
                json={"title": "Bob Claude Private", "visibility": "private", "activate": True},
            ).json()["conversation"]["id"]

            # Alice starts a turn -> stays running until released.
            r_a = alice_c.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "Alice prompt", "conversationId": conv_a})
            assert r_a.status_code == 200, r_a.text

            # While Alice's turn is STILL running, Bob starts his own turn concurrently (NO 409!).
            r_b = bob_c.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "Bob prompt", "conversationId": conv_b})
            assert r_b.status_code == 200, r_b.text

            session = server_main.SESSIONS[pid]
            rt_a = session.agent_runtimes.runtime_for(conv_a)
            rt_b = session.agent_runtimes.runtime_for(conv_b)
            assert rt_a is not None and rt_b is not None
            assert rt_a.agent is not rt_b.agent
            assert rt_a.provider == "openai"
            assert rt_b.provider == "claude"
            # Project session's default provider was NEVER hijacked by Alice's personal override!
            assert session.provider == "claude"
            assert rt_a.agent._turn_creds == ("sk-alice-key-9999", "https://api.openai.com/v1", "gpt-4o")
            assert rt_b.agent._turn_creds is None

            # Release both concurrent turns and confirm isolated transcripts.
            async def _release_both():
                await rt_a.agent.started.wait()
                await rt_b.agent.started.wait()
                rt_a.agent.gate_release.set()
                rt_b.agent.gate_release.set()
                if rt_a.agent._task:
                    await rt_a.agent._task
                if rt_b.agent._task:
                    await rt_b.agent._task

            client.portal.call(_release_both)
            time.sleep(0.1)

            a_items = alice_c.get(f"/api/projects/{pid}/agent/transcript?convId={conv_a}").json()["items"]
            b_items = bob_c.get(f"/api/projects/{pid}/agent/transcript?convId={conv_b}").json()["items"]
            assert any("[openai] reply to: Alice prompt" in str(it) for it in a_items)
            assert not any("Bob prompt" in str(it) for it in a_items)
            assert any("[claude] reply to: Bob prompt" in str(it) for it in b_items)
            assert not any("Alice prompt" in str(it) for it in b_items)
        finally:
            _close_all_sessions(client, server_main)
