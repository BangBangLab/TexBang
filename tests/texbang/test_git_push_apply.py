"""A push must leave the same tree Git received, or keep the writer's tree intact."""

import asyncio
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from server import git_ssh_sync as sync


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Owner", "-c", "user.email=owner@example.org", *args], cwd=root
    ).strip()


@pytest.fixture
def push(tmp_path):
    root = tmp_path / "paper"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.tex").write_bytes(b"before\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    snapshot = sync.RepoSnapshot("paper", root, "main", git(root, "rev-parse", "HEAD").decode())
    client = tmp_path / "client"
    git(tmp_path, "clone", "-q", str(root), str(client))
    (client / "a.tex").write_bytes(b"hello\r\nworld\n")
    (client / "a.tex").chmod(0o755)
    (client / "new.tex").write_bytes(b"received\r\n")
    git(client, "add", ".")
    git(client, "commit", "-qm", "change")
    context = sync.GitSyncContext(lambda _: None, lambda _: None, tmp_path)
    stage = SimpleNamespace(bare_dir=client, current_branch_head=lambda: git(client, "rev-parse", "HEAD").decode())
    return root, lambda: asyncio.run(sync.apply_pushed_commit(snapshot, stage, SimpleNamespace(id="owner"), context))


def test_push_keeps_bytes_and_executable_bit(push):
    root, apply = push
    apply()
    assert (root / "a.tex").read_bytes() == b"hello\r\nworld\n"
    assert (root / "a.tex").stat().st_mode & 0o111
    assert not git(root, "status", "--porcelain")


def test_push_keeps_a_mode_only_change(push):
    root, apply = push
    client = root.parent / "client"
    (client / "a.tex").write_bytes(b"before\n")
    git(client, "commit", "-qam", "keep only the executable change")
    apply()
    assert (root / "a.tex").read_bytes() == b"before\n"
    assert (root / "a.tex").stat().st_mode & 0o111
    assert not git(root, "status", "--porcelain")


def test_push_can_turn_a_tracked_file_into_a_subdirectory(push):
    root, apply = push
    client = root.parent / "client"
    (client / "a.tex").unlink()
    (client / "a.tex").mkdir()
    (client / "a.tex" / "part.tex").write_bytes(b"chapter")
    git(client, "add", "-A")
    git(client, "commit", "-qm", "split into chapters")
    apply()
    assert (root / "a.tex" / "part.tex").read_bytes() == b"chapter"
    assert not git(root, "status", "--porcelain")


def test_ref_failure_restores_index_and_files(push, monkeypatch):
    root, apply = push
    original_head = git(root, "rev-parse", "HEAD")
    run = sync._git

    def fail_update(repo, *args, **kwargs):
        if args[0] == "update-ref":
            raise sync.GitSyncError("reference changed")
        return run(repo, *args, **kwargs)

    monkeypatch.setattr(sync, "_git", fail_update)
    with pytest.raises(sync.GitSyncError, match="reference changed"):
        apply()
    assert git(root, "rev-parse", "HEAD") == original_head
    assert (root / "a.tex").read_bytes() == b"before\n"
    assert not (root / "new.tex").exists()
    assert not git(root, "status", "--porcelain")


@pytest.mark.parametrize("late", [False, True])
def test_push_preserves_web_create_and_rolls_back(push, monkeypatch, late):
    root, apply = push
    original_head = git(root, "rev-parse", "HEAD")
    target = root / "new.tex"
    if late:
        link = sync.os.link

        def race(src, dst, **kwargs):
            if Path(dst) == target:
                target.write_bytes(b"browser")
            return link(src, dst, **kwargs)

        monkeypatch.setattr(sync.os, "link", race)
    else:
        target.write_bytes(b"browser")
    with pytest.raises(sync.GitSyncError):
        apply()
    assert target.read_bytes() == b"browser"
    assert (root / "a.tex").read_bytes() == b"before\n"
    assert git(root, "rev-parse", "HEAD") == original_head
    assert not git(root, "diff", "--cached")
