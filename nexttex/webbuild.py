"""Build and serve an immutable, offline ar5iv website from a project snapshot."""

from __future__ import annotations

import asyncio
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
from collections import OrderedDict
from pathlib import Path

from . import paperhtml, webassets, webdiagrams, webmap, webthesis, webworker
from .childenv import without_secrets
from .paths import SOURCE_ROOT, workspace
from .project import Project, ignored_directory, is_ours


BUILD_CONFIG = SOURCE_ROOT / "deploy"
FONTS = SOURCE_ROOT / "offline-fonts"
BINDINGS = SOURCE_ROOT / "ar5iv-bindings"
MAX_CACHED_BUILDS = 5
_BUILD_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_HASH_CACHE_LIMIT = 4096
_BINARY_LINK_SUFFIXES = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".eps", ".ps", ".tif", ".tiff"}
)

_ORIGINAL_POPEN = subprocess.Popen
_BUILD_CONTEXT = threading.local()
_FILE_HASH_LOCK = threading.Lock()
_FILE_HASH_CACHE: OrderedDict[tuple[str, int, int, int], bytes] = OrderedDict()


def runtime_dir() -> Path:
    return workspace() / ".omnitex" / "runtime"


def cache_root() -> Path:
    """Shared cache root for HTML conversion dumps, graphics, CJK fonts, and diagrams."""
    return workspace() / ".omnitex" / "cache"


def format_cache_dir() -> Path:
    """Shared format cache for latexml_oxide (TeX Live format dumps only)."""
    return cache_root() / "latexml"


def graphics_cache_dir() -> Path:
    """Persistent converted-graphics cache for latexml_oxide across builds."""
    return cache_root() / "latexml-graphics"


CJK = webassets.CJK_RE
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


def _hash_file_cached(path: Path, stamp: tuple[int, int, int]) -> bytes:
    """Compute SHA-256 of `path`, memoized by `(path, ino, size, mtime_ns)`."""
    key = (str(path), stamp[0], stamp[1], stamp[2])
    with _FILE_HASH_LOCK:
        hit = _FILE_HASH_CACHE.get(key)
        if hit is not None:
            _FILE_HASH_CACHE.move_to_end(key)
            return hit
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(block)
    digest = checksum.digest()
    with _FILE_HASH_LOCK:
        _FILE_HASH_CACHE[key] = digest
        if len(_FILE_HASH_CACHE) > _HASH_CACHE_LIMIT:
            _FILE_HASH_CACHE.popitem(last=False)
    return digest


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


def _snapshot(project: Project, directory: Path, digest, *,
              digests: dict[Path, bytes] | None = None) -> dict[Path, bytes]:
    try:
        files = _manifest(project)
        sources = {}
        for relative, stamp in files.items():
            src = project.root / relative
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if relative.suffix.lower() in _BINARY_LINK_SUFFIXES:
                file_digest = _hash_file_cached(src, stamp)
                webassets.link_or_copy(src, target)
            else:
                checksum = hashlib.sha256()
                with src.open("rb") as source, target.open("wb") as copy:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        copy.write(block)
                        checksum.update(block)
                file_digest = checksum.digest()
            digest.update(os.fsencode(relative) + b"\0" + file_digest)
            if digests is not None:
                digests[relative] = file_digest
            if webmap.source_candidate(relative):
                sources[relative] = file_digest
        if files == _manifest(project):
            return sources
    except FileNotFoundError:
        pass
    raise SourceChanged("Files changed while the paper was being copied. Build it again.")


def _digest_without_copy(project: Project, files: dict[Path, tuple[int, int, int]], digest) -> bool:
    """Update `digest` from `files` using cached file hashes without copying files."""
    try:
        for relative, stamp in files.items():
            file_digest = _hash_file_cached(project.root / relative, stamp)
            digest.update(os.fsencode(relative) + b"\0" + file_digest)
        return files == _manifest(project)
    except OSError:
        return False


