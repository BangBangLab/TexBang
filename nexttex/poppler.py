"""Centralized, sandboxed Poppler tool runners and parsers.

Wraps `pdftocairo`, `pdfinfo`, `pdfimages`, `pdftotext`, and `pdffonts` behind a
single interface that strips host secrets from the environment and runs inside
`nexttex.sandbox.wrap_command` with no network access.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Callable, Iterable
import xml.etree.ElementTree as ET

from .childenv import without_secrets
from .sandbox import SandboxUnavailableError, is_under_system_usr, wrap_command
from .tools import ensure_tex_on_path

#: Under this, a raster image is a screenshot rather than a figure.
LOW_PPI = 150
TOOL_TIMEOUT = 30


def find_tool(
    name: str,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    """Locate a Poppler binary, refreshing PATH for TeX/Poppler installs when default."""
    if which is None:
        ensure_tex_on_path()
        return shutil.which(name)
    return which(name)


def _pdf_ro_dirs(pdf: Path) -> list[Path]:
    dirs = [pdf.parent]
    try:
        resolved_parent = pdf.resolve().parent
        if resolved_parent != pdf.parent:
            dirs.append(resolved_parent)
    except OSError:
        pass
    return dirs


def run_poppler(
    argv: list[str],
    *,
    ro_paths: Iterable[Path | str] = (),
    rw_paths: Iterable[Path | str] = (),
    workdir: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = TOOL_TIMEOUT,
    text: bool = True,
    sandboxed: bool = True,
    raise_errors: bool = False,
) -> subprocess.CompletedProcess | None:
    """Execute a Poppler command inside `bwrap` (when active) with scrubbed env."""
    if not argv:
        return None
    base_env = without_secrets(os.environ) if env is None else dict(env)
    rw_list = [Path(p) for p in rw_paths]
    ro_list = [Path(p) for p in ro_paths]
    cwd = workdir if workdir is not None else (rw_list[0] if rw_list else (ro_list[0] if ro_list else Path.cwd()))

    run_argv = list(argv)
    run_env: dict[str, str] | None = base_env
    if sandboxed:
        exe_path = Path(argv[0])
        if not exe_path.is_absolute():
            found = shutil.which(argv[0], path=base_env.get("PATH"))
            if found:
                exe_path = Path(found)
        # Real Poppler binaries live under `/usr`; test stubs may be Python scripts under `/tmp`.
        need_python = exe_path.is_absolute() and not is_under_system_usr(exe_path)
        try:
            run_argv, run_env = wrap_command(
                argv,
                rw_paths=rw_list,
                ro_paths=ro_list,
                workdir=cwd,
                env=base_env,
                allow_network=False,
                include_python=need_python,
                mask_project_dirs=False,
                readonly_workdir=not rw_list,
            )
        except SandboxUnavailableError:
            if raise_errors:
                raise
            return None

    try:
        if text:
            return subprocess.run(
                run_argv,
                cwd=cwd,
                env=run_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        return subprocess.run(
            run_argv,
            cwd=cwd,
            env=run_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.SubprocessError, OSError):
        if raise_errors:
            raise
        return None


def pdf_to_svg(
    pdf: Path,
    out_svg: Path,
    *,
    page: int = 1,
    cairo: str | None = None,
    which: Callable[[str], str | None] | None = None,
    env: dict[str, str] | None = None,
    timeout: int = TOOL_TIMEOUT,
    raise_errors: bool = False,
) -> Path | None:
    """Render one page of `pdf` to `out_svg` via sandboxed `pdftocairo -svg`."""
    binary = cairo or find_tool("pdftocairo", which=which)
    if not binary:
        return None
    out_dir = out_svg.parent
    argv = [binary, "-svg", "-f", str(page), "-l", str(page), str(pdf), str(out_svg)]
    done = run_poppler(
        argv,
        ro_paths=_pdf_ro_dirs(pdf),
        rw_paths=[out_dir],
        workdir=out_dir,
        env=env,
        timeout=timeout,
        text=False,
        raise_errors=raise_errors,
    )
    if done is None or done.returncode != 0 or not out_svg.is_file():
        return None
    return out_svg


def pdf_to_png(
    pdf: Path,
    out_stem: Path,
    *,
    dpi: int = 200,
    page: int = 1,
    transparent: bool = False,
    cairo: str | None = None,
    which: Callable[[str], str | None] | None = None,
    env: dict[str, str] | None = None,
    timeout: int = TOOL_TIMEOUT,
    raise_errors: bool = False,
) -> Path | None:
    """Render one page of `pdf` to `<out_stem>.png` via sandboxed `pdftocairo -png`."""
    binary = cairo or find_tool("pdftocairo", which=which)
    if not binary:
        return None
    out_dir = out_stem.parent
    argv = [binary, "-png", "-singlefile"]
    if transparent:
        argv.append("-transp")
    argv.extend(["-f", str(page), "-l", str(page), "-r", str(dpi), str(pdf), str(out_stem)])
    done = run_poppler(
        argv,
        ro_paths=_pdf_ro_dirs(pdf),
        rw_paths=[out_dir],
        workdir=out_dir,
        env=env,
        timeout=timeout,
        text=False,
        raise_errors=raise_errors,
    )
    out_png = Path(f"{out_stem}.png")
    if done is None or done.returncode != 0 or not out_png.is_file():
        return None
    return out_png


def run_pdf_tool(
    tool: str,
    args: list[str],
    pdf: Path,
    *,
    timeout: int = TOOL_TIMEOUT,
) -> str | None:
    """Run a read-only Poppler inspection tool against `pdf` and return stdout or None."""
    binary = find_tool(tool)
    if not binary:
        return None
    ro_dirs = _pdf_ro_dirs(pdf)
    done = run_poppler(
        [binary, *args],
        ro_paths=ro_dirs,
        workdir=ro_dirs[0],
        timeout=timeout,
        text=True,
    )
    if done is None or done.returncode != 0:
        return None
    return done.stdout


def run_pdffonts(pdf: Path) -> str | None:
    return run_pdf_tool("pdffonts", [str(pdf)], pdf)


def run_pdfimages(pdf: Path) -> str | None:
    return run_pdf_tool("pdfimages", ["-list", str(pdf)], pdf)


def run_pdfinfo(pdf: Path) -> str | None:
    return run_pdf_tool("pdfinfo", [str(pdf)], pdf)


def read_pdf_text(
    pdf: Path,
    *,
    layout: bool = False,
    bbox_layout: bool = False,
    first_page: int | None = None,
    last_page: int | None = None,
    timeout: int = TOOL_TIMEOUT,
) -> str | None:
    """Extract text (or `-bbox-layout` XML) from `pdf` via sandboxed `pdftotext`."""
    args: list[str] = []
    if bbox_layout:
        args.extend(["-bbox-layout", "-enc", "UTF-8"])
    elif layout:
        args.append("-layout")
    if first_page is not None:
        args.extend(["-f", str(first_page)])
    if last_page is not None:
        args.extend(["-l", str(last_page)])
    args.extend([str(pdf), "-"])
    return run_pdf_tool("pdftotext", args, pdf, timeout=timeout)


def parse_pdfinfo(output: str) -> dict[str, str]:
    """Parse `pdfinfo`'s `Key: value` lines into a dictionary."""
    out: dict[str, str] = {}
    for line in (output or "").splitlines():
        key, colon, value = line.partition(":")
        if colon:
            out[key.strip()] = value.strip()
    return out


