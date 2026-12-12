"""Sandboxed persistent `latexml_oxide --server` worker pool for fast incremental HTML builds.

`latexml_oxide --server` retains the loaded LaTeX format dump and an in-memory
preamble cache across conversions, cutting warm body edits from ~600-1200ms to
~40-150ms. Each worker is strictly scoped to one `(project_id, workdir)` pair,
runs inside `nexttex.sandbox.wrap_command` with no network access, and syncs
source snapshots incrementally into its private staging directory.

Any protocol failure, ambiguity in source-map path recovery, timeout, or
unsupported option falls back cleanly to the one-shot CLI converter in
`nexttex.webbuild`.
"""

from __future__ import annotations

import atexit
import datetime
import hashlib
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import webassets
from .sandbox import SandboxUnavailableError, resolve_sandbox_mode, wrap_command

_MAX_WORKERS = 4
_IDLE_TTL_SECONDS = 300.0
_RPC_TIMEOUT_SECONDS = 120.0
_INIT_TIMEOUT_SECONDS = 15.0

_PROCESSING_CONTENT_RE = re.compile(r"\(Processing content ([^\n]+?)\.\.\.")
_BEGIN_DOC_RE = re.compile(r"\\begin\s*\{\s*document\s*\}")
_CTEX_DOC_RE = re.compile(r"\\(?:documentclass|usepackage)(?:\s*\[[^\]]*\])?\s*\{[^}]*\bctex")
_TODAY_RE = re.compile(r"(?<!\\)\\today(?![A-Za-z@])")
_TODAY_DEF_RE = re.compile(
    r"\\(?:(?:re|provide)?newcommand\*?\s*\{\s*|(?:g|e|x)?def\s*|let\s*|meaning\s*|show\s*|string\s*)$"
)
_MONTHS_EN = (
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_NON_SOURCE_SUFFIXES = frozenset({".bib", ".bst", ".aux", ".log", ".out", ".toc", ".trsl"})
_COUNT_RE = re.compile(
    r"\b[1-9][0-9]* (?:fatal errors?|errors?|warnings?|missing files?|undefined macros?)\b"
)
_BINARY_ASSET_SUFFIXES = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".eps", ".ps", ".tif", ".tiff"}
)


class WorkerFallback(Exception):
    """Raised when the persistent worker cannot serve a build and CLI fallback should run."""


class WorkerFatalError(Exception):
    """Raised when the converter reports a fatal conversion error."""


