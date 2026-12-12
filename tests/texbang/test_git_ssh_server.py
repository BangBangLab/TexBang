"""End-to-end tests for the isolated Git-over-SSH server, API routes, and CRDT sync."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient
import paramiko
import pytest

from nexttex.compile import CompileResult, CompileScheduler, Outcome
from nexttex.project import Project, Registry
from server import main as server_main
from server import runtime as rt
from server.context import reset_context
from server.git_ssh_server import parse_git_ssh_command


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _generate_client_keypair(directory: Path, stem: str) -> tuple[Path, str]:
    priv = ed25519.Ed25519PrivateKey.generate()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    ).decode("ascii")
    priv_path = directory / stem
    priv_path.write_bytes(pem)
    if os.name == "posix":
        os.chmod(priv_path, 0o600)
    return priv_path, f"{pub} {stem}@test"


def _ssh_binary() -> str:
    if os.name == "nt":
        git_bin = shutil.which("git")
        if git_bin:
            bundled = Path(git_bin).resolve().parent.parent / "usr" / "bin" / "ssh.exe"
            if bundled.is_file():
                return bundled.as_posix()
    found = shutil.which("ssh")
    assert found, "ssh binary is required for Git-over-SSH end-to-end tests"
    return Path(found).as_posix() if os.name == "nt" else found


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    key_path: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    ssh_bin = _ssh_binary()
    key_arg = key_path.as_posix() if os.name == "nt" else str(key_path)
    null_dev = "/dev/null"
    ssh_cmd = (
        f'"{ssh_bin}" -i "{key_arg}" -F {null_dev} '
        f"-o IdentitiesOnly=yes -o BatchMode=yes "
        f"-o StrictHostKeyChecking=no -o UserKnownHostsFile={null_dev}"
    )
    env = os.environ.copy()
    for strip_key in ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GIT_DIR", "GIT_WORK_TREE"):
        env.pop(strip_key, None)
    env["GIT_SSH_COMMAND"] = ssh_cmd
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    return proc


def _close_sessions(client: TestClient) -> None:
    for pid, session in list(server_main.SESSIONS.items()):
        client.portal.call(server_main._close_session, pid, session)


def test_parse_git_ssh_command_strict_whitelist():
    assert parse_git_ssh_command("git-upload-pack '/paper_1.git'") == ("upload", "paper_1")
    assert parse_git_ssh_command("git-receive-pack 'abc-123.git'") == ("receive", "abc-123")
    assert parse_git_ssh_command("git upload-pack /proj42") == ("upload", "proj42")
    assert parse_git_ssh_command("git receive-pack '/proj42.git'") == ("receive", "proj42")

    # Reject anything outside strict project_id git-upload/receive-pack.
    for bad in (
        "",
        "sh",
        "ls -la",
        "scp -t /tmp/x",
        "sftp-server",
        "git-upload-pack '../etc/passwd'",
        "git-receive-pack '/a/b.git'",
        "git-upload-pack 'paper1'; id",
        "git-receive-pack 'paper1' && rm -rf /",
        "git-upload-pack '--option'",
    ):
        assert parse_git_ssh_command(bad) is None, f"expected rejection for {bad!r}"


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ssh_port = _free_tcp_port()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("TEXBANG_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("TEXBANG_SSH_PORT", str(ssh_port))
    monkeypatch.setenv("TEXBANG_SSH_HOST", "127.0.0.1")
    monkeypatch.setenv("TEXBANG_SSH_PUBLIC_HOST", "")

    # Stub compiles so pushes never invoke TeX Live during unit tests.
    async def _noop_build(self, scope="full", *, trigger="auto"):
        return CompileResult(
            outcome=Outcome.OK,
            log=None,
            pdf=None,
            duration=0.01,
            scope=scope,
            engine_pass="fast",
        )

    monkeypatch.setattr(CompileScheduler, "build", _noop_build)
    reg = Registry(tmp_path / "registry.json")
    monkeypatch.setattr(rt, "REGISTRY", reg)
    monkeypatch.setattr(server_main, "REGISTRY", reg)
    server_main.SESSIONS.clear()

    ctx = reset_context(tmp_path / "state")
    admin = ctx.auth.bootstrap_admin("admin@lab.edu", "Admin", "StrongPass123!")
    owner = ctx.auth.create_user("owner@lab.edu", "Owner", "StrongPass123!", role="member")
    editor = ctx.auth.create_user("editor@lab.edu", "Editor", "StrongPass123!", role="member")
    viewer = ctx.auth.create_user("viewer@lab.edu", "Viewer", "StrongPass123!", role="member")
    outsider = ctx.auth.create_user("outsider@lab.edu", "Outsider", "StrongPass123!", role="member")

    proj_root = tmp_path / "projects" / "paper-alpha"
    proj_root.mkdir(parents=True)
    (proj_root / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nInitial web text.\n\\end{document}\n",
        encoding="utf-8",
    )
    project = Project.open(proj_root)
    reg.add(proj_root)
    ctx.projects.register_project(project.id, "Paper Alpha", proj_root, owner_id=owner.id)
    ctx.projects.add_or_update_member(project.id, user_id=editor.id, role="editor", added_by=owner.id)
    ctx.projects.add_or_update_member(project.id, user_id=viewer.id, role="viewer", added_by=owner.id)

    try:
        yield {
            "tmp": tmp_path,
            "ctx": ctx,
            "port": ssh_port,
            "project": project,
            "admin": admin,
            "owner": owner,
            "editor": editor,
            "viewer": viewer,
            "outsider": outsider,
        }
    finally:
        server_main.SESSIONS.clear()
        ctx.close()
        reset_context(tmp_path / "state-after")


def test_git_ssh_api_routes_and_public_host_override(isolated_env, monkeypatch: pytest.MonkeyPatch):
    ctx = isolated_env["ctx"]
    owner = isolated_env["owner"]
    token, _ = ctx.auth.issue_session(owner.id, label="test")
    key_dir = isolated_env["tmp"] / "api-keys"
    key_dir.mkdir()
    _priv, pub_line = _generate_client_keypair(key_dir, "owner_id_ed25519")

    with TestClient(server_main.app) as client:
        # Unauthenticated calls must fail with 401.
        assert client.get("/api/ssh/git-info").status_code == 401
        assert client.get("/api/ssh/client-keys").status_code == 401

        client.cookies.set(server_main.COOKIE, token)
        info = client.get("/api/ssh/git-info")
        assert info.status_code == 200
        body = info.json()
        assert body["enabled"] is True
        assert body["port"] == isolated_env["port"]
        assert body["publicHost"] == ""
        assert body["username"] == "texbang"
        assert body["hostKeyFingerprint"].startswith("SHA256:")

        monkeypatch.setenv("TEXBANG_SSH_PUBLIC_HOST", "texbang.campus.edu")
        monkeypatch.setenv("TEXBANG_SSH_PUBLIC_PORT", "12222")
        info_override = client.get("/api/ssh/git-info").json()
        assert info_override["publicHost"] == "texbang.campus.edu"
        assert info_override["port"] == 12222

        # Add, list, and delete client public key via API.
        added = client.post("/api/ssh/client-keys", json={"name": "ThinkPad", "publicKey": pub_line})
        assert added.status_code == 200
        key_id = added.json()["key"]["id"]
        listed = client.get("/api/ssh/client-keys").json()["keys"]
        assert [k["id"] for k in listed] == [key_id]

        deleted = client.delete(f"/api/ssh/client-keys/{key_id}")
        assert deleted.status_code == 200
        assert client.get("/api/ssh/client-keys").json()["keys"] == []


def test_git_ssh_server_hardening_rejects_password_shell_and_unknown_key(isolated_env):
    ctx = isolated_env["ctx"]
    owner = isolated_env["owner"]
    key_dir = isolated_env["tmp"] / "hardening-keys"
    key_dir.mkdir()
    owner_priv, owner_pub = _generate_client_keypair(key_dir, "owner_key")
    unknown_priv, _ = _generate_client_keypair(key_dir, "unknown_key")
    ctx.git_ssh.add_client_key(owner.id, "Owner Laptop", owner_pub)

    with TestClient(server_main.app):
        port = isolated_env["port"]

        # 1. Password authentication is refused.
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        with pytest.raises(paramiko.AuthenticationException):
            cli.connect("127.0.0.1", port=port, username="texbang", password="any", look_for_keys=False, allow_agent=False)
        cli.close()

        # 2. Unknown public key is refused.
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        with pytest.raises(paramiko.AuthenticationException):
            cli.connect(
                "127.0.0.1",
                port=port,
                username="texbang",
                pkey=paramiko.Ed25519Key(filename=str(unknown_priv)),
                look_for_keys=False,
                allow_agent=False,
            )
        cli.close()

        # 3. Wrong username with valid key is refused.
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        with pytest.raises(paramiko.AuthenticationException):
            cli.connect(
                "127.0.0.1",
                port=port,
                username="root",
                pkey=paramiko.Ed25519Key(filename=str(owner_priv)),
                look_for_keys=False,
                allow_agent=False,
            )
        cli.close()

        # 4. Authenticated user cannot open an interactive shell or run arbitrary commands.
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        cli.connect(
            "127.0.0.1",
            port=port,
            username="texbang",
            pkey=paramiko.Ed25519Key(filename=str(owner_priv)),
            look_for_keys=False,
            allow_agent=False,
        )
        try:
            with pytest.raises(paramiko.SSHException):
                cli.invoke_shell()

            _stdin, stdout, stderr = cli.exec_command("whoami")
            assert stdout.channel.recv_exit_status() != 0
            assert "only accepts git" in stderr.read().decode("utf-8").lower()
        finally:
            cli.close()


def test_git_over_ssh_end_to_end_clone_push_pull_acl_crdt_and_validation(isolated_env, monkeypatch):
    ctx = isolated_env["ctx"]
    project = isolated_env["project"]
    owner = isolated_env["owner"]
    viewer = isolated_env["viewer"]
    outsider = isolated_env["outsider"]
    port = isolated_env["port"]
    tmp = isolated_env["tmp"]

    keys_dir = tmp / "e2e-keys"
    keys_dir.mkdir()
    owner_key, owner_pub = _generate_client_keypair(keys_dir, "owner_ed25519")
    viewer_key, viewer_pub = _generate_client_keypair(keys_dir, "viewer_ed25519")
    outsider_key, outsider_pub = _generate_client_keypair(keys_dir, "outsider_ed25519")

    ctx.git_ssh.add_client_key(owner.id, "Owner PC", owner_pub)
    ctx.git_ssh.add_client_key(viewer.id, "Viewer PC", viewer_pub)
    ctx.git_ssh.add_client_key(outsider.id, "Outsider PC", outsider_pub)

    owner_token, _ = ctx.auth.issue_session(owner.id, label="web")
    repo_url = f"ssh://texbang@127.0.0.1:{port}/{project.id}.git"
    missing_url = f"ssh://texbang@127.0.0.1:{port}/nonexistent-project.git"

    with TestClient(server_main.app) as client:
        try:
            # Open project session in browser (on portal thread) to verify live CRDT folding.
            client.cookies.set(server_main.COOKIE, owner_token)
            opened = client.post(f"/api/projects/{project.id}/open")
            assert opened.status_code == 200
            initial_opened = next(
                r["lastOpened"] for r in server_main.REGISTRY.list() if r["id"] == project.id
            )

            # 1. Outsider cannot clone.
            out_dir = tmp / "outsider-clone"
            res_out = _run_git(["clone", repo_url, str(out_dir)], cwd=tmp, key_path=outsider_key, check=False)
            assert res_out.returncode != 0

            # 2. Cannot clone non-existent project.
            miss_dir = tmp / "missing-clone"
            res_miss = _run_git(["clone", missing_url, str(miss_dir)], cwd=tmp, key_path=owner_key, check=False)
            assert res_miss.returncode != 0
            assert "Create the project in TexBang web UI first" in res_miss.stderr

            # 3. Viewer can clone (read-only), but push is rejected with 403-equivalent fatal message.
            viewer_dir = tmp / "viewer-clone"
            _run_git(["clone", repo_url, str(viewer_dir)], cwd=tmp, key_path=viewer_key)
            assert "Initial web text." in (viewer_dir / "main.tex").read_text(encoding="utf-8")
            (viewer_dir / "main.tex").write_text("Viewer edit attempt\n", encoding="utf-8")
            _run_git(["-c", "user.name=Viewer", "-c", "user.email=v@lab.edu", "commit", "-am", "viewer edit"], cwd=viewer_dir, key_path=viewer_key)
            res_vpush = _run_git(["push", "origin", "main"], cwd=viewer_dir, key_path=viewer_key, check=False)
            assert res_vpush.returncode != 0
            assert "Permission denied" in res_vpush.stderr

            # 4. Owner clones, edits main.tex + adds binary figure, and pushes.
            owner_dir = tmp / "owner-clone"
            _run_git(["clone", repo_url, str(owner_dir)], cwd=tmp, key_path=owner_key)
            (owner_dir / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nPushed from laptop.\n\\end{document}\n",
                encoding="utf-8",
            )
            (owner_dir / "windows.tex").write_bytes(b"line one\r\nline two\n")
            (owner_dir / "windows.tex").chmod(0o755)
            (owner_dir / "figures").mkdir()
            (owner_dir / "figures" / "chart.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01")
            _run_git(["add", "-A"], cwd=owner_dir, key_path=owner_key)
            _run_git(
                ["-c", "user.name=Owner", "-c", "user.email=o@lab.edu", "commit", "-m", "laptop edit"],
                cwd=owner_dir,
                key_path=owner_key,
            )
            time.sleep(0.02)
            _run_git(["push", "origin", "main"], cwd=owner_dir, key_path=owner_key)

            # Verify disk, live session CRDT, and bumped lastOpened activity.
            assert "Pushed from laptop." in (project.root / "main.tex").read_text(encoding="utf-8")
            assert (project.root / "figures" / "chart.bin").read_bytes() == b"\x89PNG\r\n\x1a\n\x00\x01"
            live_file = client.get(f"/api/projects/{project.id}/file", params={"path": "main.tex"})
            assert live_file.status_code == 200
            assert "Pushed from laptop." in live_file.json()["text"]
            after_opened = next(
                r["lastOpened"] for r in server_main.REGISTRY.list() if r["id"] == project.id
            )
            assert after_opened > initial_opened
            assert client.post(f"/api/projects/{project.id}/flush").status_code == 200
            assert (project.root / "windows.tex").read_bytes() == b"line one\r\nline two\n"
            assert (project.root / "windows.tex").stat().st_mode & 0o111
            assert not subprocess.check_output(["git", "diff", "HEAD", "--", "windows.tex"], cwd=project.root)

            # 5. Web edit creates a snapshot on next push/pull, preventing silent overwrite.
            web_put = client.put(
                f"/api/projects/{project.id}/file",
                json={
                    "path": "main.tex",
                    "text": "\\documentclass{article}\n\\begin{document}\nEdited on web.\n\\end{document}\n",
                    "compile": False,
                },
            )
            assert web_put.status_code == 200

            (owner_dir / "notes.tex").write_text("Stale local branch note\n", encoding="utf-8")
            _run_git(["add", "notes.tex"], cwd=owner_dir, key_path=owner_key)
            _run_git(
                ["-c", "user.name=Owner", "-c", "user.email=o@lab.edu", "commit", "-m", "stale push"],
                cwd=owner_dir,
                key_path=owner_key,
            )
            res_stale = _run_git(["push", "origin", "main"], cwd=owner_dir, key_path=owner_key, check=False)
            assert res_stale.returncode != 0

            # Pull brings down the web edit, then push succeeds cleanly.
            _run_git(
                ["-c", "user.name=Owner", "-c", "user.email=o@lab.edu", "pull", "--no-rebase", "--no-edit", "origin", "main"],
                cwd=owner_dir,
                key_path=owner_key,
            )
            assert "Edited on web." in (owner_dir / "main.tex").read_text(encoding="utf-8")
            _run_git(["push", "origin", "main"], cwd=owner_dir, key_path=owner_key)
            assert (project.root / "notes.tex").read_text(encoding="utf-8") == "Stale local branch note\n"

            # A successful isolated receive must not acknowledge a live conflict.
            from server import git_ssh_server
            original_apply = git_ssh_server.apply_pushed_commit

            async def concurrent_create(*args):
                (project.root / "race.tex").write_bytes(b"web")
                return await original_apply(*args)

            (owner_dir / "race.tex").write_bytes(b"git")
            _run_git(["add", "race.tex"], cwd=owner_dir, key_path=owner_key)
            _run_git(["-c", "user.name=Owner", "-c", "user.email=o@lab.edu", "commit", "-m", "race"],
                     cwd=owner_dir, key_path=owner_key)
            with monkeypatch.context() as patch:
                patch.setattr(git_ssh_server, "apply_pushed_commit", concurrent_create)
                failed = _run_git(["push", "origin", "main"], cwd=owner_dir, key_path=owner_key, check=False)
                assert failed.returncode != 0
                assert "git pull" in failed.stderr
            assert (project.root / "race.tex").read_bytes() == b"web"
            (project.root / "race.tex").unlink()

            # 6. Pre-receive rejects forbidden `.nexttex/` control files and never writes them to disk.
            bad_dir = owner_dir / ".nexttex"
            bad_dir.mkdir(exist_ok=True)
            (bad_dir / "pwn.json").write_text("{}", encoding="utf-8")
            _run_git(["add", "-f", ".nexttex/pwn.json"], cwd=owner_dir, key_path=owner_key)
            _run_git(
                ["-c", "user.name=Owner", "-c", "user.email=o@lab.edu", "commit", "-m", "forbidden path"],
                cwd=owner_dir,
                key_path=owner_key,
            )
            res_bad = _run_git(["push", "origin", "main"], cwd=owner_dir, key_path=owner_key, check=False)
            assert res_bad.returncode != 0
            assert "TexBang rejected push" in res_bad.stderr
            assert not (project.root / ".nexttex" / "pwn.json").exists()
        finally:
            _close_sessions(client)