def pdf_page_count(pdf: Path, info: str | None = None) -> int | None:
    """Return the integer page count of `pdf` from `pdfinfo`, or None."""
    raw = run_pdfinfo(pdf) if info is None else info
    try:
        return int(parse_pdfinfo(raw or "").get("Pages", "").split()[0])
    except (IndexError, ValueError):
        return None


def parse_table(output: str) -> tuple[list[str], list[list[str]]]:
    """Parse a Poppler dashed-header table into `(headers, rows)`."""
    lines = [line for line in (output or "").splitlines() if line.strip()]
    if len(lines) < 2 or not lines[1].startswith("-"):
        return [], []
    return lines[0].split(), [line.split() for line in lines[2:]]


def parse_image_rows(output: str) -> list[dict[str, str]]:
    """Parse `pdfimages -list` rows keyed by header column names."""
    header, rows = parse_table(output)
    return [dict(zip(header, tokens)) for tokens in rows if len(tokens) == len(header)]


def list_pdf_images(pdf: Path) -> list[dict[str, str]] | None:
    """Run `pdfimages -list` and return parsed rows, or None when unavailable."""
    raw = run_pdfimages(pdf)
    return parse_image_rows(raw) if raw is not None else None


def read_bbox_xml(
    pdf: Path,
    *,
    runner: Callable[[list[str]], str | None] | None = None,
) -> ET.Element | None:
    """Run `pdftotext -bbox-layout -enc UTF-8` and return the parsed XML root."""
    if runner is not None:
        raw = runner(["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(pdf), "-"])
    else:
        raw = read_pdf_text(pdf, bbox_layout=True)
    if not raw:
        return None
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        return None