class _LocalMediaRefs(HTMLParser):
    """Collect relative local `img[src]` and `object[data]` paths referenced by converted HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.paths: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            url = dict(attrs).get("src")
        elif tag == "object":
            url = dict(attrs).get("data")
        else:
            return
        if not url or url.startswith("data:"):
            return
        parsed = urlsplit(url)
        if parsed.scheme or parsed.netloc:
            return
        rel = unquote(parsed.path).strip()
        if rel and not rel.startswith("/") and "\\" not in rel and "\x00" not in rel:
            self.paths.append(rel)


def _restore_today_macro(text: str) -> str:
    """Expand `\\today` in-memory for `--server` mode where `latexml_oxide` stubs it to `\\relax`.

    Replaces uncommented `\\today` value uses on the same line so 1-based source-map
    line numbers are never shifted while keeping macro definitions untouched.
    """
    if "\\today" not in text:
        return text
    match = _BEGIN_DOC_RE.search(text)
    preamble = text[: match.start()] if match is not None else text
    today = datetime.date.today()
    if _CTEX_DOC_RE.search(preamble):
        formatted = f"{today.year}年{today.month}月{today.day}日"
    else:
        formatted = f"{_MONTHS_EN[today.month]} {today.day}, {today.year}"

    out_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        if "\\today" not in line:
            out_lines.append(line)
            continue
        # Split off unescaped TeX comment so comments stay untouched.
        comment_at = -1
        idx = 0
        while idx < len(line):
            pos = line.find("%", idx)
            if pos == -1:
                break
            bs = 0
            k = pos - 1
            while k >= 0 and line[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                comment_at = pos
                break
            idx = pos + 1
        code = line if comment_at == -1 else line[:comment_at]
        tail = "" if comment_at == -1 else line[comment_at:]

        def replace_today(m: re.Match[str]) -> str:
            before = code[: m.start()]
            if _TODAY_DEF_RE.search(before):
                return m.group(0)
            return formatted

        out_lines.append(_TODAY_RE.sub(replace_today, code) + tail)
    return "".join(out_lines)


def _file_sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def _sync_stage(
    snapshot: Path,
    stage_dir: Path,
    tracked: dict[str, tuple[int, bytes]],
    digests: dict[Path, bytes] | None = None,
) -> None:
    """Incrementally mirror `snapshot` into `stage_dir`, preserving unchanged assets."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    current: dict[str, tuple[int, bytes]] = {}
    changed_stems: set[Path] = set()

    for root_str, dirs, files in os.walk(snapshot):
        here = Path(root_str)
        dirs.sort()
        for fname in sorted(files):
            src = here / fname
            if not src.is_file() or src.is_symlink():
                continue
            rel = src.relative_to(snapshot).as_posix()
            size = src.stat().st_size
            digest = digests.get(Path(rel)) if digests is not None else None
            if digest is None:
                digest = _file_sha256(src)
            current[rel] = (size, digest)
            dst = stage_dir / rel
            if tracked.get(rel) == (size, digest) and dst.is_file():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Published previews may still refer to dst's old inode.
            with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as handle:
                temporary = Path(handle.name)
            try:
                shutil.copyfile(src, temporary)
                os.replace(temporary, dst)
            finally:
                temporary.unlink(missing_ok=True)
            if src.suffix.lower() in _BINARY_ASSET_SUFFIXES:
                changed_stems.add(Path(rel).with_suffix(""))

    # Remove deleted source files and any stale generated image artifacts for modified figures.
    removed = set(tracked) - set(current)
    for rel in removed:
        old = stage_dir / rel
        old.unlink(missing_ok=True)
        if Path(rel).suffix.lower() in _BINARY_ASSET_SUFFIXES:
            changed_stems.add(Path(rel).with_suffix(""))

    for stem in changed_stems:
        for gen_ext in (".svg", ".png", ".jpg", ".jpeg"):
            cand_rel = stem.with_suffix(gen_ext).as_posix()
            if cand_rel not in current:
                (stage_dir / cand_rel).unlink(missing_ok=True)

    # Also drop stale generated files (such as leftover x1.svg / x1.png) if any source figure changed.
    if changed_stems:
        for entry in stage_dir.rglob("*"):
            if not entry.is_file():
                continue
            rel = entry.relative_to(stage_dir).as_posix()
            if rel not in current and re.fullmatch(r"x\d+\.(?:svg|png|jpe?g)", entry.name):
                entry.unlink(missing_ok=True)

    tracked.clear()
    tracked.update(current)


def recover_source_map_paths(
    sources: list[str],
    log_text: str,
    stage_root: Path,
    stage_main: Path,
) -> list[Path] | None:
    """Resolve `res['sources']` basenames to exact files under `stage_root` using `res['log']`.

    Returns `None` on any ambiguity so the caller falls back to one-shot CLI conversion.
    """
    if not sources or sources[0] != stage_main.name:
        return None
    resolved_stage = stage_root.resolve()
    resolved_main = stage_main.resolve()

    ordered: list[Path] = [resolved_main]
    seen: set[Path] = {resolved_main}
    for match in _PROCESSING_CONTENT_RE.finditer(log_text):
        raw = match.group(1).strip()
        if not raw or raw == "Anonymous String":
            continue
        candidate = Path(raw)
        if candidate.suffix.lower() in _NON_SOURCE_SUFFIXES:
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(resolved_stage) or not resolved.is_file():
            continue
        if resolved not in seen:
            seen.add(resolved)
            ordered.append(resolved)

    # Guard against ambiguous duplicate basenames when `sources` omits one of them.
    queue_counts: dict[str, int] = {}
    for item in ordered:
        queue_counts[item.name] = queue_counts.get(item.name, 0) + 1
    source_counts: dict[str, int] = {}
    for name in sources:
        source_counts[name] = source_counts.get(name, 0) + 1
    for name, count in source_counts.items():
        if queue_counts.get(name, 0) > 1 and queue_counts.get(name, 0) != count:
            return None

    matched: list[Path] = []
    cursor = 0
    for expected in sources:
        found: Path | None = None
        while cursor < len(ordered):
            candidate = ordered[cursor]
            cursor += 1
            if candidate.name == expected:
                found = candidate
                break
        if found is None:
            return None
        matched.append(found)
    return matched


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=3)
    except (subprocess.SubprocessError, OSError):
        pass