def _fresh_bibtex_bbl(
    project: Project,
    relative: Path,
    files: dict[Path, tuple[int, int, int]],
) -> bytes | None:
    """Return a fresh BibTeX `.bbl` from `project.build_dir` for exact `.bst` bibliography fidelity.

    Skips when the author already ships a `.bbl` beside the document, when the `.bbl`
    was produced by `biblatex`, or when any `.bib` file is newer than the `.bbl`.
    """
    source_bbl = relative.with_suffix(".bbl")
    if source_bbl in files:
        return None
    jobname = relative.stem if relative.parent == Path(".") else re.sub(
        r"[^A-Za-z0-9._-]", "_", relative.with_suffix("").as_posix()
    )
    candidates = [project.build_dir / f"{jobname}.bbl"]
    if relative.stem != jobname:
        candidates.append(project.build_dir / f"{relative.stem}.bbl")
    bbl_path = next((p for p in candidates if p.is_file()), None)
    if bbl_path is None:
        return None
    try:
        bbl_mtime = bbl_path.stat().st_mtime_ns
        raw = bbl_path.read_bytes()
    except OSError:
        return None
    if not raw.strip() or b"biblatex auxiliary file" in raw[:512]:
        return None
    if b"\\begin{thebibliography}" not in raw:
        return None
    latest_bib = max(
        (stamp[2] for rel, stamp in files.items() if rel.suffix.lower() == ".bib"),
        default=0,
    )
    if latest_bib and bbl_mtime < latest_bib:
        return None
    return raw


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
    for key, target_dir in (
        ("LATEXML_FORMAT_CACHE", format_cache_dir()),
        ("LATEXML_GRAPHICS_CACHE_DIR", graphics_cache_dir()),
    ):
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            env.setdefault(key, str(target_dir))
        except OSError:
            pass
    render_jobs = min(4, max(2, (os.cpu_count() or 2) // 2))
    env.setdefault("LATEXML_RENDER_JOBS", str(render_jobs))
    env.setdefault("LATEXML_RASTER_DENSITY", "200")
    texlive = runtime_dir() / "texlive"
    if (texlive / "texmf-dist/web2c/texmf.cnf").is_file():
        # The converter is in a separate tree from TeX Live's executables.
        env.update(TEXMFROOT=str(texlive), TEXMFDIST=str(texlive / "texmf-dist"),
                   TEXMFCNF=os.pathsep.join(map(str, (texlive, texlive / "texmf-dist/web2c"))))
    return env


def _worker_eligible(profile: list[str]) -> bool:
    """Whether the persistent `--server` worker matches this conversion's flags and runtime."""
    if os.environ.get("TEXBANG_WEB_WORKER", "1").strip().lower() in {"0", "false", "off"}:
        return False
    if subprocess.Popen is not _ORIGINAL_POPEN:
        return False
    if not profile or "--format=html5" not in profile:
        return False
    if any(arg.startswith(("--split", "--stylesheet", "--whatsin", "--whatsout")) for arg in profile):
        return False
    return getattr(_BUILD_CONTEXT, "project_id", None) is not None


def _convert_cli(main: Path, snapshot: Path, site: Path, profile: list[str],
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
    for cache_env in ("LATEXML_FORMAT_CACHE", "LATEXML_GRAPHICS_CACHE_DIR"):
        cache_path = conv_env.get(cache_env)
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


def _convert(main: Path, snapshot: Path, site: Path, profile: list[str],
             stop: threading.Event | None = None) -> str:
    if _worker_eligible(profile):
        project_id = getattr(_BUILD_CONTEXT, "project_id")
        store_dir = getattr(_BUILD_CONTEXT, "store_dir")
        bindings_digest = getattr(_BUILD_CONTEXT, "bindings_digest")
        try:
            return webworker.default_pool().convert(
                project_id=project_id,
                store_dir=store_dir,
                main=main,
                snapshot=snapshot,
                site=site,
                binary=converter_binary(),
                env=converter_environment(),
                bindings_dir=BINDINGS,
                runtime_dir=runtime_dir(),
                cache_dir=cache_root(),
                bindings_digest=bindings_digest,
                digests=_BUILD_CONTEXT.digests,
                stop=stop,
            )
        except webworker.WorkerFatalError as exc:
            raise BuildError(str(exc)) from exc
        except webworker.WorkerFallback:
            # Clean any partial worker outputs before falling back to one-shot CLI conversion.
            for child in list(site.iterdir()):
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
    return _convert_cli(main, snapshot, site, profile, stop)


_DEFAULT_CONVERT = _convert


def _check_conversion(site: Path, warnings: str) -> None:
    """Oxide may return success with an empty article after a missing input."""
    if not re.search(r"\b[1-9]\d* errors?\b", warnings):
        return
    page = site / "index.html"
    if page.is_file() and re.search(rb"<article\b[^>]*>\s*</article>", page.read_bytes()):
        raise BuildError(warnings)


def _pack(site: Path, archive: Path, profile: list[str]) -> None:
    stamp = (BUILD_CONFIG / "fonts.sha256").read_bytes()
    webassets.pack_site(
        site,
        archive,
        profile,
        fonts_dir=FONTS,
        cache_dir=cache_root(),
        fonts_stamp=stamp,
        render_page=lambda html, page: paperhtml.render(html, page=page),
        error_cls=BuildError,
    )


def _bindings_digest(digest) -> str:
    local = hashlib.sha256()
    for binding in sorted(BINDINGS.iterdir()):
        if not binding.is_file():
            continue
        chunk = os.fsencode(binding.name) + b"\0" + binding.read_bytes()
        digest.update(chunk)
        local.update(chunk)
    return local.hexdigest()[:20]


def build(project: Project, main: Path, stop: threading.Event | None = None) -> str:
    relative = main.relative_to(project.root)
    directory = store(project.id)
    directory.mkdir(parents=True, exist_ok=True)
    profile = (BUILD_CONFIG / "ar5iv-profile.json").read_bytes()
    # Changes to conversion policy or font assets must invalidate cached sites.
    stamp = (BUILD_CONFIG / "fonts.sha256").read_bytes()
    # Earlier producers can read the same profile, but their sites have no
    # private source map. Leave those immutable URLs in their own generation.
    base_digest = hashlib.sha256(b"OmniTex-web-8\0oxide-0.8.0\0" + profile + stamp + os.fsencode(relative) + b"\0")
    base_digest.update(paperhtml.VERSION.encode() + b"\0")
    bindings_hex = _bindings_digest(base_digest)

    files = _manifest(project)
    bbl_bytes = _fresh_bibtex_bbl(project, relative, files)
    if bbl_bytes is not None:
        base_digest.update(b"\0bbl\0" + hashlib.sha256(bbl_bytes).digest())

    # Fast cache-hit check before creating a temporary directory or copying any files.
    fast_digest = base_digest.copy()
    if _digest_without_copy(project, files, fast_digest):
        cached_final = directory / fast_digest.hexdigest()
        if (cached_final / "website.zip").is_file():
            return cached_final.name

    digest = base_digest
    with tempfile.TemporaryDirectory(dir=directory, prefix=".building-") as temporary:
        stage = Path(temporary)
        snapshot = stage / "source"
        snapshot.mkdir()
        digests: dict[Path, bytes] = {}
        source_inputs = _snapshot(project, snapshot, digest, digests=digests)
        if stop and stop.is_set():
            raise BuildError("The project has closed.")
        final = directory / digest.hexdigest()
        if (final / "website.zip").is_file():
            return final.name
        if not (snapshot / relative).is_file():
            raise BuildError("The selected document is outside the project snapshot.")
        if bbl_bytes is not None:
            bbl_target = snapshot / relative.with_suffix(".bbl")
            if not bbl_target.exists():
                bbl_target.write_bytes(bbl_bytes)
                digests[relative.with_suffix(".bbl")] = hashlib.sha256(bbl_bytes).digest()
        published = stage / "published"
        site = published / "site"
        site.mkdir(parents=True)
        options = json.loads(profile)

        diag_patch = (
            webdiagrams.prerender_snapshot(
                snapshot / relative, snapshot, cache_root(), stop, project_id=project.id, digests=digests
            )
            if _convert is _DEFAULT_CONVERT
            else webdiagrams.DiagramPatch(originals={})
        )
        # The map keeps the original hashes. Only the worker sees patched inputs.
        for path in diag_patch.originals:
            digests.pop(path.relative_to(snapshot), None)
        _BUILD_CONTEXT.digests = digests
        _BUILD_CONTEXT.project_id = project.id
        _BUILD_CONTEXT.store_dir = directory
        _BUILD_CONTEXT.bindings_digest = bindings_hex
        try:
            with webthesis.prepare(snapshot / relative, snapshot, digests) as thesis:
                warnings = _convert(snapshot / relative, snapshot, site, options, stop)
        finally:
            _BUILD_CONTEXT.digests = None
            _BUILD_CONTEXT.project_id = None
            _BUILD_CONTEXT.store_dir = None
            _BUILD_CONTEXT.bindings_digest = None
            diag_patch.restore()

        _check_conversion(site, warnings)
        webmap.publish(stage, published, final.name, relative.as_posix(), source_inputs)
        if thesis:
            index = site / "index.html"
            mapping = json.loads(webmap.private_map(published, relative.as_posix()).read_bytes())
            sources = [snapshot / item["path"] for item in mapping["sources"].values()]
            index.write_text(webthesis.present(index.read_text(encoding="utf-8"), sources), encoding="utf-8")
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


def close_project(project_id: str) -> None:
    """Release persistent converter resources held for a closed project session."""
    webworker.close_project(project_id, cache_dir=cache_root())


def cleanup_store(project_id: str) -> None:
    """Remove all cached web-builds and converter workers for a deleted project."""
    close_project(project_id)
    shutil.rmtree(store(project_id), ignore_errors=True)
