"""Regression tests for Milestone 4 (P2) server and platform consolidation."""

from __future__ import annotations

from pathlib import Path
import pytest

from nexttex.atomic import NotAFile, atomic_temp_path
from nexttex.auth import RateLimiter
from nexttex import tools
from texbang.agent_gateway import AgentGatewayError
from texbang.auth_service import AuthError
from texbang.git_ssh_service import GitSshError
from texbang.models import TexBangError
from texbang.paths import ensure_private_dir
from texbang.project_service import ProjectError
from texbang.ssh_service import SshConfigError
from texbang.web_agent_manager import WebAgentError


def test_all_domain_errors_inherit_from_texbang_error():
    for cls in (AuthError, ProjectError, SshConfigError, GitSshError, AgentGatewayError):
        err = cls("boom", status=409)
        assert isinstance(err, TexBangError)
        assert err.status == 409
    web_err = WebAgentError("nope", status=403)
    assert isinstance(web_err, TexBangError)
    assert web_err.status == 403


def test_atomic_temp_path_commits_and_cleans_up(tmp_path: Path):
    target = tmp_path / "out.bin"
    with atomic_temp_path(target, mode=0o600, durable=True) as tmp:
        tmp.write_bytes(b"payload")
        assert not target.exists()
    assert target.read_bytes() == b"payload"
    assert list(tmp_path.iterdir()) == [target]

    with pytest.raises(RuntimeError):
        with atomic_temp_path(target) as tmp:
            tmp.write_bytes(b"corrupt")
            raise RuntimeError("abort")
    assert target.read_bytes() == b"payload"
    assert list(tmp_path.iterdir()) == [target]

    folder = tmp_path / "dir"
    folder.mkdir()
    with pytest.raises(NotAFile):
        with atomic_temp_path(folder):
            pass


def test_unified_rate_limiter_backoff_and_reset():
    now = [1000.0]
    limiter = RateLimiter(
        max_delay=4.0,
        reset_after=60.0,
        grace_count=1,
        base_delay=0.25,
        clock=lambda: now[0],
    )
    assert limiter.note_failure("ip1") == 0.0
    assert limiter.note_failure("ip1") == 0.25
    assert limiter.note_failure("ip1") == 0.5
    assert limiter.delay_for("ip1") == 0.5
    now[0] += 61.0
    assert limiter.delay_for("ip1") == 0.0
    assert limiter.failure_count("ip1") == 0


def test_tools_read_config_and_find_executable(tmp_path: Path):
    (tmp_path / "config.json").write_text('{"tex": "/opt/tex"}', encoding="utf-8")
    assert tools.read_config_json(tmp_path) == {"tex": "/opt/tex"}
    assert tools.read_config_json(tmp_path / "missing") == {}

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "latexdiff.bat"
    exe.write_text("@echo off\n", encoding="utf-8")
    assert tools.find_executable_in_dir(bin_dir, "latexdiff") == str(exe)


def test_ensure_private_dir_creates_dir(tmp_path: Path):
    created = ensure_private_dir(tmp_path / "nested" / "secret")
    assert created.is_dir()
