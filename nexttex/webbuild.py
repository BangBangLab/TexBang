"""Build and serve an immutable, offline ar5iv website from a project snapshot."""

from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

from fontTools import subset
from fontTools.ttLib import TTFont

from . import paperhtml, webmap
from .childenv import without_secrets
from .paths import SOURCE_ROOT, workspace
from .project import Project, ignored_directory, is_ours


BUILD_CONFIG = SOURCE_ROOT / "deploy"
FONTS = SOURCE_ROOT / "offline-fonts"
BINDINGS = SOURCE_ROOT / "ar5iv-bindings"
MAX_CACHED_BUILDS = 5
_BUILD_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def runtime_dir() -> Path:
    return workspace() / ".omnitex" / "runtime"
CJK = re.compile(r"[\u2e80-\u312f\u31a0-\u31ef\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U000323af]")
slots = asyncio.Semaphore(2)
SITE_HEADERS = {
    "Cache-Control": "private, max-age=31536000, immutable",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'none'; style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}
EMBED_HEADERS = {
    **SITE_HEADERS,
    "Content-Security-Policy": SITE_HEADERS["Content-Security-Policy"].replace(
        "frame-ancestors 'none'", "frame-ancestors 'self'"),
    "X-Frame-Options": "SAMEORIGIN",
}
# Archived TeX snapshots can acquire a newer reader presentation at the same URL.
# Fonts, images and the pinned ar5iv stylesheet remain content-addressed site assets.
READER_CACHE = {"Cache-Control": "private, no-cache"}


class BuildError(Exception):
    pass


class SourceChanged(BuildError):
    pass


def managed_root() -> Path:
    return workspace() / "projects"


def store(project_id: str) -> Path:
    return workspace() / ".omnitex" / "web-builds" / project_id


def _manifest(project: Project) -> dict[Path, tuple[int, int, int]]:
    files = {}
    for parent, dirs, names in os.walk(project.root):
        here = Path(parent)
        dirs[:] = sorted(d for d in dirs if d not in project.config.exclude
                         and d != ".omnitex" and not (here / d).is_symlink()
                         and here / d != project.build_dir and not ignored_directory(here / d))
        for name in sorted(names):
            path = here / name
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and not is_ours(name) and name not in project.config.exclude:
                files[path.relative_to(project.root)] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return files


def _snapshot(project: Project, directory: Path, digest) -> dict[Path, bytes]:
    try:
        files = _manifest(project)
        sources = {}
        for relative in files:
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            checksum = hashlib.sha256()
            with (project.root / relative).open("rb") as source, target.open("wb") as copy:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    copy.write(block)
                    checksum.update(block)
            digest.update(os.fsencode(relative) + b"\0" + checksum.digest())
            if webmap.source_candidate(relative):
                sources[relative] = checksum.digest()
        if files == _manifest(project):
            return sources
    except FileNotFoundError:
        pass
    raise SourceChanged("Files changed while the paper was being copied. Build it again.")


def format_cache_dir() -> Path:
    """Shared format cache for latexml_oxide (TeX Live format dumps only)."""
    return workspace() / ".omnitex" / "cache" / "latexml"


def converter_binary() -> Path:
    """Resolve the latexml_oxide binary across env override, managed runtime, and system PATH."""
    for env_name in ("TEXBANG_LATEXML_OXIDE", "NEXTTEX_LATEXML_OXIDE"):
        raw = (os.environ.get(env_name) or "").strip()
        if raw:
            candidate = Path(raw)
            if candidate.is_file():
                return candidate
    managed = runtime_dir() / "oxide/usr/bin/latexml_oxide"
    if managed.is_file():
        return managed
    found = shutil.which("latexml_oxide")
    if found:
        return Path(found)
    for system_path in (Path("/usr/local/bin/latexml_oxide"), Path("/usr/bin/latexml_oxide")):
        if system_path.is_file():
            return system_path
    return managed


def converter_environment() -> dict[str, str]:
    env = without_secrets(os.environ)
    env["LATEXML_DISABLE_SHELL_ESCAPE"] = "1"
    cache = format_cache_dir()
    try:
        cache.mkdir(parents=True, exist_ok=True)
        env.setdefault("LATEXML_FORMAT_CACHE", str(cache))
    except OSError:
        pass
    texlive = runtime_dir() / "texlive"
    if (texlive / "texmf-dist/web2c/texmf.cnf").is_file():
        # The converter is in a separate tree from TeX Live's executables.
        env.update(TEXMFROOT=str(texlive), TEXMFDIST=str(texlive / "texmf-dist"),
                   TEXMFCNF=os.pathsep.join(map(str, (texlive, texlive / "texmf-dist/web2c"))))
    return env