@dataclass
class _Worker:
    key: tuple[str, str]
    stage_dir: Path
    workdir: Path
    signature: tuple[str, int, int, str, str]
    lock: threading.Lock = field(default_factory=threading.Lock)
    proc: subprocess.Popen[bytes] | None = None
    req_id: int = 0
    last_used: float = field(default_factory=time.monotonic)
    tracked: dict[str, tuple[int, bytes]] = field(default_factory=dict)
    rx_buf: bytearray = field(default_factory=bytearray)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        self.rx_buf.clear()
        if proc is not None:
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            _kill_process_group(proc)

    def prepare_stage(self) -> None:
        # Only a living process owns a valid incremental inventory.
        if not self.alive():
            self.close()
            self.tracked.clear()
            if self.stage_dir.exists():
                shutil.rmtree(self.stage_dir)

    def _fill_buf(
        self,
        proc: subprocess.Popen[bytes],
        fd: int,
        deadline: float,
        stop: threading.Event | None,
    ) -> bool:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (stop and stop.is_set()):
                return False
            ready, _, _ = select.select([fd], [], [], min(remaining, 0.2))
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    return False
                self.rx_buf.extend(chunk)
                return True
            if proc.poll() is not None:
                return False

    def _read_message(
        self,
        proc: subprocess.Popen[bytes],
        timeout: float,
        stop: threading.Event | None,
    ) -> dict | None:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + timeout

        while True:
            sep = self.rx_buf.find(b"\r\n\r\n")
            sep_len = 4
            if sep == -1:
                sep = self.rx_buf.find(b"\n\n")
                sep_len = 2
            if sep != -1:
                header_bytes = bytes(self.rx_buf[:sep])
                del self.rx_buf[: sep + sep_len]
                break
            if not self._fill_buf(proc, fd, deadline, stop):
                return None

        headers: dict[str, str] = {}
        for raw_line in header_bytes.splitlines():
            decoded = raw_line.decode("ascii", errors="replace").strip()
            if ":" in decoded:
                name, value = decoded.split(":", 1)
                headers[name.lower().strip()] = value.strip()

        raw_len = headers.get("content-length")
        if not raw_len or not raw_len.isdigit():
            return None
        content_length = int(raw_len)
        while len(self.rx_buf) < content_length:
            if not self._fill_buf(proc, fd, deadline, stop):
                return None
        body = bytes(self.rx_buf[:content_length])
        del self.rx_buf[:content_length]
        return json.loads(body.decode("utf-8", errors="replace"))

    def _rpc(
        self,
        method: str,
        params: dict,
        *,
        timeout: float,
        stop: threading.Event | None = None,
    ) -> dict:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.stdout is None or proc.poll() is not None:
            raise WorkerFallback("worker process is not running")
        self.req_id += 1
        req_id = self.req_id
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
            ensure_ascii=False,
        ).encode("utf-8")
        frame = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload
        try:
            proc.stdin.write(frame)
            proc.stdin.flush()
        except OSError as exc:
            self.close()
            raise WorkerFallback(f"failed writing to worker: {exc}") from exc

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise WorkerFallback("worker timed out")
            if stop and stop.is_set():
                self.close()
                raise WorkerFallback("worker cancelled")
            msg = self._read_message(proc, remaining, stop)
            if msg is None:
                self.close()
                raise WorkerFallback("worker terminated or timed out")
            if msg.get("id") == req_id:
                return msg

    def ensure_started(
        self,
        *,
        binary: Path,
        env: dict[str, str],
        bindings_dir: Path,
        runtime_dir: Path,
        stop: threading.Event | None,
    ) -> None:
        if self.alive():
            return
        self.close()
        self.workdir.mkdir(parents=True, exist_ok=True)

        worker_env = dict(env)
        search_prefix = os.pathsep.join(
            [str(self.workdir), str(self.stage_dir), str(bindings_dir)]
        )
        existing_texinputs = worker_env.get("TEXINPUTS", "")
        worker_env["TEXINPUTS"] = f"{search_prefix}{os.pathsep}{existing_texinputs}"
        bib_prefix = os.pathsep.join([str(self.workdir), str(self.stage_dir)])
        worker_env["BIBINPUTS"] = f"{bib_prefix}{os.pathsep}{worker_env.get('BIBINPUTS', '')}"
        worker_env["BSTINPUTS"] = f"{bib_prefix}{os.pathsep}{worker_env.get('BSTINPUTS', '')}"

        rw_paths: list[Path] = [self.stage_dir]
        for cache_env in ("LATEXML_FORMAT_CACHE", "LATEXML_GRAPHICS_CACHE_DIR"):
            raw = worker_env.get(cache_env)
            if raw:
                rw_paths.append(Path(raw))

        try:
            run_cmd, run_env = wrap_command(
                [str(binary), "--server"],
                rw_paths=rw_paths,
                ro_paths=[bindings_dir, runtime_dir],
                workdir=self.workdir,
                env=worker_env,
                allow_network=False,
                include_python=False,
            )
        except SandboxUnavailableError as exc:
            raise WorkerFallback(str(exc)) from exc

        try:
            self.proc = subprocess.Popen(
                run_cmd,
                cwd=self.workdir,
                env=run_env,
                bufsize=0,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise WorkerFallback(str(exc)) from exc

        resp = self._rpc("initialize", {"capabilities": {}}, timeout=_INIT_TIMEOUT_SECONDS, stop=stop)
        if "result" not in resp:
            self.close()
            raise WorkerFallback("worker initialize failed")


class WorkerPool:
    """Bounded per-project pool of sandboxed `latexml_oxide --server` workers."""

    def __init__(self, max_workers: int = _MAX_WORKERS, idle_ttl: float = _IDLE_TTL_SECONDS) -> None:
        self._max_workers = max_workers
        self._idle_ttl = idle_ttl
        self._lock = threading.Lock()
        self._workers: dict[tuple[str, str], _Worker] = {}
        self._closing: set[str] = set()

    def _reap_locked(self, now: float) -> list[_Worker]:
        stale: list[_Worker] = []
        for key, worker in list(self._workers.items()):
            if not worker.lock.locked() and (now - worker.last_used > self._idle_ttl or not worker.alive()):
                stale.append(self._workers.pop(key))
        return stale

    def _acquire(
        self,
        key: tuple[str, str],
        stage_dir: Path,
        workdir: Path,
        signature: tuple[str, int, int, str, str],
        stop: threading.Event | None = None,
    ) -> _Worker:
        now = time.monotonic()
        to_close: list[_Worker] = []
        with self._lock:
            if key[0] in self._closing or (stop is not None and stop.is_set()):
                raise WorkerFallback("project closing")
            existing = self._workers.get(key)
            if existing is not None and existing.signature != signature and existing.lock.locked():
                raise WorkerFallback("worker configuration changing")
            to_close.extend(self._reap_locked(now))
            existing = self._workers.get(key)
            if existing is not None and existing.signature != signature:
                to_close.append(self._workers.pop(key))
                existing = None
            if existing is None:
                while len(self._workers) >= self._max_workers:
                    idle = [
                        (w.last_used, k)
                        for k, w in self._workers.items()
                        if not w.lock.locked()
                    ]
                    if not idle:
                        raise WorkerFallback("all workers busy")
                    idle.sort()
                    to_close.append(self._workers.pop(idle[0][1]))
                existing = _Worker(key=key, stage_dir=stage_dir, workdir=workdir, signature=signature)
                self._workers[key] = existing
            existing.last_used = now
        for old in to_close:
            old.close()
        return existing

    def close_project(self, project_id: str, cache_dir: Path | None = None) -> None:
        with self._lock:
            if project_id in self._closing:
                return
            self._closing.add(project_id)
            keys = [k for k in self._workers if k[0] == project_id]
            removed = [self._workers.pop(k) for k in keys]
        try:
            for worker in removed:
                with worker.lock:
                    worker.close()
                    shutil.rmtree(worker.stage_dir, ignore_errors=True)
            if cache_dir is not None:
                safe_id = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
                shutil.rmtree(cache_dir / "web-workers" / safe_id, ignore_errors=True)
        finally:
            with self._lock:
                self._closing.discard(project_id)

    def shutdown_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for worker in workers:
            with worker.lock:
                worker.close()
                shutil.rmtree(worker.stage_dir, ignore_errors=True)

    def convert(
        self,
        *,
        project_id: str,
        store_dir: Path,
        main: Path,
        snapshot: Path,
        site: Path,
        binary: Path,
        env: dict[str, str],
        bindings_dir: Path,
        runtime_dir: Path,
        cache_dir: Path,
        bindings_digest: str,
        digests: dict[Path, bytes] | None = None,
        stop: threading.Event | None = None,
    ) -> str:
        """Convert `main` inside `snapshot` via a persistent worker, returning the verdict string.

        Raises `WorkerFatalError` on a fatal TeX/conversion error, or `WorkerFallback` when
        the one-shot CLI converter should handle this build instead.
        """
        if sys.platform == "win32":
            raise WorkerFallback("persistent worker requires POSIX")
        if not binary.is_file():
            raise WorkerFallback("converter binary missing")
        try:
            st = binary.stat()
        except OSError as exc:
            raise WorkerFallback(str(exc)) from exc

        rel_main = main.relative_to(snapshot)
        rel_dir = rel_main.parent.as_posix()
        safe_id = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
        safe_dir = hashlib.sha256(rel_dir.encode("utf-8")).hexdigest()[:24]
        stage_dir = cache_dir / "web-workers" / safe_id / safe_dir
        workdir = stage_dir / rel_main.parent
        signature = (str(binary), st.st_size, st.st_mtime_ns, bindings_digest, resolve_sandbox_mode())

        ar5iv_css = webassets.extract_ar5iv_css(binary, env, cache_dir)
        if ar5iv_css is None:
            raise WorkerFallback("could not extract ar5iv.css")

        worker = self._acquire((project_id, rel_dir), stage_dir, workdir, signature, stop)
        with worker.lock:
            if stop and stop.is_set():
                raise WorkerFallback("project closed")
            with self._lock:
                if self._workers.get(worker.key) is not worker:
                    raise WorkerFallback("worker retired")
            try:
                worker.prepare_stage()
                _sync_stage(snapshot, stage_dir, worker.tracked, digests)
            except OSError as exc:
                worker.close()
                raise WorkerFallback("stage sync failed") from exc
            # `latexml_oxide --server` resolves `.rhai` runtime bindings beside the document.
            for rhai in bindings_dir.glob("*.rhai"):
                rel_rhai = (rel_main.parent / rhai.name).as_posix()
                if rel_rhai not in worker.tracked:
                    dst_rhai = workdir / rhai.name
                    dst_rhai.parent.mkdir(parents=True, exist_ok=True)
                    webassets.link_or_copy(rhai, dst_rhai)
            worker.ensure_started(
                binary=binary,
                env=env,
                bindings_dir=bindings_dir,
                runtime_dir=runtime_dir,
                stop=stop,
            )
            stage_main = stage_dir / rel_main
            text = _restore_today_macro(stage_main.read_text(encoding="utf-8", errors="replace"))
            response = worker._rpc(
                "latexml/convert",
                {"uri": stage_main.resolve().as_uri(), "text": text},
                timeout=_RPC_TIMEOUT_SECONDS,
                stop=stop,
            )
            worker.last_used = time.monotonic()

            if "error" in response or "result" not in response:
                raise WorkerFallback("worker RPC returned error")
            result = response["result"]
            if not isinstance(result, dict):
                raise WorkerFallback("unexpected worker result shape")

            status = str(result.get("status") or "")
            counts = _COUNT_RE.findall(status)
            verdict = "; ".join(counts)
            html = str(result.get("html") or "")
            status_code = int(result.get("statusCode", 0))
            if status_code >= 3 or not html.strip():
                raise WorkerFatalError(verdict or "The HTML converter could not produce a page.")

            sources = result.get("sources")
            log_text = str(result.get("log") or "")
            if not isinstance(sources, list):
                raise WorkerFallback("missing sources list")
            matched = recover_source_map_paths(sources, log_text, stage_dir, stage_main)
            if matched is None:
                raise WorkerFallback("ambiguous source-map paths")

            # Write source-map.log in the exact format webmap.publish() consumes.
            snapshot_resolved = snapshot.resolve()
            stage_resolved = stage_dir.resolve()
            sm_lines: list[str] = []
            for tag, stage_path in enumerate(matched):
                rel = stage_path.relative_to(stage_resolved)
                sm_lines.append(f"Info:source-map:source [{tag}] {snapshot_resolved / rel}")
            (snapshot.parent / "source-map.log").write_text(
                "\n".join(sm_lines) + "\n", encoding="utf-8"
            )

            # Copy/link local figure assets referenced by the converted HTML into `site`.
            refs = _LocalMediaRefs()
            refs.feed(html)
            refs.close()
            for rel_ref in dict.fromkeys(refs.paths):
                src_asset = (workdir / rel_ref).resolve()
                if not src_asset.is_relative_to(stage_resolved) or not src_asset.is_file():
                    # Also check stage root if graphicspath resolved relative to project root.
                    alt_asset = (stage_dir / rel_ref).resolve()
                    if alt_asset.is_relative_to(stage_resolved) and alt_asset.is_file():
                        src_asset = alt_asset
                    else:
                        raise WorkerFallback(f"missing local media asset: {rel_ref}")
                dst_asset = (site / rel_ref).resolve()
                if not dst_asset.is_relative_to(site.resolve()):
                    raise WorkerFallback(f"media asset outside site: {rel_ref}")
                dst_asset.parent.mkdir(parents=True, exist_ok=True)
                if src_asset.relative_to(stage_resolved).as_posix() in worker.tracked:
                    webassets.link_or_copy(src_asset, dst_asset)
                else:
                    # The converter owns generated graphics and can rewrite
                    # them in place independently of our atomic staging.
                    dst_asset.unlink(missing_ok=True)
                    shutil.copyfile(src_asset, dst_asset)

            # Stage bundled ar5iv.css and ensure index.html links it cleanly.
            webassets.link_or_copy(ar5iv_css, site / "ar5iv.css")
            if 'href="ar5iv.css"' not in html and "href='ar5iv.css'" not in html:
                html = html.replace(
                    "</head>",
                    '<link rel="stylesheet" href="ar5iv.css" type="text/css"></head>',
                    1,
                )
            (site / "index.html").write_text(html, encoding="utf-8")
            return verdict


_DEFAULT_POOL = WorkerPool()
atexit.register(_DEFAULT_POOL.shutdown_all)


def default_pool() -> WorkerPool:
    return _DEFAULT_POOL


def close_project(project_id: str, cache_dir: Path | None = None) -> None:
    """Terminate and remove any persistent converter workers for `project_id`."""
    _DEFAULT_POOL.close_project(project_id, cache_dir=cache_dir)


def shutdown_all() -> None:
    """Terminate all active converter workers."""
    _DEFAULT_POOL.shutdown_all()
