"""Hardened bubblewrap (`bwrap`) isolation for external CLI coding harnesses.

Security guarantees on Linux (especially when the TexBang service runs as `root`):
1. Fail-closed under `root` (`uid == 0`): refuses to launch any harness if
   bubblewrap is unavailable or disabled.
2. Drops privileges inside the sandbox via `--unshare-user --uid 1000 --gid 1000`
   and `--cap-drop ALL --new-session`: the harness runs as non-root `uid=1000`
   with zero Linux capabilities while still able to read/write the bound project
   directory owned by the service UID.
3. Strict filesystem whitelist: mounts ONLY minimal system runtime, TeX Live,
   the harness binary at a neutral `/opt/texbang-bin/...` path, an ephemeral
   `0700` staging directory as `/opt/texbang-home`, and the single target
   project directory. Host `/root`, `/home`, `texbang.db`, `.env`, sibling
   projects, and host `/proc` are invisible.
4. Minimal credential isolation:
   - `api_key` mode mounts ZERO host account files; only ephemeral turn config
     and the caller's explicit key/base URL enter the sandbox.
   - `account` mode copies ONLY the minimal auth token file(s) of that single
     harness (never conversation history or unrelated host configs) and
     atomically syncs back any refreshed OAuth token on cleanup.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Iterable

from nexttex import sandbox
from nexttex.atomic import write_atomically
from nexttex.harness.registry import (
    agy_token_path,
    apply_proxy_env,
    claude_config_dir,
    codex_home_dir,
    harness_binary,
    host_cli_env,
    resolve_real_binary,
)

SANDBOX_HOME = "/opt/texbang-home"
NEUTRAL_BIN_DIR = "/opt/texbang-bin"

_SAFE_PASSTHROUGH_ENV = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "COLORTERM",
    "TEXMFDIST",
    "TEXMFMAIN",
    "TEXMFLOCAL",
)

_USERNS_LOCK = threading.Lock()
_CACHED_USERNS: bool | None = None


def is_running_as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _probe_userns_support(bwrap_path: str) -> bool:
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
        sandbox.append_base_os_mounts(cmd, include_net_etc=False)
        cmd.extend(["--", "/bin/true"])
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=5, check=False)
            ok = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    with _USERNS_LOCK:
        _CACHED_USERNS = ok
    return ok


def _write_private_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def _sanitize_codex_config(raw_toml: str) -> str:
    """Keep model/provider keys while stripping host `[projects.*]` trust paths."""
    out: list[str] = []
    skipping_projects = False
    for line in raw_toml.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            skipping_projects = stripped.startswith("[projects.") or stripped == "[projects]"
        if not skipping_projects:
            out.append(line)
    return "\n".join(out).strip() + ("\n" if out else "")


def _minimal_claude_json(raw_text: str) -> bytes | None:
    """Extract only account/onboarding keys from `~/.claude.json`, never project lists."""
    try:
        data = json.loads(raw_text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    keep_keys = (
        "oauthAccount",
        "hasCompletedOnboarding",
        "userID",
        "numStartups",
        "lastOnboardingVersion",
        "primaryApiKey",
    )
    slim = {k: data[k] for k in keep_keys if k in data}
    if not slim:
        return None
    return json.dumps(slim, indent=2).encode("utf-8")


def _stage_account_credentials(
    harness_id: str,
    home_dir: Path,
    *,
    auth_home: Path | None = None,
) -> dict[str, tuple[Path, bytes]]:
    """Copy ONLY minimal auth files for `harness_id` from `auth_home` (or host home) into `home_dir`.

    Returns `{rel_path_in_home: (source_path, initial_bytes)}` for tokens that
    may refresh during the session and should be atomically synced back.
    """
    sync_back: dict[str, tuple[Path, bytes]] = {}
    base_home = Path(auth_home).resolve() if auth_home is not None else Path.home()

    if harness_id == "codex":
        codex_home = codex_home_dir(auth_home)
        auth_src = codex_home / "auth.json"
        initial = b""
        if auth_src.is_file():
            initial = auth_src.read_bytes()
            _write_private_bytes(home_dir / ".codex" / "auth.json", initial)
        sync_back[".codex/auth.json"] = (auth_src, initial)
        cfg_src = codex_home / "config.toml"
        initial_cfg = b""
        if cfg_src.is_file():
            try:
                clean = _sanitize_codex_config(cfg_src.read_text(encoding="utf-8", errors="replace"))
                if clean.strip():
                    initial_cfg = clean.encode("utf-8")
                    _write_private_bytes(home_dir / ".codex" / "config.toml", initial_cfg)
            except OSError:
                pass
        sync_back[".codex/config.toml"] = (cfg_src, initial_cfg)

    elif harness_id == "agy":
        token_src = agy_token_path(auth_home)
        agy_src_dir = token_src.parent
        rel_dir = Path(".gemini") / "antigravity-cli"
        initial = b""
        if token_src.is_file():
            initial = token_src.read_bytes()
            _write_private_bytes(home_dir / rel_dir / "antigravity-oauth-token", initial)
        sync_back[str(rel_dir / "antigravity-oauth-token")] = (token_src, initial)
        for optional_name in ("installation_id", "settings.json"):
            src = agy_src_dir / optional_name
            initial_opt = b""
            if src.is_file():
                try:
                    initial_opt = src.read_bytes()
                    _write_private_bytes(home_dir / rel_dir / optional_name, initial_opt)
                except OSError:
                    pass
            if optional_name == "settings.json":
                sync_back[str(rel_dir / "settings.json")] = (src, initial_opt)

    elif harness_id == "claude":
        claude_dir = claude_config_dir(auth_home)
        cred_src = claude_dir / ".credentials.json"
        initial = b""
        if cred_src.is_file():
            initial = cred_src.read_bytes()
            _write_private_bytes(home_dir / ".claude" / ".credentials.json", initial)
        sync_back[".claude/.credentials.json"] = (cred_src, initial)
        settings_src = claude_dir / "settings.json"
        initial_settings = b""
        if settings_src.is_file():
            try:
                initial_settings = settings_src.read_bytes()
                _write_private_bytes(home_dir / ".claude" / "settings.json", initial_settings)
            except OSError:
                pass
        sync_back[".claude/settings.json"] = (settings_src, initial_settings)
        cfg_src = claude_dir / ".claude.json"
        legacy_cfg_src = base_home / ".claude.json"
        initial_cfg = b""
        source_cfg = cfg_src if cfg_src.is_file() else (legacy_cfg_src if legacy_cfg_src.is_file() else None)
        if source_cfg is not None:
            try:
                raw_cfg = source_cfg.read_text(encoding="utf-8", errors="replace")
                staged_cfg = raw_cfg.encode("utf-8") if auth_home is not None else _minimal_claude_json(raw_cfg)
                if staged_cfg:
                    initial_cfg = staged_cfg
                    _write_private_bytes(home_dir / ".claude" / ".claude.json", staged_cfg)
            except OSError:
                pass
        if auth_home is not None:
            sync_back[".claude/.claude.json"] = (cfg_src, initial_cfg)

    return sync_back


def _is_under_usr(path: Path) -> bool:
    s = str(path)
    return s == "/usr" or s.startswith("/usr/") or s.startswith("/bin/") or s.startswith("/sbin/")


def _is_sensitive_host_root(path: Path) -> bool:
    s = str(path)
    home = str(Path.home())
    return s == "/root" or s.startswith("/root/") or s == home or s.startswith(home + "/")


@dataclass
class PreparedHarnessExec:
    argv: list[str]
    env: dict[str, str]
    cwd: str
    sandboxed: bool
    staging_home: Path | None = None
    _sync_back: dict[str, tuple[Path, bytes]] = field(default_factory=dict)
    _cleaned: bool = False

    def cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        if self.staging_home is None:
            return
        try:
            for rel, (host_path, initial_bytes) in self._sync_back.items():
                staged = self.staging_home / rel
                if not staged.is_file():
                    continue
                try:
                    updated = staged.read_bytes()
                except OSError:
                    continue
                if updated and updated != initial_bytes:
                    try:
                        host_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        write_atomically(host_path, updated, mode=0o600)
                    except OSError:
                        pass
        finally:
            shutil.rmtree(self.staging_home, ignore_errors=True)


def _ensure_home_layout(home_dir: Path) -> None:
    home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(home_dir, 0o700)
    except OSError:
        pass
    for subdir in (
        ".cache",
        ".config",
        ".local/share",
        ".local/state",
        ".texmf-var",
        ".codex",
        ".claude",
        ".gemini/antigravity-cli",
        ".dsh",
    ):
        (home_dir / subdir).mkdir(parents=True, exist_ok=True, mode=0o700)


def _build_bwrap_base(
    *,
    harness_id: str,
    bwrap_path: str,
    use_userns: bool,
    real_exe: str,
    clean_env: dict[str, str],
    extra_ro_paths: Iterable[Path | str] = (),
    include_python: bool = False,
    exclude_ro: set[str] | None = None,
) -> tuple[list[str], str]:
    """Assemble hardened bubblewrap prefix and neutral binary mount, returning `(cmd, sandbox_exe)`."""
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

    cmd.extend([
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ])
    sandbox.append_base_os_mounts(cmd, include_net_etc=True)

    ro_extra: list[Path] = []
    if include_python:
        ro_extra.extend(sandbox._python_ro_paths())

    for raw_ro in extra_ro_paths:
        p = Path(raw_ro)
        if p.exists() and not _is_under_usr(p) and not _is_sensitive_host_root(p):
            ro_extra.append(p)

    # Map non-/usr binary to neutral `/opt/texbang-bin/<name>` so `/root` or `/home` never appears.
    exe_path = Path(real_exe)
    if not exe_path.is_absolute():
        found = shutil.which(real_exe, path=clean_env.get("PATH"))
        if found:
            exe_path = Path(found)
    resolved_exe = exe_path.resolve() if exe_path.exists() else exe_path
    sandbox_exe = str(exe_path)
    mapped_extra_bins: list[tuple[Path, str]] = []
    if exe_path.is_absolute() and resolved_exe.exists() and not _is_under_usr(resolved_exe):
        if _is_sensitive_host_root(resolved_exe):
            if resolved_exe.is_file() and (
                resolved_exe.suffix != ".js" and not resolved_exe.read_bytes()[:32].startswith(b"#!/usr/bin/env node")
            ):
                neutral_target = f"{NEUTRAL_BIN_DIR}/{resolved_exe.name}"
                mapped_extra_bins.append((resolved_exe, neutral_target))
                sandbox_exe = neutral_target
            else:
                pkg_dir = resolved_exe.parent
                if pkg_dir.name == "lib" and (pkg_dir.parent / "package.json").is_file():
                    pkg_dir = pkg_dir.parent
                neutral_dir = f"{NEUTRAL_BIN_DIR}/{harness_id}-pkg"
                mapped_extra_bins.append((pkg_dir, neutral_dir))
                rel_in_pkg = resolved_exe.relative_to(pkg_dir).as_posix()
                sandbox_exe = f"{neutral_dir}/{rel_in_pkg}"
        else:
            ro_extra.append(resolved_exe.parent)
            if resolved_exe != exe_path:
                ro_extra.append(exe_path.parent)

    blocked = exclude_ro or set()
    seen_ro: set[str] = set()
    for path in sorted(sandbox._dedup_paths(ro_extra), key=lambda p: (len(p.parts), str(p))):
        key = str(path)
        if key in blocked or key in seen_ro:
            continue
        seen_ro.add(key)
        cmd.extend(["--ro-bind", key, key])

    if mapped_extra_bins:
        cmd.extend(["--dir", NEUTRAL_BIN_DIR])
        for host_src, sandbox_dst in mapped_extra_bins:
            cmd.extend(["--ro-bind", str(host_src), sandbox_dst])

    return cmd, sandbox_exe


def _resolve_sandbox_policy(mode: str | None) -> tuple[bool, sandbox.SandboxStatus]:
    running_root = is_running_as_root()
    effective_mode = mode if mode in sandbox.VALID_SANDBOX_MODES else sandbox.resolve_sandbox_mode()
    if running_root and effective_mode == "off":
        raise sandbox.SandboxUnavailableError(
            "Refusing to run CLI harness as root with sandbox mode=off."
        )
    probe_mode = "strict" if running_root else effective_mode
    status = sandbox.probe_sandbox(mode=probe_mode)
    if running_root and not status.available:
        raise sandbox.SandboxUnavailableError(
            f"Refusing to run CLI harness as root without bubblewrap: {status.reason}"
        )
    if probe_mode == "strict" and not status.available:
        raise sandbox.SandboxUnavailableError(
            f"Sandbox strict mode enabled, but bubblewrap is unavailable: {status.reason}"
        )
    return running_root, status


def _scrubbed_env(harness_id: str) -> dict[str, str]:
    clean_env: dict[str, str] = {}
    for key in _SAFE_PASSTHROUGH_ENV:
        val = os.environ.get(key)
        if val is not None:
            clean_env[key] = val
    clean_env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    clean_env.setdefault("TERM", "xterm-256color")
    return apply_proxy_env(clean_env, harness_id)


def prepare_harness_exec(
    harness_id: str,
    argv: list[str],
    *,
    project_root: Path,
    auth_mode: str = "account",
    auth_home: Path | None = None,
    staging_files: dict[str, bytes] | None = None,
    env_overrides: dict[str, str] | None = None,
    extra_ro_paths: Iterable[Path | str] = (),
    extra_rw_bindings: dict[Path, str] | None = None,
    skip_credential_staging: bool = False,
    include_python: bool = False,
    mode: str | None = None,
) -> PreparedHarnessExec:
    """Wrap a CLI harness command in a hardened project-scoped bubblewrap sandbox.

    Always fails closed when running as `root` if bubblewrap is unavailable or
    explicitly turned off.
    """
    if not argv:
        raise ValueError("Harness argv must not be empty.")

    resolved_project = Path(project_root).resolve()
    running_root, status = _resolve_sandbox_policy(mode)
    clean_env = _scrubbed_env(harness_id)

    # Resolve real executable (unwrapping host-home proxy wrappers like root's agy).
    raw_exe = argv[0]
    real_exe = resolve_real_binary(harness_id, raw_exe) or raw_exe
    inner_argv = [real_exe, *argv[1:]]

    # Create isolated ephemeral staging HOME directory (0700).
    staging_home = Path(tempfile.mkdtemp(prefix=f"texbang-harness-{harness_id}-"))
    _ensure_home_layout(staging_home)

    sync_back: dict[str, tuple[Path, bytes]] = {}
    try:
        if auth_mode == "account" and not skip_credential_staging:
            sync_back = _stage_account_credentials(harness_id, staging_home, auth_home=auth_home)
        for rel_path, content in (staging_files or {}).items():
            target = (staging_home / rel_path).resolve()
            if not target.is_relative_to(staging_home.resolve()):
                raise ValueError(f"Invalid staging path: {rel_path}")
            _write_private_bytes(target, content)
    except BaseException:
        shutil.rmtree(staging_home, ignore_errors=True)
        raise

    # Sort rw bindings shallowest sandbox destination first so nested overlays
    # (e.g. `/opt/texbang-home/.codex` then `/opt/texbang-home/.codex/sessions`)
    # always mount in deterministic parent-before-child order.
    ordered_rw: list[tuple[Path, str]] = sorted(
        ((Path(h).resolve(), dst.rstrip("/")) for h, dst in (extra_rw_bindings or {}).items()),
        key=lambda item: (len(Path(item[1]).parts), item[1]),
    )

    # Non-sandboxed fallback (only reachable on non-root hosts like Windows/macOS/dev-off).
    if not status.active:
        fallback_env = dict(clean_env)
        fallback_env["HOME"] = str(staging_home)
        fallback_env["XDG_CACHE_HOME"] = str(staging_home / ".cache")
        fallback_env["XDG_CONFIG_HOME"] = str(staging_home / ".config")
        fallback_env["XDG_DATA_HOME"] = str(staging_home / ".local" / "share")
        fallback_env["XDG_STATE_HOME"] = str(staging_home / ".local" / "state")
        # Map top-level persistent sandbox home bindings to real host paths via symlinks
        # and env translation so non-sandboxed runs persist config identically to bwrap.
        sandbox_prefix = SANDBOX_HOME.rstrip("/") + "/"
        bound_top_dsts: list[tuple[str, Path]] = []
        for host_rw, sandbox_dst in ordered_rw:
            host_rw.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not sandbox_dst.startswith(sandbox_prefix):
                continue
            if any(sandbox_dst.startswith(prev_dst + "/") for prev_dst, _ in bound_top_dsts):
                continue
            rel = sandbox_dst[len(sandbox_prefix):]
            link_target = staging_home / rel
            if link_target.exists() or link_target.is_symlink():
                if link_target.is_dir() and not link_target.is_symlink():
                    shutil.rmtree(link_target, ignore_errors=True)
                else:
                    link_target.unlink(missing_ok=True)
            link_target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.symlink(host_rw, link_target)
            except OSError:
                pass
            bound_top_dsts.append((sandbox_dst, host_rw))

        def _translate_fallback(val: str) -> str:
            for dst, host_p in sorted(bound_top_dsts, key=lambda x: len(x[0]), reverse=True):
                if val == dst or val.startswith(dst + "/"):
                    return str(host_p) + val[len(dst):]
            return val.replace(SANDBOX_HOME, str(staging_home))

        translated_argv = [_translate_fallback(arg) for arg in inner_argv]
        if env_overrides:
            for k, v in env_overrides.items():
                fallback_env[k] = _translate_fallback(v)
        return PreparedHarnessExec(
            argv=translated_argv,
            env=fallback_env,
            cwd=str(resolved_project),
            sandboxed=False,
            staging_home=staging_home,
            _sync_back=sync_back,
        )

    # Hardened Linux bubblewrap assembly.
    use_userns = _probe_userns_support(status.bwrap_path)
    if running_root and not use_userns:
        shutil.rmtree(staging_home, ignore_errors=True)
        raise sandbox.SandboxUnavailableError(
            "Refusing to run CLI harness as root because bubblewrap user namespace isolation failed."
        )

    cmd, sandbox_exe = _build_bwrap_base(
        harness_id=harness_id,
        bwrap_path=status.bwrap_path,
        use_userns=use_userns,
        real_exe=real_exe,
        clean_env=clean_env,
        extra_ro_paths=extra_ro_paths,
        include_python=include_python,
        exclude_ro={str(resolved_project)},
    )
    inner_argv[0] = sandbox_exe

    # Bind ONLY staging HOME, optional per-user/per-project private state bindings, and the single active project directory.
    cmd.extend([
        "--bind",
        str(staging_home),
        SANDBOX_HOME,
    ])
    for host_path, sandbox_dst in ordered_rw:
        host_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        cmd.extend(["--bind", str(host_path), sandbox_dst])
    cmd.extend([
        "--bind",
        str(resolved_project),
        str(resolved_project),
        "--chdir",
        str(resolved_project),
        "--",
        *inner_argv,
    ])

    sandbox_env = dict(clean_env)
    sandbox_env["HOME"] = SANDBOX_HOME
    sandbox_env["TMPDIR"] = "/tmp"
    sandbox_env["XDG_CACHE_HOME"] = f"{SANDBOX_HOME}/.cache"
    sandbox_env["XDG_CONFIG_HOME"] = f"{SANDBOX_HOME}/.config"
    sandbox_env["XDG_DATA_HOME"] = f"{SANDBOX_HOME}/.local/share"
    sandbox_env["XDG_STATE_HOME"] = f"{SANDBOX_HOME}/.local/state"
    sandbox_env["TEXMFVAR"] = f"{SANDBOX_HOME}/.texmf-var"
    if env_overrides:
        sandbox_env.update(env_overrides)

    return PreparedHarnessExec(
        argv=cmd,
        env=sandbox_env,
        cwd=str(resolved_project),
        sandboxed=True,
        staging_home=staging_home,
        _sync_back=sync_back,
    )


def prepare_harness_login_exec(
    harness_id: str,
    argv: list[str],
    *,
    auth_home: Path | None = None,
    env_overrides: dict[str, str] | None = None,
    mode: str | None = None,
) -> PreparedHarnessExec:
    """Wrap an interactive per-user CLI login/logout command in hardened `bwrap`.

    Binds ONLY that user's private `auth_home` as `/opt/texbang-home` (never
    exposing `/root`, project folders, `texbang.db`, `.env`, or other users'
    credentials) and fails closed under `root` if `bwrap` is unavailable.
    """
    if not argv:
        raise ValueError("Harness login argv must not be empty.")

    raw_exe = argv[0]
    real_exe = resolve_real_binary(harness_id, raw_exe) or raw_exe
    inner_argv = [real_exe, *argv[1:]]

    if auth_home is None:
        env = host_cli_env(harness_id)
        env["TERM"] = "xterm-256color"
        if env_overrides:
            env.update(env_overrides)
        return PreparedHarnessExec(
            argv=inner_argv,
            env=env,
            cwd=str(Path.home()),
            sandboxed=False,
            staging_home=None,
        )

    target_home = Path(auth_home).resolve()
    _ensure_home_layout(target_home)

    running_root, status = _resolve_sandbox_policy(mode)
    clean_env = _scrubbed_env(harness_id)

    if not status.active:
        fallback_env = host_cli_env(harness_id, auth_home=target_home)
        fallback_env["TERM"] = "xterm-256color"
        if env_overrides:
            for k, v in env_overrides.items():
                fallback_env[k] = v.replace(SANDBOX_HOME, str(target_home))
        return PreparedHarnessExec(
            argv=inner_argv,
            env=fallback_env,
            cwd=str(target_home),
            sandboxed=False,
            staging_home=None,
        )

    use_userns = _probe_userns_support(status.bwrap_path)
    if running_root and not use_userns:
        raise sandbox.SandboxUnavailableError(
            "Refusing to run CLI harness login as root because bubblewrap user namespace isolation failed."
        )

    cmd, sandbox_exe = _build_bwrap_base(
        harness_id=harness_id,
        bwrap_path=status.bwrap_path,
        use_userns=use_userns,
        real_exe=real_exe,
        clean_env=clean_env,
        exclude_ro={str(target_home)},
    )
    inner_argv[0] = sandbox_exe
    cmd.extend([
        "--bind",
        str(target_home),
        SANDBOX_HOME,
        "--chdir",
        SANDBOX_HOME,
        "--",
        *inner_argv,
    ])

    sandbox_env = dict(clean_env)
    sandbox_env["HOME"] = SANDBOX_HOME
    sandbox_env["TMPDIR"] = "/tmp"
    sandbox_env["CODEX_HOME"] = f"{SANDBOX_HOME}/.codex"
    sandbox_env["CLAUDE_CONFIG_DIR"] = f"{SANDBOX_HOME}/.claude"
    sandbox_env["AGY_GEMINI_DIR"] = f"{SANDBOX_HOME}/.gemini"
    sandbox_env["XDG_CACHE_HOME"] = f"{SANDBOX_HOME}/.cache"
    sandbox_env["XDG_CONFIG_HOME"] = f"{SANDBOX_HOME}/.config"
    sandbox_env["XDG_DATA_HOME"] = f"{SANDBOX_HOME}/.local/share"
    sandbox_env["XDG_STATE_HOME"] = f"{SANDBOX_HOME}/.local/state"
    sandbox_env["TERM"] = "xterm-256color"
    if env_overrides:
        sandbox_env.update(env_overrides)

    return PreparedHarnessExec(
        argv=cmd,
        env=sandbox_env,
        cwd=str(target_home),
        sandboxed=True,
        staging_home=None,
    )