def _convert(main: Path, snapshot: Path, site: Path, profile: list[str],
             stop: threading.Event | None = None) -> str:
    destination = site / "index.html"
    binary = converter_binary()
    # Request source locations only in the producer that keeps the raw log private.
    command = [str(binary), *profile, "--source-map", "--nocache",
               f"--path={main.parent}", f"--path={snapshot}", f"--path={BINDINGS}",
               f"--source={main.name}", f"--dest={destination}",
               f"--log={snapshot.parent / 'source-map.log'}"]
    log = snapshot.parent / "conversion.log"
    from nexttex.sandbox import SandboxUnavailableError, wrap_command

    conv_env = converter_environment()
    rw_paths: list[Path] = [site, snapshot.parent]
    cache_path = conv_env.get("LATEXML_FORMAT_CACHE")
    if cache_path:
        rw_paths.append(Path(cache_path))

    try:
        run_cmd, run_env = wrap_command(
            command,
            rw_paths=rw_paths,
            ro_paths=[main.parent, snapshot, BINDINGS, runtime_dir()],
            workdir=main.parent,
            env=conv_env,
            allow_network=False,
            include_python=False,
            readonly_workdir=True,
        )
    except SandboxUnavailableError as exc:
        raise BuildError(str(exc)) from exc
    try:
        with log.open("wb") as output:
            process = subprocess.Popen(run_cmd, cwd=main.parent, env=run_env, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 2710
            while process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or (stop and stop.is_set()):
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                    raise BuildError("HTML conversion exceeded 45 minutes." if remaining <= 0
                                     else "The project has closed.")
                try:
                    process.wait(timeout=min(remaining, 0.5) if stop else remaining)
                except subprocess.TimeoutExpired:
                    pass
    except FileNotFoundError as exc:
        raise BuildError("The HTML converter (latexml_oxide) is not installed on this server.") from exc
    with log.open("rb") as output:
        output.seek(max(0, log.stat().st_size - 16000))
        detail = output.read().decode("utf-8", errors="replace").strip()
    # Converter diagnostics can quote the manuscript and machine paths. Report
    # its counts; both full logs stay in the temporary working directory.
    summaries = re.findall(r"^Conversion (?:complete|failed): (.+)$", detail, re.MULTILINE)
    counts = re.findall(r"\b[1-9][0-9]* (?:fatal errors?|errors?|warnings?|missing files?|undefined macros?)\b",
                        summaries[-1]) if summaries else []
    verdict = "; ".join(counts)
    if process.returncode or not destination.is_file():
        if verdict:
            raise BuildError(verdict)
        if not binary.is_file():
            raise BuildError("The HTML converter (latexml_oxide) is not installed on this server.")
        raise BuildError("The HTML converter could not produce a page.")
    if not (snapshot.parent / "source-map.log").is_file():
        raise BuildError("The HTML converter did not return its source locations.")
    return verdict


class _PageResources(HTMLParser):
    """Verify render-time resources without treating bibliography hyperlinks as assets."""

    def __init__(self, page: Path, site: Path):
        super().__init__()
        self.page = page
        self.site = site

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in {"img", "script", "source"}:
            url = attributes.get("src")
        elif tag == "link" and "stylesheet" in (attributes.get("rel") or "").split():
            url = attributes.get("href")
        else:
            return
        if not url or url.startswith("data:"):
            return
        target = urlsplit(url)
        path = (self.page.parent / unquote(target.path)).resolve()
        if target.scheme or target.netloc or not path.is_relative_to(self.site) or not path.is_file():
            raise BuildError(f"The exported page needs an unavailable offline resource: {url}")


def _pack(site: Path, archive: Path, profile: list[str]) -> None:
    font_styles = [arg.removeprefix("--css=") for arg in profile
                   if arg.startswith("--css=") and arg.endswith("/ar5iv-fonts.min.css")]
    fonts = site / "omnitex-fonts"
    fonts.mkdir()
    chinese = set()
    for page in site.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        prefix = os.path.relpath(fonts, page.parent)
        characters = set(CJK.findall(html))
        chinese.update(characters)
        for url in font_styles:
            html = html.replace(url, prefix + "/fonts.css")
        if characters:
            html = html.replace("</head>", f'<link rel="stylesheet" href="{prefix}/cjk.css"></head>', 1)
        page.write_text(paperhtml.render(html, page=page.relative_to(site).as_posix()), encoding="utf-8")
    for asset in FONTS.iterdir():
        if asset.name.startswith("cjk") and not chinese:
            continue
        if asset.name == "cjk-sc.otf":
            with TTFont(asset) as font:
                glyphs = subset.Subsetter()
                glyphs.populate(text="".join(sorted(chinese)))
                glyphs.subset(font)
                font.save(fonts / asset.name)
        else:
            shutil.copyfile(asset, fonts / asset.name)
    for page in site.rglob("*.html"):
        parser = _PageResources(page, site)
        parser.feed(page.read_text(encoding="utf-8"))
        parser.close()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as zipped:
        for file in sorted(site.rglob("*")):
            if file.is_file() and not file.is_symlink():
                relative = file.relative_to(site)
                if file.parent != fonts or file.suffix not in {".css", ".woff2", ".otf"}:
                    zipped.write(file, relative)
                elif file.suffix == ".css":
                    # Browsers can reject file:// webfonts opened from another local file.
                    # Inline them in the ZIP stylesheet, while serving cacheable files online.
                    def inline_font(match):
                        font = fonts / match[1]
                        mime = "font/woff2" if font.suffix == ".woff2" else "font/otf"
                        encoded = base64.b64encode(font.read_bytes()).decode("ascii")
                        return f"url('data:{mime};base64,{encoded}')"
                    css = re.sub(r"url\('([a-z0-9-]+\.(?:otf|woff2))'\)", inline_font, file.read_text())
                    zipped.writestr(relative.as_posix(), css)


def build(project: Project, main: Path, stop: threading.Event | None = None) -> str:
    relative = main.relative_to(project.root)
    directory = store(project.id)
    directory.mkdir(parents=True, exist_ok=True)
    profile = (BUILD_CONFIG / "ar5iv-profile.json").read_bytes()
    # Changes to conversion policy or font assets must invalidate cached sites.
    stamp = (BUILD_CONFIG / "fonts.sha256").read_bytes()
    # Earlier producers can read the same profile, but their sites have no
    # private source map. Leave those immutable URLs in their own generation.
    digest = hashlib.sha256(b"OmniTex-web-5\0oxide-0.8.0\0" + profile + stamp + os.fsencode(relative) + b"\0")
    digest.update(paperhtml.VERSION.encode() + b"\0")
    for binding in sorted(BINDINGS.iterdir()):
        digest.update(os.fsencode(binding.name) + b"\0" + binding.read_bytes())
    with tempfile.TemporaryDirectory(dir=directory, prefix=".building-") as temporary:
        stage = Path(temporary)
        snapshot = stage / "source"
        snapshot.mkdir()
        source_inputs = _snapshot(project, snapshot, digest)
        if stop and stop.is_set():
            raise BuildError("The project has closed.")
        final = directory / digest.hexdigest()
        if (final / "website.zip").is_file():
            return final.name
        if not (snapshot / relative).is_file():
            raise BuildError("The selected document is outside the project snapshot.")
        published = stage / "published"
        site = published / "site"
        site.mkdir(parents=True)
        options = json.loads(profile)
        warnings = _convert(snapshot / relative, snapshot, site, options, stop)
        webmap.publish(stage, published, final.name, relative.as_posix(), source_inputs)
        (published / "warnings.txt").write_text(warnings, encoding="utf-8")
        _pack(site, published / "website.zip", options)
        (published / paperhtml.VERSION).touch()
        try:
            published.rename(final)
        except OSError as error:
            if error.errno not in {errno.EEXIST, errno.ENOTEMPTY} or not (final / "website.zip").is_file():
                raise
        _prune_old_builds(directory, keep_id=final.name)
        return final.name


def _prune_old_builds(directory: Path, *, keep_id: str = "", limit: int = MAX_CACHED_BUILDS) -> None:
    """Keep active latest-pointer builds plus the `limit` most recent build directories."""
    pinned: set[str] = set()
    if keep_id:
        pinned.add(keep_id)
    latest_dir = directory / "latest"
    if latest_dir.is_dir():
        for pointer in latest_dir.iterdir():
            try:
                val = pointer.read_text(encoding="utf-8").strip()
                if _BUILD_HEX_RE.fullmatch(val):
                    pinned.add(val)
            except OSError:
                continue
    candidates: list[tuple[float, Path]] = []
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if not _BUILD_HEX_RE.fullmatch(entry.name) or not entry.is_dir():
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        candidates.append((mtime, entry))
    candidates.sort(key=lambda item: item[0], reverse=True)
    kept = 0
    for _mtime, entry in candidates:
        if entry.name in pinned:
            kept += 1
            continue
        if kept < limit:
            kept += 1
            continue
        shutil.rmtree(entry, ignore_errors=True)


def cleanup_store(project_id: str) -> None:
    """Remove all cached web-builds for a deleted project."""
    shutil.rmtree(store(project_id), ignore_errors=True)
