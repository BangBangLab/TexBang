"""Exercise actual OpenSSH key/host validation and the editor's normal SFTP workflow."""

import os
import time
from pathlib import Path

import pytest

from nexttex import sshpaths
from nexttex.project import Project
from server import main, ssh_client, ssh_projects
from server.ssh_sync import Mirror, import_project
from tests.api.test_sync_socket import Peer
from tests.fixtures.ssh_project_host import init


@pytest.fixture
def host(tmp_path, monkeypatch):
    base = tmp_path / "SSH fixture with spaces"
    init(base)
    app = tmp_path / "installation with spaces"
    app.mkdir()
    monkeypatch.setenv("OMNITEX_ROOT", str(app))
    monkeypatch.setenv("OMNITEX_SSH_CONFIG", str(base / "config"))
    monkeypatch.setenv("OMNITEX_SSH_SYSTEM_CONFIG", "/dev/null")
    monkeypatch.setattr(ssh_projects, "POLL", 0.12)
    return base


def ok(response):
    assert response.status_code in (200, 204), response.text
    return response.json() if response.content else None


def until(check, timeout=13):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.07)
    raise AssertionError(f"condition still false after {timeout}s: {check()!r}")


def test_ssh_trust_and_proxyjump(host):
    assert ssh_client.aliases() == ["paper-direct", "paper-jump", "paper-via-jump"]
    trust = host / "known_hosts"
    original = trust.read_bytes()
    for alias in ("paper-direct", "paper-via-jump"):
        with ssh_client.connect(alias) as sftp:
            assert sftp.normalize(".") == "/"
            assert "中文 paper" in sftp.listdir("/")
    assert trust.read_bytes() == original
    trust.write_bytes(b"")
    with pytest.raises(ssh_client.SSHError, match="host key"):
        ssh_client.connect("paper-via-jump")
    assert trust.read_bytes() == b""
    with pytest.raises(ssh_client.SSHError, match="alias"):
        ssh_client.connect("fixture-target.invalid")


def test_import_is_atomic_and_reopens_the_same_workspace(host, monkeypatch):
    remote = host / "remote" / "中文 paper"
    (remote / "图 figures" / "空 图.pdf").write_bytes(b"\x00PDF")
    (remote / "build").mkdir()
    (remote / "build" / "render.pdf").write_bytes(b"artifact")
    (remote / ".git").mkdir()
    (remote / ".nexttex").mkdir()
    (remote / "root-link").symlink_to(remote / "main.tex")
    (remote / "图 figures" / "self-link").symlink_to(remote / "main.tex")
    with ssh_client.connect("paper-direct") as sftp:
        original = sftp.open
        def interrupted(path, *args):
            if path.endswith("空 图.pdf"):
                raise ConnectionError("fixture unplugged")
            return original(path, *args)
        monkeypatch.setattr(sftp, "open", interrupted)
        with pytest.raises(ConnectionError):
            import_project(sftp, "paper-direct", "/中文 paper")
        assert list(sshpaths.projects_root().iterdir()) == []
        monkeypatch.setattr(sftp, "open", original)
        source = import_project(sftp, "paper-direct", "/中文 paper")
        assert import_project(sftp, "paper-direct", "/中文 paper/.") == source
    assert not (source / "root-link").exists()
    assert not (source / "图 figures" / "self-link").exists()
    assert not (source / "build").exists()
    assert not (source / ".git").exists()
    assert not (source / ".nexttex").exists()
    assert (source / "图 figures" / "空 图.pdf").read_bytes() == b"\x00PDF"
    project = Project.open(source)
    assert project.config.name == "中文 paper"
    assert project.state_dir.parent == project.build_dir.parent == source.parent / "artifacts"


