"""Precompiled preamble format (.fmt) cache for fast TeX passes.

Loading a heavy scientific preamble (amsmath, hyperref, microtype, tikz,
pgfplots, cleveref, ctex, xeCJK, unicode-math, biblatex) dominates
single-pass wall-clock time. Dumping the preamble once with `-ini` into a
private `_nexttex_fmt/` directory inside `build_dir` lets subsequent fast
passes skip package loading altogether while keeping 1-to-1 line numbers for
diagnostics and SyncTeX.

Scope and safety rules:
*   `pdflatex` and `bangtex` are eligible. Standard `xelatex` forbids
    `\\dump` with native fonts, and `lualatex` cannot safely serialize
    arbitrary Lua module state across runs.
*   For `bangtex`, `BANGTEX_PLAIN_FMT=1` writes an uncompressed format so
    subsequent passes read it directly without zlib decompression overhead,
    and BangTex reconstructs native OpenType/CJK/Math font engines on load.
*   Every `-ini` run executes inside the same `nexttex.sandbox.wrap_command`
    boundary as normal compilation, with no network access.
*   Cache keys hash the engine name, engine version, shell-escape flag,
    exact preamble text, and stat stamps of project-local class/style/font
    files and preamble `\\input`s, so any style or font edit invalidates the
    cached format immediately. Cache hits additionally verify the hashes of
    recorded local inputs and the set of filenames visible to TeX.
*   Any format-loading failure blacklists that fingerprint and falls back
    transparently to standard compilation without `-fmt`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .atomic import write_atomically
from .deps import uncommented
from .proctree import end_tree
from .tex_inputs import names_digest, recorded_inputs
from .tools import openin_policy

CACHE_DIRNAME = "_nexttex_fmt"
_WARM_TIMEOUT_S = 20.0
_MAX_STAMP_FILES = 500
_MAX_INPUT_DEPTH = 8
_MAX_INPUT_READ_BYTES = 512 * 1024

# Eligible engines -> (base format loaded with `&...`, extra env vars for -ini).
SUPPORTED_FMT_ENGINES: dict[str, tuple[str, dict[str, str]]] = {
    "pdflatex": ("pdflatex", {}),
    "bangtex": ("xelatex", {"BANGTEX_PLAIN_FMT": "1"}),
}

_BEGIN_DOCUMENT = re.compile(r"\\begin\s*\{\s*document\s*\}")
_DOCUMENTCLASS = re.compile(r"\\documentclass\b")
_UNSAFE_PREAMBLE = re.compile(
    r"\\(?:includeonly|endofdump|dump)\b|\\begin\s*\{\s*filecontents\*?\s*\}"
)
_PREAMBLE_INPUT = re.compile(
    r"\\(?:input|InputIfFileExists)\s*\{\s*([^{}\s]+)\s*\}"
)
_LOCAL_STYLE_SUFFIXES = frozenset(
    {".cls", ".sty", ".clo", ".def", ".cfg", ".otf", ".ttf", ".ttc"}
)
_SKIP_DIRS = frozenset({".git", "build", "node_modules", "__pycache__"})

_FORMAT_LOAD_ERRORS = (
    "fatal format file error",
    "i can't find the format file",
    "sorry, i can't find the format",
    "stymied",
)


def split_preamble(main_source: str) -> tuple[str, str] | None:
    """Split `main_source` into `(preamble, body)` when eligible for `.fmt` caching.

    Returns None when the source has no clear `\\documentclass` /
    `\\begin{document}` boundary, fits on a single line (no room to keep line
    numbers aligned with `\\includeonly`), or uses preamble constructs that
    should always execute live (`filecontents`, `\\includeonly`, `\\dump`).
    """
    match = next(uncommented(_BEGIN_DOCUMENT, main_source), None)
    if match is None:
        return None
    preamble = main_source[:match.start()]
    body = main_source[match.start():]
    if preamble.count("\n") < 1:
        return None
    if next(uncommented(_DOCUMENTCLASS, preamble), None) is None:
        return None
    if next(uncommented(_UNSAFE_PREAMBLE, preamble), None) is not None:
        return None
    return preamble, body


def _local_dependency_stamps(
    preamble: str, project_root: Path, workdir: Path
) -> list[str]:
    """Stat stamps for local class/style files and preamble `\\input` targets."""
    try:
        base = project_root.resolve()
    except OSError:
        return []

    seen: dict[str, tuple[int, int]] = {}

    def record(path: Path) -> Path | None:
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(base) or not resolved.is_file():
                return None
            rel = resolved.relative_to(base).as_posix()
            if rel in seen:
                return None
            if len(seen) >= _MAX_STAMP_FILES:
                return None
            st = resolved.stat()
            seen[rel] = (st.st_mtime_ns, st.st_size)
            return resolved
        except OSError:
            return None

    # 1. Explicit \input{...} targets in the preamble (recursively up to _MAX_INPUT_DEPTH).
    search_dirs: list[Path] = []
    try:
        res_work = workdir.resolve()
        if res_work.is_relative_to(base):
            search_dirs.append(res_work)
    except OSError:
        pass
    if base not in search_dirs:
        search_dirs.append(base)

    def scan_inputs(text: str, depth: int) -> None:
        if depth > _MAX_INPUT_DEPTH or len(seen) >= _MAX_STAMP_FILES:
            return
        for m in uncommented(_PREAMBLE_INPUT, text):
            raw = m.group(1).strip()
            if not raw or raw.startswith(("/", "\\")):
                continue
            candidates = (raw,) if Path(raw).suffix else (raw, f"{raw}.tex")
            for directory in search_dirs:
                for name in candidates:
                    resolved = record(directory / name)
                    if resolved is None:
                        continue
                    try:
                        if resolved.stat().st_size <= _MAX_INPUT_READ_BYTES:
                            nested = resolved.read_text(encoding="utf-8", errors="replace")
                            scan_inputs(nested, depth + 1)
                    except OSError:
                        pass

    scan_inputs(preamble, 0)

    # 2. Local .cls/.sty/.clo/.def/.cfg files under project_root (bounded).
    count = 0
    for root_str, dirs, files in os.walk(base):
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")
        )
        for fname in sorted(files):
            if Path(fname).suffix.lower() not in _LOCAL_STYLE_SUFFIXES:
                continue
            record(Path(root_str) / fname)
            count += 1
            if count >= _MAX_STAMP_FILES:
                break
        if count >= _MAX_STAMP_FILES:
            break

    return [f"{rel}:{mtime}:{size}" for rel, (mtime, size) in sorted(seen.items())]


def preamble_fingerprint(
    preamble: str,
    *,
    project_root: Path,
    workdir: Path,
    engine_version: str,
    shell_escape: bool,
    engine: str = "pdflatex",
) -> str:
    """Deterministic SHA-256 key for a TeX preamble and its local deps."""
    hasher = hashlib.sha256()
    hasher.update(f"{engine}-fmt-v3\0".encode("utf-8", errors="replace"))
    hasher.update(os.fsencode(workdir.resolve()) + b"\0")
    hasher.update(engine_version.encode("utf-8", errors="replace"))
    hasher.update(b"\01\0" if shell_escape else b"\00\0")
    hasher.update(preamble.encode("utf-8", errors="replace"))
    for stamp in _local_dependency_stamps(preamble, project_root, workdir):
        hasher.update(b"\0")
        hasher.update(stamp.encode("utf-8", errors="replace"))
    return hasher.hexdigest()


def write_body_shadow(
    shadow_path: Path, preamble: str, body: str, only: str | None = None
) -> Path:
    """Write the body-only stand-in file with blank-line padding.

    Keeping the exact newline count of `preamble` places `\\begin{document}`
    and every subsequent line on the same 1-based line number as `main.tex`,
    so diagnostics and SyncTeX need zero line-number adjustment.
    """
    newlines = preamble.count("\n")
    if only:
        prefix = ("\n" * (newlines - 1)) + f"\\includeonly{{{only}}}\n"
    else:
        prefix = "\n" * newlines
    shadow_path.parent.mkdir(parents=True, exist_ok=True)
    shadow_path.write_text(prefix + body, encoding="utf-8")
    return shadow_path


def is_format_load_failure(log_text: str, returncode: int | None) -> bool:
    """Whether a `-fmt` run failed to load the format itself rather than user TeX."""
    if not returncode:
        return False
    lower = log_text.lower()
    if any(needle in lower for needle in _FORMAT_LOAD_ERRORS):
        return True
    # Engine died before even writing a recognizable TeX banner or log.
    return not log_text.strip()


class PreambleCache:
    """Manages one document's cached `.fmt` inside `build_dir/_nexttex_fmt`."""

    def __init__(self, build_dir: Path, jobname: str) -> None:
        self.build_dir = build_dir
        self.jobname = jobname
        self._lock = asyncio.Lock()
        self._failed: set[str] = set()

    @property
    def cache_dir(self) -> Path:
        return self.build_dir / CACHE_DIRNAME

    @property
    def fmt_name(self) -> str:
        return f"{self.jobname}_preamble"

    @property
    def fmt_file(self) -> Path:
        return self.cache_dir / f"{self.fmt_name}.fmt"

    @property
    def stamp_file(self) -> Path:
        return self.cache_dir / f"{self.fmt_name}.json"

    def search_env(self, env: dict[str, str]) -> dict[str, str]:
        """Return `env` extended so TeX locates cached `.fmt` and preamble inputs
        by bare filename under `openin_any=p` (including subfolder documents)."""
        out = dict(env)
        cdir = str(self.cache_dir)
        texinputs = out.get("TEXINPUTS", "")
        if texinputs.endswith(os.pathsep):
            out["TEXINPUTS"] = f"{texinputs}{cdir}{os.pathsep}"
        elif texinputs:
            out["TEXINPUTS"] = f"{texinputs}{os.pathsep}{cdir}{os.pathsep}"
        else:
            out["TEXINPUTS"] = f"{cdir}{os.pathsep}"
        texformats = out.get("TEXFORMATS", "")
        if texformats:
            out["TEXFORMATS"] = f"{cdir}{os.pathsep}{texformats}"
        else:
            out["TEXFORMATS"] = f"{cdir}{os.pathsep}"
        return out

    def failed(self, fingerprint: str) -> bool:
        return fingerprint in self._failed

    def _names(self, root: Path) -> Iterator[Path]:
        """Check for new shadowing filenames without statting every asset on hits."""
        def fail(error: OSError) -> None:
            raise error

        build = self.build_dir.resolve()
        for directory, dirs, names in os.walk(root, onerror=fail):
            here = Path(directory)
            dirs[:] = [
                d for d in dirs if not d.startswith(".")
                and d not in ("__pycache__", "node_modules", CACHE_DIRNAME, "_nexttex_shadow")
                and here / d != build
            ]
            relative = here.relative_to(root)
            for name in names:
                if not name.startswith("."):
                    yield relative / name

    @staticmethod
    def _identity(path: Path) -> tuple[int, int, int]:
        st = path.lstat()
        return st.st_ino, st.st_size, st.st_ctime_ns

    def _files(self, root: Path) -> dict[Path, tuple[int, int, int]]:
        return {name: self._identity(root / name) for name in self._names(root)}

    @staticmethod
    def _digest(root: Path, name: Path) -> str:
        path = root / name
        if path.resolve() != path or not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Unexpected TeX input")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(262144), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _metadata(
        self, root: Path, workdir: Path, src: Path,
        before: dict[Path, tuple[int, int, int]], fingerprint: str,
    ) -> str | None:
        deps = recorded_inputs(src.parent / f"{self.jobname}.fls", root, workdir, src)
        if not deps.issubset(before):
            return None
        inputs = {p.as_posix(): self._digest(root, p) for p in deps}
        if before.keys() != set(self._names(root)) or any(
            before[p] != self._identity(root / p) for p in deps
        ):
            return None
        return json.dumps({"key": fingerprint, "names": names_digest(before), "inputs": inputs})

    def ready(self, fingerprint: str, project_root: Path | None = None) -> str | None:
        """Return the bare `-fmt` name (resolved via `TEXFORMATS`) if warm and current."""
        if fingerprint in self._failed:
            return None
        try:
            if not self.fmt_file.is_file():
                return None
            meta = json.loads(self.stamp_file.read_text(encoding="utf-8"))
            root = (project_root or self.build_dir.parent).resolve()
            if meta["key"] != fingerprint or meta["names"] != names_digest(self._names(root)):
                return None
            if not isinstance(meta["inputs"], dict) or any(
                self._digest(root, Path(name)) != sha for name, sha in meta["inputs"].items()
            ):
                return None
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return None
        return self.fmt_name

    def mark_failed(self, fingerprint: str) -> None:
        self._failed.add(fingerprint)
        self._remove_files()

    def clear(self) -> None:
        self._failed.clear()
        self._remove_files()

    def _remove_files(self) -> None:
        for name in (
            f"{self.fmt_name}.fmt",
            self.stamp_file.name,
            f"{self.fmt_name}.sha256",
            f"{self.fmt_name}.tex",
            f"{self.jobname}_tmp.fmt",
            f"{self.jobname}_tmp.log",
        ):
            try:
                (self.cache_dir / name).unlink(missing_ok=True)
            except OSError:
                continue

    async def warm(
        self,
        *,
        project_root: Path,
        workdir: Path,
        preamble: str,
        fingerprint: str,
        env: dict[str, str],
        shell_escape: bool = False,
        timeout: float = _WARM_TIMEOUT_S,
        engine: str = "pdflatex",
    ) -> bool:
        """Build the cached `.fmt` inside the sandbox. Returns True if ready."""
        spec = SUPPORTED_FMT_ENGINES.get(engine)
        if spec is None:
            return False
        base_fmt, extra_env = spec

        async with self._lock:
            project_root = project_root.resolve()
            if await asyncio.to_thread(self.ready, fingerprint, project_root):
                return True
            if fingerprint in self._failed:
                return False

            self.cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.cache_dir, prefix="warm-") as tmp:
                scratch = Path(tmp).resolve()
                src_name = f"{scratch.name}.tex"
                src_file = scratch / src_name
                tmp_fmt = scratch / f"{self.jobname}.fmt"
                try:
                    before = await asyncio.to_thread(self._files, project_root)
                    src_file.write_text(preamble + "\n\\dump\n", encoding="utf-8")
                except OSError:
                    return False

                argv = [
                    engine,
                    "-ini", "-recorder",
                    *(["-shell-escape"] if shell_escape else []),
                    "-interaction=nonstopmode",
                    f"-jobname={self.jobname}",
                    f"-output-directory={scratch}",
                    f"&{base_fmt}",
                    src_name,
                ]
                warm_env = self.search_env(env)
                warm_env["TEXINPUTS"] = str(scratch) + os.pathsep + warm_env["TEXINPUTS"]
                if extra_env:
                    warm_env.update(extra_env)
                if warm_env.get("openin_any") == "p":
                    warm_env["openin_any"] = openin_policy(engine)

                from .sandbox import SandboxUnavailableError, wrap_command

                try:
                    run_argv, run_env = wrap_command(
                        argv,
                        rw_paths=[project_root, self.build_dir, workdir],
                        workdir=workdir,
                        env=warm_env,
                        allow_network=False,
                    )
                except SandboxUnavailableError:
                    return False

                proc: asyncio.subprocess.Process | None = None
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *run_argv,
                        cwd=str(workdir),
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                        env=run_env,
                        start_new_session=True,
                    )
                    await asyncio.wait_for(proc.wait(), timeout=timeout)
                except asyncio.CancelledError:
                    if proc is not None and proc.returncode is None:
                        end_tree(proc.pid, hard=True)
                        await proc.wait()
                    raise
                except (OSError, asyncio.TimeoutError):
                    if proc is not None and proc.returncode is None:
                        end_tree(proc.pid, hard=True)
                        try:
                            await asyncio.wait_for(proc.wait(), timeout=2.0)
                        except asyncio.TimeoutError:
                            pass
                    self._failed.add(fingerprint)
                    return False
                if proc.returncode == 0 and tmp_fmt.is_file():
                    try:
                        metadata = await asyncio.to_thread(
                            self._metadata, project_root, workdir, src_file, before, fingerprint
                        )
                        if metadata is None:
                            return False
                        # A crash between replacements must never certify the
                        # new format with the previous run's dependency list.
                        self.stamp_file.unlink(missing_ok=True)
                        os.replace(tmp_fmt, self.fmt_file)
                        write_atomically(self.stamp_file, metadata)
                        return True
                    except (OSError, ValueError, RuntimeError):
                        return False

                self._failed.add(fingerprint)
                return False
