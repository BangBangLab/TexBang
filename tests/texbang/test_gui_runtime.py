"""GUI launch and replay boundaries, with only throwaway user and project data."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nexttex import attachments, sandbox
from nexttex.harness import gui_exec, gui_messages, sandbox_exec
from nexttex.harness.gui_messages import GuiTranscript, read_prompt


@pytest.mark.parametrize(("provider", "mode", "hosted", "supported"), [
    ("agy", "account", True, True),
    ("agy", "api_key", True, False),
    ("codex", "account", False, True),
    ("codex", "account", True, False),
    ("codex", "api_key", True, True),
    ("claude", "api_key", True, True),
    ("claude", "account", False, False),
    ("claude", "account", True, False),
    ("dsh", "api_key", True, False),
    ("other", "api_key", False, False),
])
def test_gui_eligibility_is_enforced_before_startup(tmp_path, monkeypatch, provider, mode, hosted, supported):
    assert gui_exec.supports_gui(provider, mode, hosted=hosted) is supported
    if not supported:
        monkeypatch.setattr(gui_exec, "harness_binary", lambda _: pytest.fail("should reject before probing"))
        with pytest.raises(ValueError):
            gui_exec.build_project_gui_exec(
                provider, project_root=tmp_path / "paper", state_dir=tmp_path / "state",
                auth_mode=mode, auth_home=tmp_path / "member" if hosted else None,
            )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch):
    project, state, member = (tmp_path / name for name in ("paper", "state", "member"))
    for path in (project, state, member):
        path.mkdir()
    # Build the complete mount list and staging tree without executing any
    # binaries or depending on namespaces being enabled on the test host.
    status = sandbox.SandboxStatus(True, "strict", True, "/usr/bin/bwrap", "", "")
    monkeypatch.setattr(sandbox_exec, "_resolve_sandbox_policy", lambda *a, **kw: (True, status))
    monkeypatch.setattr(sandbox_exec, "_probe_userns_support", lambda _: True)
    monkeypatch.setattr(gui_exec, "harness_binary", lambda provider: f"/usr/bin/fake-{provider}")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "host-secret")
    return {"project_root": project, "state_dir": state, "auth_home": member}


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_gui_only_stages_the_current_key_in_a_private_home(provider, workspace):
    auth = workspace["auth_home"]
    for relative in (".codex/auth.json", ".claude/.credentials.json"):
        path = auth / relative
        path.parent.mkdir()
        path.write_text("account-only")
    prepared = gui_exec.build_project_gui_exec(
        provider, **workspace, auth_mode="api_key", api_key="only-this-key",
        base_url="https://local.invalid/v1/", model="my-model",
    )
    home = prepared.staging_home
    assert home is not None
    try:
        assert prepared.sandboxed and "--unshare-user" in prepared.argv
        assert "host-secret" not in prepared.env.values()
        assert all("only-this-key" not in arg and str(auth) not in arg for arg in prepared.argv)
        assert not any("--dangerously" in arg for arg in prepared.argv)
        assert str(workspace["state_dir"] / "attachments") in prepared.argv
        assert str(workspace["project_root"] / ".nexttex" / "attachments") in prepared.argv
        assert not (home / ".claude" / ".credentials.json").exists()
        if provider == "codex":
            assert prepared.argv[-3:] == ["app-server", "--listen", "stdio://"]
            assert "ANTHROPIC_API_KEY" not in prepared.env
            assert prepared.env["OPENAI_API_KEY"] == "only-this-key"
            assert json.loads((home / ".codex" / "auth.json").read_text()) == {
                "OPENAI_API_KEY": "only-this-key"
            }
            config = (home / ".codex" / "config.toml").read_text()
            assert "https://local.invalid/v1" in config and 'model = "my-model"' in config
        else:
            assert prepared.argv.count("stream-json") == 2
            assert "--include-partial-messages" in prepared.argv
            assert "--strict-mcp-config" in prepared.argv and "--setting-sources" in prepared.argv
            assert "my-model" in prepared.argv and "OPENAI_API_KEY" not in prepared.env
            assert prepared.env["ANTHROPIC_API_KEY"] == "only-this-key"
            assert prepared.env["ANTHROPIC_BASE_URL"] == "https://local.invalid/v1"
            assert not (home / ".codex" / "auth.json").exists()
    finally:
        prepared.cleanup()
    assert not home.exists()
    assert (auth / ".codex" / "auth.json").read_text() == "account-only"
    assert (auth / ".claude" / ".credentials.json").read_text() == "account-only"


def test_agy_windows_refresh_the_account_without_copying_sessions_or_overwriting_terminal_settings(workspace):
    directory = Path(".gemini/antigravity-cli")
    member = workspace["auth_home"] / directory
    member.mkdir(parents=True)
    token = "antigravity-oauth-token"
    (member / token).write_bytes(b"old")
    (member / "settings.json").write_text('{"toolPermission":"always-proceed"}')
    (member / "private-session").write_text("secret history")
    first = gui_exec.build_project_gui_exec("agy", **workspace, auth_mode="account", model="my-model")
    second = gui_exec.build_project_gui_exec("agy", **workspace, auth_mode="account")
    try:
        assert first.staging_home and second.staging_home and first.staging_home != second.staging_home
        assert first.argv[-2:] == ["acp", "--stdio"]
        assert "host-secret" not in first.env.values()
        assert str(workspace["auth_home"]) not in first.argv
        isolated = first.staging_home / directory
        assert (isolated / token).read_bytes() == b"old"
        config = json.loads((isolated / "settings.json").read_text())
        assert config["trustedWorkspaces"] == [str(workspace["project_root"].resolve())]
        assert config["model"] == "my-model" and "toolPermission" not in config
        assert not (isolated / "private-session").exists()
        (isolated / "private-session").write_text("new session")
        assert not (second.staging_home / directory / "private-session").exists()
        (isolated / token).write_bytes(b"new")
        (isolated / "settings.json").write_text("{}")
    finally:
        first.cleanup()
        second.cleanup()
    assert (member / token).read_bytes() == b"new"
    assert json.loads((member / "settings.json").read_text()) == {"toolPermission": "always-proceed"}
    assert (member / "private-session").read_text() == "secret history"


def test_read_prompt_uses_the_staged_image_and_document_companion_but_replays_only_names(tmp_path):
    project = tmp_path / "paper"
    state = tmp_path / "external-state"
    held = attachments.directory(state)
    held.mkdir(parents=True)
    for name, data in (
        ("plot.svg", b"svg"), ("plot.svg.png", b"converted image"),
        ("notes.pdf", b"pdf"), ("notes.pdf.txt", b"extracted text"), ("fig.jpg", b"jpeg"),
    ):
        (held / name).write_bytes(data)
    paths = [f".nexttex/attachments/{name}" for name in ("plot.svg", "notes.pdf", "fig.jpg")]
    event, prompt, images = read_prompt({"text": "review", "attachments": paths}, project, state)
    assert event == {"type": "user", "text": "review", "attachments": paths}
    assert prompt.endswith("review") and "notes.pdf.txt" in prompt and str(state) not in prompt
    assert [(im.mime_type, im.data) for im in images] == [
        ("image/png", b"converted image"), ("image/jpeg", b"jpeg"),
    ]
    assert images[0].path == str(project / ".nexttex" / "attachments" / "plot.svg.png")
    assert images[1].path == str(project / paths[-1])


@pytest.mark.parametrize("message", [
    {}, {"text": "  "}, {"text": ["bad"]}, {"text": "a\0b"},
    {"text": "x" * (gui_messages.MAX_PROMPT + 1)},
    {"attachments": "not a list"}, {"attachments": [None]}, {"attachments": ["main.tex"]},
    {"attachments": [".nexttex/attachments/test.pdf"] * (attachments.MOST + 1)},
    {"attachments": [".nexttex/attachments/../secret.png"]},
    {"attachments": [".nexttex/attachments/..\\secret.png"]},
    {"attachments": [".nexttex/attachments/secret\n.png"]},
    {"attachments": [".nexttex/attachments/test.exe"]},
])
def test_prompt_rejects_invalid_input(tmp_path, message):
    with pytest.raises(ValueError):
        read_prompt(message, tmp_path, tmp_path / ".nexttex")


def test_image_limit_and_symlinked_uploads(tmp_path, monkeypatch):
    state = tmp_path / ".nexttex"
    held = attachments.directory(state)
    held.mkdir(parents=True)
    image = held / "image.png"
    image.write_bytes(b"image")
    path = ".nexttex/attachments/image.png"
    with pytest.raises(ValueError):
        read_prompt({"attachments": [path] * (attachments.MOST_PICTURES + 1)}, tmp_path, state)
    monkeypatch.setattr(attachments, "LIMIT", 4)
    with pytest.raises(ValueError):
        read_prompt({"attachments": [path]}, tmp_path, state)
    outside = tmp_path / "private.png"
    outside.write_bytes(b"key")
    image.unlink()
    image.symlink_to(outside)
    with pytest.raises(ValueError):
        read_prompt({"attachments": [path]}, tmp_path, state)


def test_replay_coalesces_deltas_without_counting_a_header_for_each_token(monkeypatch):
    transcript = GuiTranscript()
    text = "图" * 80
    combined = {"type": "text", "text": text}
    limit = len(json.dumps(combined, ensure_ascii=False).encode())
    monkeypatch.setattr(gui_messages, "REPLAY_BYTES", limit)
    for token in text:
        transcript.append({"type": "text", "text": token})
    assert transcript.replay() == [combined]
    assert transcript.size <= limit


def test_replay_bounds_and_pending_decisions_are_independent(monkeypatch):
    transcript = GuiTranscript()
    monkeypatch.setattr(gui_messages, "MAX_EVENTS", 2)
    monkeypatch.setattr(gui_messages, "REPLAY_BYTES", 150)
    permission = {"type": "permission", "id": "a"}
    question = {"type": "question", "id": "b"}
    commands = [{"name": "review", "description": "Review"}]
    transcript.append({"type": "commands", "commands": commands})
    for event in ({"type": "ready"}, {"type": "models"}, {"type": "session"}, {"type": "started"}):
        transcript.append(event)
    assert not transcript.replay() and transcript.commands == commands
    transcript.append(permission)
    transcript.append(question)
    for i in range(4):
        transcript.append({"type": "user", "text": str(i)})
    assert transcript.replay() == [
        {"type": "user", "text": "2"}, {"type": "user", "text": "3"}, permission, question,
    ]
    transcript.append({"type": "answered", "id": "a"})
    transcript.append({"type": "tool", "output": "图" * 80})
    assert transcript.size <= 150 and transcript.replay() == [question]
    done = {"type": "done", "status": "completed"}
    transcript.append(done)
    assert transcript.replay() == [done]
