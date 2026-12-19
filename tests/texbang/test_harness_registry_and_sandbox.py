"""Tests for external CLI harness registry, Mihomo proxy routing, hardened bwrap sandbox, and PTY auth."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from nexttex import sandbox
from nexttex.harness import pty_auth, registry, sandbox_exec


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _require_bwrap() -> None:
    st = sandbox.probe_sandbox(force_refresh=True, mode="strict")
    if not st.available:
        pytest.skip(f"bubblewrap unavailable: {st.reason}")


def test_harness_order_capabilities_and_proxy_routing(monkeypatch, tmp_path: Path):
    assert registry.CLI_HARNESSES == ("codex", "agy", "claude", "dsh")
    assert registry.ALL_PROVIDERS == ("codex", "agy", "claude", "dsh", "none")

    assert registry.HARNESS_SPECS["codex"].supports_account is True
    assert registry.HARNESS_SPECS["codex"].supports_api_key is True
    assert registry.HARNESS_SPECS["agy"].supports_account is True
    assert registry.HARNESS_SPECS["agy"].supports_api_key is False
    assert registry.HARNESS_SPECS["claude"].supports_account is True
    assert registry.HARNESS_SPECS["claude"].supports_api_key is True
    assert registry.HARNESS_SPECS["dsh"].supports_account is False
    assert registry.HARNESS_SPECS["dsh"].supports_api_key is True

    # Proxy applies to codex/agy/claude by default, and is scrubbed for dsh.
    monkeypatch.setenv("TEXBANG_HARNESS_PROXY", "http://127.0.0.1:17891")
    monkeypatch.delenv("TEXBANG_HARNESS_PROXY_PROVIDERS", raising=False)
    for hid in ("codex", "agy", "claude"):
        penv = registry.harness_proxy_env(hid)
        assert penv["http_proxy"] == "http://127.0.0.1:17891"
        assert penv["HTTPS_PROXY"] == "http://127.0.0.1:17891"
        assert "127.0.0.1" in penv["no_proxy"]

    assert registry.harness_proxy_env("dsh") == {}
    scrubbed = registry.apply_proxy_env(
        {"http_proxy": "http://127.0.0.1:17891", "HTTPS_PROXY": "http://127.0.0.1:17891", "KEEP": "1"},
        "dsh",
    )
    assert "http_proxy" not in scrubbed
    assert "HTTPS_PROXY" not in scrubbed
    assert scrubbed["KEEP"] == "1"

    # Explicit override can opt dsh in or disable codex.
    monkeypatch.setenv("TEXBANG_HARNESS_PROXY_PROVIDERS", "agy,dsh")
    assert registry.uses_harness_proxy("dsh") is True
    assert registry.uses_harness_proxy("codex") is False

    # Probe-only detection: missing binary -> installed=False, fake binary -> version detected.
    monkeypatch.setenv("NEXTTEX_DSH_BINARY", str(tmp_path / "does-not-exist"))
    st_missing = registry.probe_harness("dsh")
    assert st_missing.installed is False
    assert st_missing.account_logged_in is False

    fake_dsh = _write_executable(tmp_path / "fake-dsh", "#!/bin/sh\necho 'dsh 0.2.2-rc.5'\n")
    monkeypatch.setenv("NEXTTEX_DSH_BINARY", str(fake_dsh))
    st_found = registry.probe_harness("dsh")
    assert st_found.installed is True
    assert st_found.version == "0.2.2-rc.5"


def test_resolve_real_binary_unwraps_agy_wrapper(tmp_path: Path):
    wrapper = _write_executable(tmp_path / "agy", "#!/bin/sh\nexec \"$HOME/.local/bin/agy-bin\" \"$@\"\n")
    real_bin = _write_executable(tmp_path / "agy-bin", "\x7fELF" + "0" * 32)
    assert Path(registry.resolve_real_binary("agy", str(wrapper)) or "") == real_bin


def test_sandbox_root_fail_closed(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sandbox_exec, "is_running_as_root", lambda: True)
    with pytest.raises(sandbox.SandboxUnavailableError):
        sandbox_exec.prepare_harness_exec(
            "codex",
            ["/bin/true"],
            project_root=tmp_path,
            mode="off",
        )
    monkeypatch.setattr(sandbox, "_CACHED_PROBE", (False, "", "", "simulated missing"))
    try:
        with pytest.raises(sandbox.SandboxUnavailableError):
            sandbox_exec.prepare_harness_exec(
                "codex",
                ["/bin/true"],
                project_root=tmp_path,
                mode="auto",
            )
    finally:
        sandbox.probe_sandbox(force_refresh=True)


def test_harness_bwrap_confines_filesystem_credentials_and_drops_uid(tmp_path: Path, monkeypatch):
    _require_bwrap()
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "strict")
    monkeypatch.setenv("TEXBANG_HARNESS_PROXY", "http://127.0.0.1:17891")

    # Fake host HOME with sensitive unrelated files + minimal codex auth.json.
    fake_home = tmp_path / "host_home"
    (fake_home / ".codex" / "sessions").mkdir(parents=True)
    (fake_home / ".codex" / "auth.json").write_text('{"tokens":{"access_token":"old-tok"}}', encoding="utf-8")
    (fake_home / ".codex" / "sessions" / "private_history.jsonl").write_text("SECRET_HISTORY", encoding="utf-8")
    (fake_home / ".ssh").mkdir()
    (fake_home / ".ssh" / "id_ed25519").write_text("PRIVATE_KEY", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("CODEX_HOME", str(fake_home / ".codex"))

    sibling_secret = tmp_path / "other_project" / "secret.tex"
    sibling_secret.parent.mkdir()
    sibling_secret.write_text("OTHER_USER_MANUSCRIPT", encoding="utf-8")

    project_root = tmp_path / "user_project"
    project_root.mkdir()
    probe_py = project_root / "probe.py"
    host_pid = os.getpid()
    probe_py.write_text(
        f"import json, os, pathlib\n"
        f"home = pathlib.Path(os.environ['HOME'])\n"
        f"report = {{\n"
        f"    'uid': os.getuid(),\n"
        f"    'home': str(home),\n"
        f"    'sees_sibling': os.path.exists({str(sibling_secret)!r}),\n"
        f"    'sees_host_ssh': os.path.exists({str(fake_home / '.ssh' / 'id_ed25519')!r}),\n"
        f"    'sees_host_sessions': (home / '.codex' / 'sessions' / 'private_history.jsonl').exists(),\n"
        f"    'sees_host_proc': os.path.exists('/proc/{host_pid}/environ'),\n"
        f"    'auth_present': (home / '.codex' / 'auth.json').is_file(),\n"
        f"    'auth_text': (home / '.codex' / 'auth.json').read_text() if (home / '.codex' / 'auth.json').is_file() else '',\n"
        f"    'http_proxy': os.environ.get('http_proxy', ''),\n"
        f"    'openai_key': os.environ.get('OPENAI_API_KEY', ''),\n"
        f"}}\n"
        f"if report['auth_present'] and os.environ.get('SIMULATE_REFRESH') == '1':\n"
        f"    (home / '.codex' / 'auth.json').write_text('{{\"tokens\":{{\"access_token\":\"new-tok\"}}}}')\n"
        f"pathlib.Path('written.txt').write_text('inside-ok')\n"
        f"print(json.dumps(report))\n",
        encoding="utf-8",
    )

    # 1. Account mode: minimal auth.json staged, unrelated host sessions/ssh/sibling invisible, token refresh syncs back.
    prep_acc = sandbox_exec.prepare_harness_exec(
        "codex",
        [sys.executable, str(probe_py)],
        project_root=project_root,
        auth_mode="account",
        env_overrides={"SIMULATE_REFRESH": "1"},
        include_python=True,
    )
    try:
        proc = subprocess.run(
            prep_acc.argv, cwd=prep_acc.cwd, env=prep_acc.env, capture_output=True, text=True, timeout=15, check=True
        )
        rep = json.loads(proc.stdout.strip().splitlines()[-1])
        assert rep["uid"] == 1000
        assert rep["home"] == sandbox_exec.SANDBOX_HOME
        assert rep["sees_sibling"] is False
        assert rep["sees_host_ssh"] is False
        assert rep["sees_host_sessions"] is False
        assert rep["sees_host_proc"] is False
        assert rep["auth_present"] is True
        assert "old-tok" in rep["auth_text"]
        assert rep["http_proxy"] == "http://127.0.0.1:17891"
        assert (project_root / "written.txt").read_text(encoding="utf-8") == "inside-ok"
    finally:
        prep_acc.cleanup()

    assert "new-tok" in (fake_home / ".codex" / "auth.json").read_text(encoding="utf-8")

    # 2. API Key mode on dsh: ZERO host account auth mounted and ZERO Mihomo proxy env.
    prep_key = sandbox_exec.prepare_harness_exec(
        "dsh",
        [sys.executable, str(probe_py)],
        project_root=project_root,
        auth_mode="api_key",
        env_overrides={"OPENAI_API_KEY": "sk-user-direct"},
        include_python=True,
    )
    try:
        proc = subprocess.run(
            prep_key.argv, cwd=prep_key.cwd, env=prep_key.env, capture_output=True, text=True, timeout=15, check=True
        )
        rep = json.loads(proc.stdout.strip().splitlines()[-1])
        assert rep["auth_present"] is False
        assert rep["http_proxy"] == ""
        assert rep["openai_key"] == "sk-user-direct"
    finally:
        prep_key.cleanup()


def test_pty_auth_codex_and_agy_and_dsh_rejection(tmp_path: Path, monkeypatch):
    if not pty_auth.HAVE_PTY:
        pytest.skip("POSIX PTY required")

    # DSH rejects account login.
    res_dsh = asyncio.run(pty_auth.start_login("dsh"))
    assert res_dsh["ok"] is False

    # Stub codex device-auth login.
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    fake_codex = _write_executable(
        tmp_path / "fake-codex",
        f"#!/bin/sh\n"
        f"if [ \"$1\" = 'login' ] && [ \"$2\" = '--device-auth' ]; then\n"
        f"  echo 'Open https://auth.openai.com/codex/device and enter ABCD-1234'\n"
        f"  read _ignored || true\n"
        f"  printf '{{\"tokens\":{{\"access_token\":\"tok-ok\"}}}}' > \"{codex_home.as_posix()}/auth.json\"\n"
        f"  echo 'Logged in using ChatGPT'\n"
        f"  exit 0\n"
        f"fi\n"
        f"if [ \"$1\" = 'logout' ]; then rm -f \"{codex_home.as_posix()}/auth.json\"; exit 0; fi\n"
        f"echo 'Not logged in'\n",
    )
    monkeypatch.setenv("NEXTTEX_CODEX_BINARY", str(fake_codex))

    async def run_codex_flow() -> tuple[list[str], dict]:
        started = await pty_auth.start_login("codex", restart=True)
        assert started["ok"] is True
        urls: list[str] = []
        done_payload: dict = {}
        sent = False
        async for raw in pty_auth.stream("codex"):
            msg = json.loads(raw)
            if msg.get("type") == "url":
                urls.append(msg["url"])
            if not sent and msg.get("type") in ("output", "url"):
                sent = True
                await pty_auth.send_input("codex", "done")
            if msg.get("type") == "done":
                done_payload = msg
                break
        return urls, done_payload

    urls, done = asyncio.run(run_codex_flow())
    assert any("auth.openai.com/codex/device" in u for u in urls)
    assert done["status"]["loggedIn"] is True
    assert pty_auth.logout("codex")["ok"] is True
    assert not (codex_home / "auth.json").exists()

    # Stub agy acp --login invoking $BROWSER capture script.
    gemini_dir = tmp_path / "gemini"
    monkeypatch.setenv("AGY_GEMINI_DIR", str(gemini_dir))
    token_file = gemini_dir / "antigravity-cli" / "antigravity-oauth-token"
    fake_agy = _write_executable(
        tmp_path / "fake-agy",
        f"#!/bin/sh\n"
        f"if [ \"$1\" = 'acp' ] && [ \"$2\" = '--login' ]; then\n"
        f"  \"$BROWSER\" 'https://accounts.google.com/o/oauth2/auth?client_id=test&state=xyz' || true\n"
        f"  echo 'Paste authorization code:'\n"
        f"  read code\n"
        f"  mkdir -p \"{token_file.parent.as_posix()}\"\n"
        f"  printf 'oauth-token-%s' \"$code\" > \"{token_file.as_posix()}\"\n"
        f"  exit 0\n"
        f"fi\n",
    )
    monkeypatch.setenv("NEXTTEX_AGY_BINARY", str(fake_agy))

    async def run_agy_flow() -> tuple[list[str], dict]:
        started = await pty_auth.start_login("agy", restart=True)
        assert started["ok"] is True
        urls_out: list[str] = []
        done_out: dict = {}
        sent = False
        async for raw in pty_auth.stream("agy"):
            msg = json.loads(raw)
            if msg.get("type") == "url":
                urls_out.append(msg["url"])
                if not sent:
                    sent = True
                    await pty_auth.send_input("agy", "auth-code-999")
            if msg.get("type") == "done":
                done_out = msg
                break
        return urls_out, done_out

    agy_urls, agy_done = asyncio.run(run_agy_flow())
    assert any("accounts.google.com/o/oauth2/auth" in u for u in agy_urls)
    assert agy_done["status"]["loggedIn"] is True
    assert pty_auth.logout("agy")["ok"] is True
    assert not token_file.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX systemd HOME fallback")
def test_host_cli_env_sets_home_when_missing_under_systemd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("TEXBANG_HARNESS_PROXY", "http://127.0.0.1:17891")

    env_agy = registry.host_cli_env("agy")
    assert env_agy["HOME"] == str(Path.home())
    assert env_agy["http_proxy"] == "http://127.0.0.1:17891"

    env_dsh = registry.host_cli_env("dsh")
    assert env_dsh["HOME"] == str(Path.home())
    assert "http_proxy" not in env_dsh


def test_harnesses_disable_interactive_auto_updates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """All four harnesses disable interactive self-update checks in favor of host updates."""
    from nexttex.harness import cli_exec, config_store

    # 1. Environment variables across host_cli_env and sandbox _scrubbed_env
    for env_fn in (registry.host_cli_env, sandbox_exec._scrubbed_env):
        codex_env = env_fn("codex")
        assert codex_env["NO_UPDATE_NOTIFIER"] == "1"

        agy_env = env_fn("agy")
        assert agy_env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1"
        assert agy_env["NO_UPDATE_NOTIFIER"] == "1"

        claude_env = env_fn("claude")
        assert claude_env["DISABLE_AUTOUPDATER"] == "1"
        assert claude_env["DISABLE_UPDATES"] == "1"
        assert claude_env["DISABLE_UPGRADE_COMMAND"] == "1"
        assert claude_env["NO_UPDATE_NOTIFIER"] == "1"

        dsh_env = env_fn("dsh")
        assert dsh_env["NO_UPDATE_NOTIFIER"] == "1"
        assert dsh_env["GH_NO_UPDATE_NOTIFIER"] == "1"

    # 2. Codex config.toml enforces check_for_update_on_startup = false everywhere
    api_cfg = config_store.build_codex_api_config(base_url="https://api.example/v1", model="gpt-5").decode("utf-8")
    assert "check_for_update_on_startup = false" in api_cfg

    codex_dir = tmp_path / "user-codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text(
        'model = "gpt-5.3"\ncheck_for_update_on_startup = true\n',
        encoding="utf-8",
    )
    config_store.prepare_codex_config(codex_dir, auth_mode="account", project_root=tmp_path)
    merged = (codex_dir / "config.toml").read_text(encoding="utf-8")
    assert "check_for_update_on_startup = false" in merged
    assert "check_for_update_on_startup = true" not in merged
    assert 'model = "gpt-5.3"' in merged

    sanitized = sandbox_exec._sanitize_codex_config(
        'model = "o3"\ncheck_for_update_on_startup = true\n\n[projects."/host/secret"]\ntrust_level = "trusted"\n'
    )
    assert "check_for_update_on_startup = false" in sanitized
    assert "/host/secret" not in sanitized

    monkeypatch.setenv("CODEX_HOME", str(codex_dir))
    seeded = cli_exec._seed_standalone_codex_config(tmp_path, "").decode("utf-8")
    assert "check_for_update_on_startup = false" in seeded


@pytest.mark.skipif(not pty_auth.HAVE_PTY, reason="POSIX PTY required")
def test_guided_login_is_attempt_scoped_and_never_replays_codes(tmp_path: Path):
    binary = _write_executable(
        tmp_path / "fake-login",
        "#!/bin/sh\n"
        "printf 'Open https://claude.ai/oauth/authorize?state='\n"
        "sleep 0.06\n"
        "printf 'offline\\nPaste code: '\n"
        "read code\n"
        "echo \"Echo $code\"\n"
        "test \"$code\" = 'new-code'\n",
    )
    scope = "guided-test"

    async def start(*, restart=False):
        return await pty_auth.start_login(
            "claude", scope_key=scope, guided=True, restart=restart,
            binary_resolver=lambda _: str(binary), status_resolver=lambda: {"loggedIn": True},
        )

    async def run():
        old = (await start())["attempt"]
        first = pty_auth.stream("claude", scope_key=scope, attempt=old)
        assert json.loads(await anext(first)) == {
            "type": "url", "url": "https://claude.ai/oauth/authorize?state=offline",
        }
        assert (await start())["busy"]
        new = (await start(restart=True))["attempt"]
        assert old != new
        assert json.loads(await anext(first)) == {"type": "replaced"}
        await first.aclose()
        for invalid in (old, None):
            await pty_auth.cancel_login("claude", scope_key=scope, attempt=invalid)
            assert not (await pty_auth.send_input("claude", "stale", scope_key=scope, attempt=invalid))["ok"]
            events = pty_auth.stream("claude", scope_key=scope, attempt=invalid)
            assert [json.loads(event) async for event in events] == [{"type": "idle"}]
        stream = pty_auth.stream("claude", scope_key=scope, attempt=new)
        assert json.loads(await anext(stream))["type"] == "url"
        assert not (await pty_auth.send_input("claude", "a\nb", scope_key=scope, attempt=new))["ok"]
        assert (await pty_auth.send_input("claude", "new-code", scope_key=scope, attempt=new))["ok"]
        assert [json.loads(event) async for event in stream] == [
            {"type": "done", "status": {"loggedIn": True}, "exitCode": 0},
        ]
        replay = pty_auth.stream("claude", scope_key=scope, attempt=new)
        events = [json.loads(event) async for event in replay]
        assert [event["type"] for event in events] == ["url", "done"]
        assert "new-code" not in json.dumps(events)
        await pty_auth.cancel_login("claude", scope_key=scope, attempt=new)

    asyncio.run(asyncio.wait_for(run(), timeout=15))


@pytest.mark.skipif(not pty_auth.HAVE_PTY, reason="POSIX PTY required")
def test_guided_device_login_extracts_one_complete_code(tmp_path: Path):
    binary = _write_executable(
        tmp_path / "fake-device",
        "#!/bin/sh\n"
        "printf 'https://auth.openai.com/codex/device?state=WXYZ-9876\\n'\n"
        "printf '\\033[1mABCD-1234'\n"
        "sleep 0.06\n"
        "printf '5\\033[0m\\n'\n",
    )
    scope = "guided-device"

    async def run():
        start = await pty_auth.start_login(
            "codex", scope_key=scope, guided=True, binary_resolver=lambda _: str(binary),
            status_resolver=lambda: {"loggedIn": True},
        )
        attempt = start["attempt"]
        stream = pty_auth.stream("codex", scope_key=scope, attempt=attempt)
        events = [json.loads(event) async for event in stream]
        assert [event["type"] for event in events] == ["url", "deviceCode", "done"]
        assert events[1]["code"] == "ABCD-12345"
        await pty_auth.cancel_login("codex", scope_key=scope, attempt=attempt)

    asyncio.run(asyncio.wait_for(run(), timeout=15))


@pytest.mark.skipif(not pty_auth.HAVE_PTY, reason="POSIX PTY required")
def test_abandoned_guided_login_releases_the_pty(tmp_path: Path, monkeypatch):
    binary = _write_executable(tmp_path / "fake-stalled", "#!/bin/sh\nread code\n")
    monkeypatch.setattr(pty_auth, "_GUIDED_LIFETIME_SECONDS", 0.1)
    scope = "guided-expiry"

    async def run():
        start = await pty_auth.start_login(
            "agy", scope_key=scope, guided=True, binary_resolver=lambda _: str(binary),
        )
        stream = pty_auth.stream("agy", scope_key=scope, attempt=start["attempt"])
        assert [json.loads(event) async for event in stream] == [{"type": "idle"}]
        # Wait for the expiry task to finish tearing down the process.
        await pty_auth.cancel_login("agy", scope_key=scope, attempt=start["attempt"])
        assert (scope, "agy") not in pty_auth._ACTIVE

    asyncio.run(asyncio.wait_for(run(), timeout=10))
