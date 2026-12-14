"""Direct unit tests for sandboxed Poppler wrappers and multi-user bwrap policy."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from nexttex import poppler, sandbox


def test_find_tool_respects_dynamic_shutil_which_monkeypatch(monkeypatch):
    calls: list[str] = []

    def fake_which(name: str):
        calls.append(name)
        return f"/custom/bin/{name}"

    monkeypatch.setattr(poppler, "ensure_tex_on_path", lambda: None)
    monkeypatch.setattr("shutil.which", fake_which)
    assert poppler.find_tool("pdftotext") == "/custom/bin/pdftotext"
    assert calls == ["pdftotext"]


def test_read_bbox_xml_without_runner_calls_read_pdf_text(tmp_path: Path, monkeypatch):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    xml = '<html xmlns="http://www.w3.org/1999/xhtml"><body><doc><page width="612" height="792"><word xMin="1" yMin="2" xMax="3" yMax="4">Hi</word></page></doc></body></html>'

    seen: list[tuple[Path, bool]] = []

    def fake_read_pdf_text(path: Path, **kwargs):
        seen.append((path, bool(kwargs.get("bbox_layout"))))
        return xml

    monkeypatch.setattr(poppler, "read_pdf_text", fake_read_pdf_text)
    root = poppler.read_bbox_xml(pdf)
    assert root is not None
    assert seen == [(pdf, True)]


def test_read_bbox_xml_handles_missing_and_malformed_xml(tmp_path: Path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    assert poppler.read_bbox_xml(pdf, runner=lambda _argv: None) is None
    assert poppler.read_bbox_xml(pdf, runner=lambda _argv: "<broken") is None


def test_run_poppler_scrubs_secrets_and_passes_sandbox_flags(tmp_path: Path, monkeypatch):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-poppler-test")
    captured: dict = {}

    def fake_wrap(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return argv, kwargs.get("env")

    monkeypatch.setattr(poppler, "wrap_command", fake_wrap)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="Pages: 3\n", stderr=""),
    )

    done = poppler.run_poppler(["pdfinfo", str(pdf)], ro_paths=[tmp_path], workdir=tmp_path)
    assert done is not None and done.returncode == 0
    assert captured["kwargs"]["allow_network"] is False
    assert captured["kwargs"]["readonly_workdir"] is True
    assert "OPENAI_API_KEY" not in (captured["kwargs"]["env"] or {})


def test_poppler_parsers_pdfinfo_and_pdfimages():
    info = poppler.parse_pdfinfo("Title: Demo\nPages: 12\nPage size: 612 x 792 pts (letter)\n")
    assert info["Title"] == "Demo"
    assert info["Pages"] == "12"

    rows = poppler.parse_image_rows(
        "page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\n"
        "--------------------------------------------------------------------------------------------\n"
        "   1     0 image    1200    800  rgb     3   8  image  no         7  0   300   300  120K  4.2%\n"
    )
    assert len(rows) == 1
    assert rows[0]["page"] == "1"
    assert rows[0]["x-ppi"] == "300"


def test_sandbox_append_project_masks_hides_git_credentials_and_multiuser_fails_closed(
    tmp_path: Path, monkeypatch
):
    git_dir = tmp_path / ".git"
    (git_dir / "hooks").mkdir(parents=True)
    (git_dir / "config").write_text("[core]\n", encoding="utf-8")
    creds = git_dir / ".texbang-credentials"
    creds.write_text("https://x-access-token:secret@github.com\n", encoding="utf-8")

    cmd: list[str] = []
    sandbox.append_project_masks(cmd, tmp_path)
    assert "--ro-bind" in cmd
    idx = [i for i, tok in enumerate(cmd) if tok == str(creds)]
    assert idx and cmd[idx[0] - 1] == "/dev/null"

    # Multi-user auto mode on Linux fails closed when bwrap is unavailable.
    monkeypatch.setattr(sandbox.sys, "platform", "linux")
    monkeypatch.setattr(
        sandbox,
        "probe_sandbox",
        lambda mode=None: sandbox.SandboxStatus(
            mode=mode or "strict",
            active=False,
            available=False,
            bwrap_path=None,
            version=None,
            reason="bwrap missing",
        ),
    )
    with pytest.raises(sandbox.SandboxUnavailableError):
        sandbox.resolve_bwrap_policy(mode="auto", multiuser=True, running_root=False)