def test_ssh_exchange_rechecks_content_and_preserves_structural_conflicts(host):
    remote = host / "remote" / "中文 paper"
    (remote / "folder").mkdir()
    (remote / "folder" / "leaf").write_bytes(b"original")
    with ssh_client.connect("paper-direct") as sftp:
        source = import_project(sftp, "paper-direct", "/中文 paper")
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        mirror.sync()
        (source / "folder" / "leaf").unlink()
        (source / "folder").rmdir()
        (remote / "folder" / "leaf").write_bytes(b"upstream")
        mirror.sync(force=True)
        record = mirror.conflicts["folder"]
        assert record["local"] is None
        assert "leaf" in record["remote"]
        archive = Path(mirror.resolve(record["id"], "local"))
        assert (archive / "remote" / "leaf").read_bytes() == b"upstream"
        assert not (remote / "folder").exists()
        # The SFTP timestamp has one-second resolution. Force a same-stamp
        # concurrent edit; a local push must re-read the remote before replacing it.
        (remote / "same").write_bytes(b"1234")
        mirror.sync(force=True)
        stamp = (remote / "same").stat()
        (source / "same").write_bytes(b"OURS")
        (remote / "same").write_bytes(b"THEM")
        os.utime(remote / "same", ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        from server.ssh_sync import Changed
        with pytest.raises(Changed):
            mirror.sync()
        assert (remote / "same").read_bytes() == b"THEM"
        mirror.sync(force=True)
        assert "same" in mirror.conflicts


def test_ssh_project_browser_edit_offline_conflict_and_download(host, client):
    remote = host / "remote" / "中文 paper"
    # Let this integration test exercise the application's explicit save/preview
    # lifecycle without invoking real compilers for every websocket keystroke.
    (remote / "nexttex.toml").write_text('[project]\nautocompile = false\n')
    assert any(row["alias"] == "paper-via-jump" for row in ok(client.get("/api/ssh/hosts"))["hosts"])
    assert client.post("/api/ssh/connections", json={"alias": "arbitrary.invalid"}).status_code == 400
    browser = ok(client.post("/api/ssh/connections", json={"alias": "paper-direct"}))
    browse = "/api/ssh/connections/" + browser["connectionId"]
    assert {"name": "中文 paper", "path": "/中文 paper"} in ok(client.get(browse + "/folders"))["folders"]
    assert ok(client.get(browse + "/folders", params={"path": "/中文 paper"}))["parent"] == "/"
    entry = ok(client.post("/api/projects/ssh", json={"connectionId": browser["connectionId"], "path": "/中文 paper"}))
    ok(client.delete(browse))
    assert client.get(browse + "/folders").status_code == 410
    url = "/api/projects/" + entry["id"]
    sync = url + "/ssh-sync"
    status = lambda: ok(client.get(sync))
    assert entry["source"] == {"kind": "ssh", "alias": "paper-direct", "path": "/中文 paper"}
    assert ok(client.post(url + "/open"))["source"] == entry["source"]
    tree = Path(entry["root"])
    until(lambda: status()["state"] == "synced")
    collab = main.SESSIONS[entry["id"]].collab
    file_id = client.portal.call(collab.file_id_for, "main.tex")
    with client.websocket_connect(url + "/sync/text/" + file_id) as socket:
        peer = Peer(socket)
        peer.pump()
        peer.open_text().insert(0, "% 中文 SSH edit\n")
        peer.pump()
        until(lambda: (remote / "main.tex").read_text().startswith("% 中文 SSH edit"))
        (remote / "main.tex").write_text("% external update\n" + (remote / "main.tex").read_text())
        until(lambda: (tree / "main.tex").read_text().startswith("% external update"))
        until(lambda: (peer.pump() or str(peer.text).startswith("% external update")))
    image = "图 figures/测试 data.png"
    ok(client.post(url + "/upload", files={"files": ("测试 data.png", b"\x00\xffPNG", "image/png")},
                   data={"directory": "图 figures"}))
    until(lambda: (remote / image).exists())
    assert (remote / image).read_bytes() == b"\x00\xffPNG"
    ok(client.post(url + "/file/rename", json={"path": image, "to": "renamed.png"}))
    until(lambda: (remote / "renamed.png").is_file() and not (remote / image).exists())
    ok(client.delete(url + "/file", params={"path": "renamed.png"}))
    until(lambda: not (remote / "renamed.png").exists())
    (host / "offline").touch()
    until(lambda: status()["state"] == "offline")
    ok(client.put(url + "/file", json={"path": "main.tex", "text": "offline draft", "compile": False}))
    until(lambda: status()["pending"] > 0)
    # The durable working copy can be opened again while SSH is unreachable.
    client.portal.call(main._close_session, entry["id"], main.SESSIONS[entry["id"]])
    client.portal.call(main.SSH_PROJECTS.forget, entry["id"])
    assert ok(client.post(url + "/open"))["source"] == entry["source"]
    assert ok(client.get(url + "/file", params={"path": "main.tex"}))["text"] == "offline draft"
    (remote / "main.tex").write_text("upstream edit")
    (host / "offline").unlink()
    ok(client.post(sync + "/retry"))
    until(lambda: status()["state"] == "conflict")
    conflict = status()["conflicts"][0]
    assert client.get(conflict["localUrl"]).content == b"offline draft"
    assert client.get(conflict["remoteUrl"]).content == b"upstream edit"
    resolved = ok(client.post(sync + "/conflicts/" + conflict["id"] + "/resolve", json={"choose": "remote"}))
    assert (Path(resolved["preservedPath"]) / "local").read_bytes() == b"offline draft"
    assert (tree / "main.tex").read_text() == (remote / "main.tex").read_text() == "upstream edit"
    assert not (remote / ".nexttex").exists()
    assert not (remote / "build").exists()
    ok(client.delete(url))
    assert (remote / "main.tex").exists() and (tree / "main.tex").exists()


def test_deleting_conflicted_parent_supersedes_child_but_keeps_both_archives(host):
    remote = host / "remote" / "中文 paper"
    chapter = remote / "chapter"
    chapter.mkdir()
    (chapter / "part.tex").write_text("base")
    with ssh_client.connect("paper-direct") as sftp:
        source = import_project(sftp, "paper-direct", "/中文 paper")
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        local = source / "chapter" / "part.tex"
        local.write_text("worktree edit")
        (chapter / "part.tex").write_text("other edit")
        mirror.sync(force=True)
        child = mirror.conflicts["chapter/part.tex"]
        (chapter / "part.tex").unlink()
        chapter.rmdir()
        mirror.sync(force=True)
        assert set(mirror.conflicts) == {"chapter"}
        parent = mirror.conflicts["chapter"]
        # Restart after the tree changed, before the writer chooses a side.
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        archive = Path(mirror.resolve(parent["id"], "remote"))
        mirror.sync(force=True)
        assert mirror.conflicts == {}
        assert not (source / "chapter").exists() and not chapter.exists()
        child_archive = source.parent / "conflicts" / child["id"]
        assert (child_archive / "local").read_text() == "worktree edit"
        assert (child_archive / "remote").read_text() == "other edit"
        assert (archive / "local/part.tex").read_text() == "worktree edit"


def test_restart_preserves_agent_proxy_scope_and_original_ssh_runtime(host, monkeypatch):
    import runpy
    import subprocess
    import tempfile

    launcher = runpy.run_path(str(Path(__file__).resolve().parents[3] / "omnitex"))
    monkeypatch.setenv("HTTPS_PROXY", "test-caller-proxy")
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    # The Unix socket path length is limited; keep it in the workspace's
    # short temp root, independently of pytest's descriptive test folder.
    with tempfile.TemporaryDirectory(prefix="agent-", dir=Path(__file__).resolve().parents[3] / ".omnitex/tmp") as temp:
        sock = str(Path(temp) / "agent.sock")
        agent = subprocess.Popen(["ssh-agent", "-D", "-a", sock], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            until(lambda: Path(sock).is_socket())
            subprocess.run(["ssh-add", "-q", str(host / "identity")], env=dict(os.environ, SSH_AUTH_SOCK=sock), check=True)
            previous = {"SSH_AUTH_SOCK": sock, "OMNITEX_SSH_XDG_RUNTIME_DIR": temp, "http_proxy": "test-original",
                        "OMNITEX_SSH_CONFIG": str(host / "config"), "OMNITEX_SSH_SYSTEM_CONFIG": "/dev/null"}
            env = launcher["service_env"](previous)
            assert env["SSH_AUTH_SOCK"] == sock and env["http_proxy"] == "test-original"
            assert "HTTPS_PROXY" not in env
            assert "OMNITEX_SSH_CONFIG" not in launcher["service_env"]({})
            assert launcher["service_env"]()["HTTPS_PROXY"] == "test-caller-proxy"
            # Move the private identity out of OpenSSH's reach. Only its public
            # counterpart is available to the client, and the real agent signs.
            (host / "identity").rename(host / "detached")
            config = host / "aliases.conf"
            config.write_text(config.read_text().replace(str(host / "identity") + '"', str(host / "identity.pub") + '"')
                              + '\n    IdentityAgent "${XDG_RUNTIME_DIR}/agent.sock"\n')
            for key in ("XDG_RUNTIME_DIR", "OMNITEX_SSH_XDG_RUNTIME_DIR"):
                monkeypatch.setenv(key, env[key])
            with ssh_client.connect("paper-direct") as sftp:
                assert "中文 paper" in sftp.listdir("/")
            monkeypatch.setenv("SSH_AUTH_SOCK", sock)
            assert launcher["service_env"]({})["SSH_AUTH_SOCK"] == sock
        finally:
            agent.terminate()
            agent.wait(timeout=5)


@pytest.mark.parametrize("drop", ["disconnect-after-backup", "disconnect-after-publish"])
def test_standard_v3_replacement_recovers_a_lost_reply_and_later_offline_edit(host, drop):
    import paramiko
    (host / "disable-posix-rename").touch()
    remote = host / "remote" / "中文 paper"
    original = (remote / "main.tex").read_bytes()
    with ssh_client.connect("paper-direct") as sftp:
        source = import_project(sftp, "paper-direct", "/中文 paper")
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        # Standard SFTP can create a new destination without an extension.
        (source / "new 图.png").write_bytes(b"\x00new")
        mirror.sync()
        assert (remote / "new 图.png").read_bytes() == b"\x00new"
        (source / "main.tex").write_bytes(b"saved before interruption")
        (host / drop).touch()
        with pytest.raises((EOFError, OSError, paramiko.SSHException)):
            mirror.sync(force=True)
        assert mirror.transfer.exists()
        if drop == "disconnect-after-backup":
            assert not (remote / "main.tex").exists()
        else:
            assert (remote / "main.tex").read_bytes() == b"saved before interruption"
        backups = list(remote.glob(".omnitex-transfer-*-original.nexttex-tmp"))
        assert len(backups) == 1 and backups[0].read_bytes() == original
    (source / "main.tex").write_bytes(b"later offline draft")
    with ssh_client.connect("paper-direct") as reconnected:
        mirror = Mirror(source.parent)
        mirror.attach(reconnected)
        mirror.sync(force=True)
        assert not mirror.conflicts
        assert not mirror.transfer.exists()
    assert (remote / "main.tex").read_bytes() == b"later offline draft"
    assert not list(remote.glob(".omnitex-transfer-*"))


@pytest.mark.parametrize("same_as_original", [False, True])
def test_standard_v3_never_clobbers_a_concurrently_recreated_destination(host, same_as_original):
    from server.ssh_sync import Changed
    (host / "disable-posix-rename").touch()
    remote = host / "remote" / "中文 paper"
    original = (remote / "main.tex").read_bytes()
    concurrent = original if same_as_original else b"external recreation"
    with ssh_client.connect("paper-direct") as sftp:
        source = import_project(sftp, "paper-direct", "/中文 paper")
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        (source / "main.tex").write_bytes(b"local draft")
        (host / "recreate-before-publish").write_bytes(concurrent)
        with pytest.raises(Changed):
            mirror.sync(force=True)
        assert (remote / "main.tex").read_bytes() == concurrent
        assert (source / "main.tex").read_bytes() == b"local draft"
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        mirror.sync(force=True)
        conflict = mirror.conflicts["main.tex"]
        archive = source.parent / "conflicts" / conflict["id"]
        assert (archive / "local").read_bytes() == b"local draft"
        assert (archive / "remote").read_bytes() == concurrent
        assert (archive / "before-replacement").read_bytes() == original
        mirror.resolve(conflict["id"], "local")
        assert (remote / "main.tex").read_bytes() == b"local draft"
        assert not list(remote.glob(".omnitex-transfer-*"))


@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("direction", ["push", "pull"])
def test_final_writer_before_move_is_preserved_in_both_directions(host, monkeypatch, direction, operation):
    from server.ssh_sync import Changed
    remote = host / "remote" / "中文 paper" / "main.tex"
    late = b"normal save immediately before the actual move"
    with ssh_client.connect("paper-direct") as sftp:
        source = import_project(sftp, "paper-direct", "/中文 paper")
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        local = source / "main.tex"
        edited, destination = (local, remote) if direction == "push" else (remote, local)
        if operation == "delete":
            edited.unlink()
        else:
            edited.write_bytes(b"initiating edit")
        if direction == "push":
            (host / "edit-before-backup").write_bytes(late)
        else:
            rename = os.rename
            def arrive(src, dst):
                if Path(src) == local and str(dst).endswith("-original.nexttex-tmp"):
                    local.write_bytes(late)
                return rename(src, dst)
            monkeypatch.setattr(os, "rename", arrive)
        with pytest.raises(Changed):
            mirror.sync(force=True)
        mirror.sync(force=True)
        record = mirror.conflicts["main.tex"]
        archive = source.parent / "conflicts" / record["id"]
        assert destination.read_bytes() == late
        assert (archive / ("remote" if direction == "push" else "local")).read_bytes() == late
        second = archive / ("local" if direction == "push" else "remote")
        if operation == "delete":
            assert not second.exists()
        else:
            assert second.read_bytes() == b"initiating edit"


@pytest.mark.parametrize("choose", ["remote", "local"])
def test_excluded_remote_directory_blocks_partial_deletion_and_can_be_resolved(host, choose):
    import shutil
    remote = host / "remote" / "中文 paper"
    chapter = remote / "chapter"
    (chapter / ".git").mkdir(parents=True)
    (chapter / ".git/fixture-readme").write_text("retained")
    (chapter / "article.tex").write_text("paper")
    with ssh_client.connect("paper-direct") as sftp:
        source = import_project(sftp, "paper-direct", "/中文 paper")
        mirror = Mirror(source.parent)
        mirror.attach(sftp)
        shutil.rmtree(source / "chapter")
        mirror.sync(force=True)
        assert (chapter / "article.tex").read_text() == "paper"
        record = mirror.conflicts["chapter"]
        assert record["protected"] and "excluded entries" in mirror.status("p", "conflict", 1)["message"]
        mirror.resolve(record["id"], choose)
        mirror.sync(force=True)
        assert not mirror.conflicts
        assert mirror.pending() == 0
        assert (chapter / ".git/fixture-readme").read_text() == "retained"
        assert (source / "chapter").is_dir()
        if choose == "remote":
            assert (source / "chapter/article.tex").read_text() == "paper"
        else:
            assert not (chapter / "article.tex").exists()
            assert "Kept the remote folder chapter" in mirror.status("p", "synced", 0)["message"]
