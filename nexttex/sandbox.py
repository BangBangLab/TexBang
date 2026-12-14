"""Linux bubblewrap (`bwrap`) execution sandbox for TeX compilation, Python figure scripts, and HTML builds.

Isolates untrusted LaTeX engines and Python figure scripts from:
- Host `$HOME` (`~/.ssh`, `~/.gitconfig`, other users' files)
- TexBang state directory (`texbang.db`, per-user SSH private keys, agent tokens)
- Sibling projects and `/tmp` artifacts of other tasks
- Host `/proc` processes (`--unshare-pid` prevents reading server `/proc/<pid>/environ` or `/proc/<pid>/fd`)
- Network (`--unshare-net` prevents SSRF against localhost APIs or data exfiltration)

Higher layers (such as `texbang.container`) inject persistent configuration lookup
through `set_mode_resolver()` so this module remains strictly at the `nexttex` layer
with zero upward imports.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Callable, Iterable

VALID_SANDBOX_MODES = ("strict", "auto", "off")

_BASE_ETC_RO = (
    "/etc/alternatives",
    "/etc/ca-certificates",
    "/etc/fonts",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/localtime",
    "/etc/magic",
    "/etc/magic.mime",
    "/etc/papersize",
    "/etc/perl",
    "/etc/ssl",
    "/etc/texmf",
)

_NET_ETC_RO = (
    "/etc/hosts",
    "/etc/nsswitch.conf",
    "/etc/resolv.conf",
)

_BASE_VAR_RO = (
    "/var/lib/texmf",
    "/var/cache/fontconfig",
)

_EXTRA_TEX_RO = (
    "/usr/local/texlive",
    "/opt/texlive",
)

_TOP_LINKS_OR_DIRS = ("/bin", "/sbin", "/lib", "/lib64", "/lib32")


class SandboxUnavailableError(RuntimeError):
    """Raised in `strict` mode when bubblewrap is missing or cannot create namespaces."""


@dataclass(frozen=True)
class SandboxStatus:
    available: bool
    mode: str
    active: bool
    bwrap_path: str
    version: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "mode": self.mode,
            "active": self.active,
            "bwrapPath": self.bwrap_path,
            "version": self.version,
            "reason": self.reason,
        }


_PROBE_LOCK = threading.Lock()
_CACHED_PROBE: tuple[bool, str, str, str] | None = None
_USERNS_LOCK = threading.Lock()
_CACHED_USERNS: bool | None = None
_MODE_RESOLVER: Callable[[], str | None] | None = None
_MULTIUSER_RESOLVER: Callable[[], bool] | None = None


def is_running_as_root() -> bool:
    """Return True when the current server process has effective UID 0."""
    return hasattr(os, "geteuid") and os.geteuid() == 0


def probe_userns_support(bwrap_path: str) -> bool:
    """Probe whether `bwrap` can unshare a user namespace and drop to uid=1000."""
    global _CACHED_USERNS
    with _USERNS_LOCK:
        if _CACHED_USERNS is not None:
            return _CACHED_USERNS
    if not sys.platform.startswith("linux") or not bwrap_path:
        ok = False
    else:
        cmd = [
            bwrap_path,
            "--die-with-parent",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--unshare-user",
            "--uid",
            "1000",
            "--gid",
            "1000",
            "--cap-drop",
            "ALL",
            "--new-session",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
        ]
        append_base_os_mounts(cmd, include_net_etc=False)
        cmd.extend(["--", "/bin/true"])
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=5, check=False)
            ok = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    with _USERNS_LOCK:
        _CACHED_USERNS = ok
    return ok


def append_project_masks(cmd: list[str], project_root: Path) -> None:
    """Mask sensitive control subdirectories inside a writable project mount.

    Protects `.git/hooks` (tmpfs), `.git/config` (read-only), and `.nexttex`
    (tmpfs, hiding private conversations, page keys, history, and trash) while
    allowing deeper explicit bindings (such as `.nexttex/attachments`,
    `.nexttex/context`, or `.nexttex/matplotlib`) to be mounted on top afterward.
    """
    git_dir = project_root / ".git"
    if git_dir.is_dir() and not git_dir.is_symlink():
        hooks_dir = git_dir / "hooks"
        if hooks_dir.is_dir() and not hooks_dir.is_symlink():
            cmd.extend(["--tmpfs", str(hooks_dir)])
        git_cfg = git_dir / "config"
        if git_cfg.is_file() and not git_cfg.is_symlink():
            cmd.extend(["--ro-bind", str(git_cfg), str(git_cfg)])
        git_creds = git_dir / ".texbang-credentials"
        if git_creds.is_file() and not git_creds.is_symlink():
            cmd.extend(["--ro-bind", "/dev/null", str(git_creds)])

    nexttex_dir = project_root / ".nexttex"
    if nexttex_dir.is_dir() and not nexttex_dir.is_symlink():
        cmd.extend(["--tmpfs", str(nexttex_dir)])


def set_mode_resolver(resolver: Callable[[], str | None] | None) -> None:
    """Register an optional callback returning the persisted sandbox mode (`strict|auto|off`)."""
    global _MODE_RESOLVER
    _MODE_RESOLVER = resolver


def set_multiuser_resolver(resolver: Callable[[], bool] | None) -> None:
    """Register an optional callback reporting whether multi-user lab accounts are active."""
    global _MULTIUSER_RESOLVER
    _MULTIUSER_RESOLVER = resolver


def is_multiuser() -> bool:
    """Return True when the injected resolver reports active multi-user accounts."""
    resolver = _MULTIUSER_RESOLVER
    if resolver is None:
        return False
    try:
        return bool(resolver())
    except Exception:
        return False


def resolve_sandbox_mode() -> str:
    """Determine active sandbox mode: `TEXBANG_SANDBOX_MODE` env -> injected resolver -> `'auto'`."""
    env_mode = (os.environ.get("TEXBANG_SANDBOX_MODE") or "").strip().lower()
    if env_mode in VALID_SANDBOX_MODES:
        return env_mode
    resolver = _MODE_RESOLVER
    if resolver is not None:
        try:
            mode = str(resolver() or "").strip().lower()
            if mode in VALID_SANDBOX_MODES:
                return mode
        except Exception:
            pass
    return "auto"


def append_base_os_mounts(cmd: list[str], *, include_net_etc: bool = False) -> None:
    if Path("/usr").is_dir():
        cmd.extend(["--ro-bind", "/usr", "/usr"])
    for entry in _TOP_LINKS_OR_DIRS:
        if os.path.islink(entry):
            cmd.extend(["--symlink", os.readlink(entry), entry])
        elif os.path.isdir(entry):
            cmd.extend(["--ro-bind", entry, entry])
    for etc_path in _BASE_ETC_RO:
        if os.path.exists(etc_path):
            cmd.extend(["--ro-bind", etc_path, etc_path])
    if include_net_etc:
        for etc_path in _NET_ETC_RO:
            if os.path.exists(etc_path):
                cmd.extend(["--ro-bind", etc_path, etc_path])
    for var_path in _BASE_VAR_RO:
        if os.path.exists(var_path):
            cmd.extend(["--ro-bind", var_path, var_path])
    for tex_path in _EXTRA_TEX_RO:
        if os.path.isdir(tex_path):
            cmd.extend(["--ro-bind", tex_path, tex_path])


_append_base_os_mounts = append_base_os_mounts


def _probe_bwrap_capability() -> tuple[bool, str, str, str]:
    """Return `(available, bwrap_path, version, reason)` for the host OS."""
    if not sys.platform.startswith("linux"):
        return False, "", "", f"bubblewrap is Linux-only (host platform: {sys.platform})"
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False, "", "", "bwrap binary not found in PATH"

    version = ""
    try:
        ver_proc = subprocess.run(
            [bwrap, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        raw = (ver_proc.stdout or ver_proc.stderr or "").strip()
        version = raw.splitlines()[0] if raw else ""
    except (OSError, subprocess.SubprocessError):
        pass

    probe_cmd = [
        bwrap,
        "--die-with-parent",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]
    _append_base_os_mounts(probe_cmd)
    probe_cmd.extend(["--", "/bin/true"])
    try:
        proc = subprocess.run(
            probe_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, bwrap, version, f"bwrap probe error: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return False, bwrap, version, f"bwrap namespace probe failed (code {proc.returncode}): {detail}"
    return True, bwrap, version, "ok"


def probe_sandbox(*, force_refresh: bool = False, mode: str | None = None) -> SandboxStatus:
    """Check whether `bwrap` sandboxing is available and active."""
    global _CACHED_PROBE
    with _PROBE_LOCK:
        if _CACHED_PROBE is None or force_refresh:
            _CACHED_PROBE = _probe_bwrap_capability()
        available, bwrap_path, version, reason = _CACHED_PROBE

    effective_mode = mode if mode in VALID_SANDBOX_MODES else resolve_sandbox_mode()
    if effective_mode == "off":
        active = False
        effective_reason = "disabled by configuration (mode=off)"
    elif available:
        active = True
        effective_reason = reason
    else:
        active = False
        effective_reason = reason

    return SandboxStatus(
        available=available,
        mode=effective_mode,
        active=active,
        bwrap_path=bwrap_path,
        version=version,
        reason=effective_reason,
    )


def dedup_paths(paths: Iterable[Path | str | None]) -> list[Path]:
    seen: set[str] = set()
    ordered: list[Path] = []
    for raw in paths:
        if raw is None or str(raw).strip() == "":
            continue
        candidate = Path(raw)
        variants = [candidate]
        try:
            resolved = candidate.resolve()
            if str(resolved) != str(candidate):
                variants.append(resolved)
        except OSError:
            pass
        for item in variants:
            key = str(item)
            if key in seen or key == "/":
                continue
            if item.exists():
                seen.add(key)
                ordered.append(item)
    return ordered


_dedup_paths = dedup_paths


def is_under_system_usr(path: Path) -> bool:
    """Return True if `path` lives under the standard RO system binary trees."""
    s = str(path)
    return s == "/usr" or s.startswith("/usr/") or s.startswith("/bin/") or s.startswith("/sbin/")


def python_ro_paths() -> list[Path]:
    """Mount only the active Python venv, base interpreter prefix, and NextTex package read-only."""
    candidates: list[Path | str] = [
        sys.prefix,
        sys.exec_prefix,
        sys.base_prefix,
        sys.base_exec_prefix,
        Path(sys.executable).parent,
        Path(sys.executable).resolve().parent,
        Path(__file__).resolve().parent,
    ]
    filtered: list[Path] = []
    for item in dedup_paths(candidates):
        if item == Path("/usr") or str(item).startswith("/usr/"):
            continue
        filtered.append(item)
    return filtered


_python_ro_paths = python_ro_paths


def resolve_bwrap_policy(
    mode: str | None = None,
    *,
    multiuser: bool | None = None,
    running_root: bool | None = None,
    subject: str = "execution",
) -> tuple[bool, SandboxStatus]:
    """Evaluate sandbox policy and probe availability, failing closed when required."""
    is_root = is_running_as_root() if running_root is None else running_root
    effective_multiuser = is_multiuser() if multiuser is None else bool(multiuser)
    effective_mode = mode if mode in VALID_SANDBOX_MODES else resolve_sandbox_mode()
    if is_root and effective_mode == "off":
        raise SandboxUnavailableError(
            f"Refusing unsandboxed {subject} as root with sandbox mode=off."
        )
    if effective_mode == "off":
        return is_root, probe_sandbox(mode="off")
    require_bwrap = is_root or (
        effective_multiuser and sys.platform.startswith("linux") and effective_mode == "auto"
    )
    probe_mode = "strict" if require_bwrap else effective_mode
    status = probe_sandbox(mode=probe_mode)
    if is_root and not status.available:
        raise SandboxUnavailableError(
            f"Refusing {subject} as root without bubblewrap: {status.reason}"
        )
    if probe_mode == "strict" and not status.available:
        raise SandboxUnavailableError(
            f"Sandbox isolation required, but bubblewrap is unavailable: {status.reason}"
        )
    return is_root, status


def build_bwrap_base_args(
    bwrap_path: str,
    *,
    use_userns: bool,
    allow_network: bool,
    include_net_etc: bool | None = None,
    ephemeral_home_dirs: Iterable[str] = (),
) -> list[str]:
    """Build the common bubblewrap namespace, `/proc`, `/dev`, `/tmp`, and OS mount flags."""
    cmd: list[str] = [
        bwrap_path,
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    if use_userns:
        cmd.extend(["--unshare-user", "--uid", "1000", "--gid", "1000", "--cap-drop", "ALL"])
    if not allow_network:
        cmd.append("--unshare-net")
    cmd.extend([
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ])
    for d in ephemeral_home_dirs:
        cmd.extend(["--dir", d])
    append_base_os_mounts(
        cmd,
        include_net_etc=allow_network if include_net_etc is None else include_net_etc,
    )
    return cmd


def wrap_command(
    argv: list[str],
    *,
    rw_paths: Iterable[Path | str | None],
    ro_paths: Iterable[Path | str | None] = (),
    workdir: Path | str,
    env: dict[str, str] | None = None,
    allow_network: bool = False,
    include_python: bool = False,
    mask_project_dirs: bool = True,
    mode: str | None = None,
    readonly_workdir: bool = False,
    multiuser: bool | None = None,
) -> tuple[list[str], dict[str, str] | None]:
    """Wrap `argv` inside `bubblewrap` when active, returning `(wrapped_argv, sandbox_env)`."""
    running_root, status = resolve_bwrap_policy(
        mode,
        multiuser=multiuser,
        subject="execution",
    )
    if not status.active:
        return list(argv), env

    use_userns = probe_userns_support(status.bwrap_path)
    if running_root and not use_userns:
        raise SandboxUnavailableError(
            "Refusing execution as root because bubblewrap user namespace isolation failed."
        )

    resolved_workdir = Path(workdir).resolve()

    extra_ro: list[Path | str | None] = list(ro_paths)
    if include_python:
        extra_ro.extend(python_ro_paths())

    if argv:
        exe_candidate = Path(argv[0])
        if not exe_candidate.is_absolute():
            found = shutil.which(argv[0], path=env.get("PATH") if env else None)
            if found:
                exe_candidate = Path(found)
        if exe_candidate.is_absolute() and exe_candidate.exists() and not is_under_system_usr(exe_candidate):
            extra_ro.append(exe_candidate.parent)
            try:
                resolved_exe = exe_candidate.resolve()
                if not is_under_system_usr(resolved_exe):
                    extra_ro.append(resolved_exe.parent)
            except OSError:
                pass

    if readonly_workdir:
        extra_ro.append(resolved_workdir)
        rw_candidates: list[Path | str | None] = list(rw_paths)
    else:
        rw_candidates = [*rw_paths, resolved_workdir]

    ro_mounts = sorted(dedup_paths(extra_ro), key=lambda p: (len(p.parts), str(p)))
    rw_mounts = sorted(dedup_paths(rw_candidates), key=lambda p: (len(p.parts), str(p)))
    rw_set = {str(p) for p in rw_mounts}

    cmd = build_bwrap_base_args(
        status.bwrap_path,
        use_userns=use_userns,
        allow_network=allow_network,
        ephemeral_home_dirs=(
            "/tmp/texbang-home",
            "/tmp/texbang-home/.cache",
            "/tmp/texbang-home/.config",
            "/tmp/texbang-home/.texmf-var",
        ),
    )

    # Sort all ro/rw mounts shallowest-first so nested overrides (e.g. a
    # read-only snapshot directory inside a writable staging parent) take effect.
    combined_mounts: list[tuple[Path, str]] = []
    for path in ro_mounts:
        if str(path) in rw_set:
            continue
        combined_mounts.append((path, "ro"))
    for path in rw_mounts:
        combined_mounts.append((path, "rw"))
    combined_mounts.sort(key=lambda item: (len(item[0].parts), 0 if item[1] == "ro" else 1, str(item[0])))

    for path, access in combined_mounts:
        if access == "ro":
            cmd.extend(["--ro-bind", str(path), str(path)])
        else:
            cmd.extend(["--bind", str(path), str(path)])
            if mask_project_dirs:
                append_project_masks(cmd, path)

    cmd.extend(["--chdir", str(resolved_workdir), "--", *argv])

    base_env = dict(os.environ) if env is None else dict(env)
    base_env["HOME"] = "/tmp/texbang-home"
    base_env["TMPDIR"] = "/tmp"
    base_env["XDG_CACHE_HOME"] = "/tmp/texbang-home/.cache"
    base_env["XDG_CONFIG_HOME"] = "/tmp/texbang-home/.config"
    base_env.setdefault("TEXMFVAR", "/tmp/texbang-home/.texmf-var")

    return cmd, base_env
