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
from typing import Callable, Iterable

from nexttex import sandbox
from nexttex.atomic import NotAFile, write_atomically
from nexttex.safepath import (
    ensure_private_dir_nofollow,
    has_symlink_component,
    open_nofollow,
    read_bytes_nofollow,
    read_text_nofollow,
    safe_subpath,
)
from nexttex.harness.config_store import (
    minimal_claude_json as _minimal_claude_json,
    sanitize_agy_settings as _sanitize_agy_settings,
    sanitize_codex_config as _sanitize_codex_config,
)
from nexttex.harness.registry import (
    agy_token_path,
    apply_no_update_env,
    apply_proxy_env,
    claude_config_dir,
    codex_home_dir,
    harness_binary,
    host_cli_env,
    resolve_real_binary,
)

SANDBOX_HOME = "/opt/texbang-home"
NEUTRAL_BIN_DIR = "/opt/texbang-bin"

_ACCOUNT_TOKENS = frozenset((
    ".codex/auth.json",
    ".claude/.credentials.json",
    ".gemini/antigravity-cli/antigravity-oauth-token",
))
_TOKEN_SYNC_LOCK = threading.Lock()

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


def is_running_as_root() -> bool:
    return sandbox.is_running_as_root()


def _probe_userns_support(bwrap_path: str) -> bool:
    return sandbox.probe_userns_support(bwrap_path)


def _read_magic_head(path: Path, count: int = 32) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(count)
    except OSError:
        return b""


def _write_private_bytes(path: Path, data: bytes, *, root: Path | None = None) -> None:
    if root is not None:
        rel_parent = path.parent.relative_to(root)
        ensure_private_dir_nofollow(root, *rel_parent.parts, mode=0o700)
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise PermissionError(f"Refusing to write through symlink: {path}")
    fd = open_nofollow(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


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
    root_guard = base_home if auth_home is not None else None

    if harness_id == "codex":
        codex_home = codex_home_dir(auth_home)
        auth_src = codex_home / "auth.json"
        initial = b""
        raw_auth = read_bytes_nofollow(auth_src, root=root_guard)
        if raw_auth is not None:
            initial = raw_auth
            _write_private_bytes(home_dir / ".codex" / "auth.json", initial, root=home_dir)
        sync_back[".codex/auth.json"] = (auth_src, initial)
        cfg_src = codex_home / "config.toml"
        initial_cfg = b""
        raw_cfg = read_text_nofollow(cfg_src, root=root_guard, errors="replace")
        if raw_cfg is not None:
            clean = _sanitize_codex_config(raw_cfg)
            if clean.strip():
                initial_cfg = clean.encode("utf-8")
                _write_private_bytes(home_dir / ".codex" / "config.toml", initial_cfg, root=home_dir)
        if auth_home is not None:
            sync_back[".codex/config.toml"] = (cfg_src, initial_cfg)

    elif harness_id == "agy":
        token_src = agy_token_path(auth_home)
        agy_src_dir = token_src.parent
        rel_dir = Path(".gemini") / "antigravity-cli"
        initial = b""
        raw_tok = read_bytes_nofollow(token_src, root=root_guard)
        if raw_tok is not None:
            initial = raw_tok
            _write_private_bytes(home_dir / rel_dir / "antigravity-oauth-token", initial, root=home_dir)
        sync_back[(rel_dir / "antigravity-oauth-token").as_posix()] = (token_src, initial)
        for optional_name in ("installation_id", "settings.json"):
            src = agy_src_dir / optional_name
            initial_opt = b""
            if optional_name == "settings.json" and auth_home is None:
                raw_text = read_text_nofollow(src, root=root_guard, errors="replace")
                if raw_text is not None:
                    clean_dict = _sanitize_agy_settings(raw_text)
                    initial_opt = (json.dumps(clean_dict, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
                    _write_private_bytes(home_dir / rel_dir / optional_name, initial_opt, root=home_dir)
            else:
                raw_opt = read_bytes_nofollow(src, root=root_guard)
                if raw_opt is not None:
                    initial_opt = raw_opt
                    _write_private_bytes(home_dir / rel_dir / optional_name, initial_opt, root=home_dir)
                if optional_name == "settings.json":
                    sync_back[(rel_dir / "settings.json").as_posix()] = (src, initial_opt)

    elif harness_id == "claude":
        claude_dir = claude_config_dir(auth_home)
        cred_src = claude_dir / ".credentials.json"
        initial = b""
        raw_cred = read_bytes_nofollow(cred_src, root=root_guard)
        if raw_cred is not None:
            initial = raw_cred
            _write_private_bytes(home_dir / ".claude" / ".credentials.json", initial, root=home_dir)
        sync_back[".claude/.credentials.json"] = (cred_src, initial)
        settings_src = claude_dir / "settings.json"
        initial_settings = b""
        raw_settings = read_bytes_nofollow(settings_src, root=root_guard)
        if raw_settings is not None:
            initial_settings = raw_settings
            _write_private_bytes(home_dir / ".claude" / "settings.json", initial_settings, root=home_dir)
        sync_back[".claude/settings.json"] = (settings_src, initial_settings)
        cfg_src = claude_dir / ".claude.json"
        legacy_cfg_src = base_home / ".claude.json"
        initial_cfg = b""
        raw_cfg = read_text_nofollow(cfg_src, root=root_guard, errors="replace")
        if raw_cfg is None:
            raw_cfg = read_text_nofollow(legacy_cfg_src, root=root_guard, errors="replace")
        if raw_cfg is not None:
            staged_cfg = raw_cfg.encode("utf-8") if auth_home is not None else _minimal_claude_json(raw_cfg)
            if staged_cfg:
                initial_cfg = staged_cfg
                _write_private_bytes(home_dir / ".claude" / ".claude.json", staged_cfg, root=home_dir)
        if auth_home is not None:
            sync_back[".claude/.claude.json"] = (cfg_src, initial_cfg)

    return sync_back


def _is_under_usr(path: Path) -> bool:
    return sandbox.is_under_system_usr(path)


def _is_sensitive_host_root(path: Path) -> bool:
    candidates = [str(path)]
    try:
        resolved = str(path.resolve())
        if resolved not in candidates:
            candidates.append(resolved)
    except OSError:
        pass
    home = str(Path.home())
    for s in candidates:
        if (
            s == "/root"
            or s.startswith("/root/")
            or s == "/home"
            or s.startswith("/home/")
            or s == home
            or s.startswith(home + "/")
        ):
            return True
    return False


@dataclass
class PreparedHarnessExec:
    argv: list[str]
    env: dict[str, str]
    cwd: str
    sandboxed: bool
    staging_home: Path | None = None
    _sync_back: dict[str, tuple[Path, bytes]] = field(default_factory=dict)
    _cleaned: bool = False
    close_mcp: Callable[[], None] | None = None

    def cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        if self.close_mcp:
            self.close_mcp()
        if self.staging_home is None:
            return
        try:
            for rel, (host_path, initial_bytes) in self._sync_back.items():
                staged = safe_subpath(self.staging_home, rel, must_exist=True)
                if staged is None:
                    continue
                updated = read_bytes_nofollow(staged, root=self.staging_home)
                if not updated or updated == initial_bytes:
                    continue
                try:
                    if rel in _ACCOUNT_TOKENS:
                        # Another window may have refreshed the token, or the user
                        # may have signed out while this private HOME was alive.
                        with _TOKEN_SYNC_LOCK:
                            if has_symlink_component(host_path):
                                continue
                            if read_bytes_nofollow(host_path) != initial_bytes:
                                continue
                            write_atomically(host_path, updated, mode=0o600)
                    elif not host_path.is_symlink():
                        host_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        write_atomically(host_path, updated, mode=0o600)
                except (NotAFile, OSError):
                    pass
        finally:
            shutil.rmtree(self.staging_home, ignore_errors=True)


def _ensure_home_layout(home_dir: Path) -> None:
    ensure_private_dir_nofollow(home_dir, mode=0o700)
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
        ensure_private_dir_nofollow(home_dir, subdir, mode=0o700)


def map_neutral_binary(host_binary: Path, label: str) -> tuple[Path, str, str]:
    """Map a host executable (or Node package) to a neutral `/opt/texbang-bin/...` target.

    Returns `(host_mount_src, sandbox_mount_dst, sandbox_exe_path)`.
    """
    resolved = host_binary.resolve() if host_binary.exists() else host_binary
    head = _read_magic_head(resolved, 32)
    if resolved.is_file() and (
        resolved.suffix != ".js" and not head.startswith(b"#!/usr/bin/env node")
    ):
        neutral_target = f"{NEUTRAL_BIN_DIR}/{resolved.name}"
        return resolved, neutral_target, neutral_target
    pkg_dir = resolved.parent
    if pkg_dir.name == "lib" and (pkg_dir.parent / "package.json").is_file():
        pkg_dir = pkg_dir.parent
    neutral_dir = f"{NEUTRAL_BIN_DIR}/{label}-pkg"
    rel_in_pkg = resolved.relative_to(pkg_dir).as_posix()
    return pkg_dir, neutral_dir, f"{neutral_dir}/{rel_in_pkg}"


def _build_bwrap_base(
    *,
    harness_id: str,
    bwrap_path: str,
    use_userns: bool,
    real_exe: str,
    clean_env: dict[str, str],
    extra_ro_paths: Iterable[Path | str] = (),
    extra_ro_bindings: dict[Path, str] | None = None,
    include_python: bool = False,
    exclude_ro: set[str] | None = None,
) -> tuple[list[str], str]:
    """Assemble hardened bubblewrap prefix and neutral binary mount, returning `(cmd, sandbox_exe)`."""
    cmd = sandbox.build_bwrap_base_args(
        bwrap_path,
        use_userns=use_userns,
        allow_network=True,
        include_net_etc=True,
    )

    ro_extra: list[Path] = []
    python_ro_set: set[str] = set()
    if include_python:
        py_paths = sandbox.python_ro_paths()
        ro_extra.extend(py_paths)
        python_ro_set = {str(p) for p in sandbox.dedup_paths(py_paths)}

    for raw_ro in extra_ro_paths:
        p = Path(raw_ro)
        if not p.exists():
            continue
        try:
            resolved_ro = p.resolve()
        except OSError:
            continue
        if not _is_under_usr(resolved_ro) and not _is_sensitive_host_root(p) and not _is_sensitive_host_root(resolved_ro):
            ro_extra.append(resolved_ro)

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
        if _is_sensitive_host_root(resolved_exe) or _is_sensitive_host_root(exe_path):
            host_src, sandbox_dst, sandbox_exe = map_neutral_binary(resolved_exe, harness_id)
            mapped_extra_bins.append((host_src, sandbox_dst))
        else:
            ro_extra.append(resolved_exe.parent)
            if resolved_exe != exe_path and not _is_sensitive_host_root(exe_path.parent):
                ro_extra.append(exe_path.parent)

    for raw_src, raw_dst in (extra_ro_bindings or {}).items():
        src_p = Path(raw_src)
        if src_p.exists():
            mapped_extra_bins.append((src_p.resolve(), raw_dst.rstrip("/")))

    blocked = exclude_ro or set()
    seen_ro: set[str] = set()
    for path in sorted(sandbox.dedup_paths(ro_extra), key=lambda p: (len(p.parts), str(p))):
        key = str(path)
        if key in blocked or key in seen_ro:
            continue
        if key not in python_ro_set and _is_sensitive_host_root(path):
            continue
        seen_ro.add(key)
        cmd.extend(["--ro-bind", key, key])

    if mapped_extra_bins:
        cmd.extend(["--dir", NEUTRAL_BIN_DIR])
        seen_dsts: set[str] = set()
        for host_src, sandbox_dst in mapped_extra_bins:
            if sandbox_dst in seen_dsts:
                continue
            seen_dsts.add(sandbox_dst)
            cmd.extend(["--ro-bind", str(host_src), sandbox_dst])

    return cmd, sandbox_exe


def _resolve_sandbox_policy(mode: str | None, *, multiuser: bool = False) -> tuple[bool, sandbox.SandboxStatus]:
    return sandbox.resolve_bwrap_policy(
        mode,
        multiuser=multiuser,
        running_root=is_running_as_root(),
        subject="CLI harness",
    )


def _scrubbed_env(harness_id: str) -> dict[str, str]:
    clean_env: dict[str, str] = {}
    for key in _SAFE_PASSTHROUGH_ENV:
        val = os.environ.get(key)
        if val is not None:
            clean_env[key] = val
    clean_env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    clean_env.setdefault("TERM", "xterm-256color")
    return apply_no_update_env(apply_proxy_env(clean_env, harness_id), harness_id)


def _project_config_masks(project: Path) -> list[str]:
    """Hide project hooks, MCP servers and plugins from noninteractive clients.

    Keep the two prompt mirrors from workspace_sync visible read-only. A
    symlink at a mask destination cannot safely be shadowed by a directory
    mount, so reject it before staging any credentials.
    """
    masks: list[str] = []
    mirrors = {".agents": "skills", ".claude": "commands"}
    for name in (".codex", ".agents", ".agent", "_agents", "_agent", ".claude"):
        directory = safe_subpath(project, name)
        if directory is None:
            raise PermissionError(f"Refusing symlinked project configuration: {name}")
        if not directory.is_dir():
            continue
        masks.extend(["--tmpfs", str(directory)])
        if name in mirrors:
            mirror = safe_subpath(directory, mirrors[name], must_exist=True)
            if mirror is not None and mirror.is_dir():
                masks.extend(["--ro-bind", str(mirror), str(mirror)])
        masks.extend(["--remount-ro", str(directory)])
    return masks


def prepare_harness_exec(
    harness_id: str,
    argv: list[str],
    *,
    project_root: Path,
    auth_mode: str = "account",
    auth_home: Path | None = None,
    staging_files: dict[str, bytes] | None = None,
    preferences: dict[str, Path] | None = None,
    env_overrides: dict[str, str] | None = None,
    extra_ro_paths: Iterable[Path | str] = (),
    extra_ro_bindings: dict[Path, str] | None = None,
    extra_rw_bindings: dict[Path, str] | None = None,
    skip_credential_staging: bool = False,
    isolate_project_config: bool = False,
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
    running_root, status = _resolve_sandbox_policy(mode, multiuser=auth_home is not None)
    clean_env = _scrubbed_env(harness_id)
    config_masks = _project_config_masks(resolved_project) if status.active and isolate_project_config else []

    # Resolve real executable (unwrapping host-home proxy wrappers like root's agy).
    raw_exe = argv[0]
    real_exe = resolve_real_binary(harness_id, raw_exe) or raw_exe
    inner_argv = [real_exe, *argv[1:]]

    # Create isolated ephemeral staging HOME directory (0700).
    staging_home = Path(tempfile.mkdtemp(prefix=f"texbang-harness-{harness_id}-"))
    _ensure_home_layout(staging_home)

    sync_back: dict[str, tuple[Path, bytes]] = {}
    validated_rw: list[tuple[Path, str]] = []
    resolved_auth_home = Path(auth_home).resolve() if auth_home is not None else None
    try:
        if auth_mode == "account" and not skip_credential_staging:
            sync_back = _stage_account_credentials(harness_id, staging_home, auth_home=auth_home)
        # A managed terminal shares preferences without sharing a vendor's
        # history, search index, or databases with another conversation.
        for rel, src in (preferences or {}).items():
            initial = read_bytes_nofollow(src, root=src.parent) or b""
            if initial:
                _write_private_bytes(staging_home / rel, initial, root=staging_home)
            sync_back[rel] = (src, initial)
        for rel_path, content in (staging_files or {}).items():
            target = safe_subpath(staging_home, rel_path)
            if target is None:
                raise ValueError(f"Invalid staging path: {rel_path}")
            _write_private_bytes(target, content, root=staging_home)
            # An ephemeral staging overlay (e.g. project-only trust/model seed) must never
            # be synced back over the host's real configuration file on cleanup.
            norm_rel = Path(rel_path.replace("\\", "/")).as_posix().lstrip("/")
            sync_back.pop(norm_rel, None)

        for raw_host, raw_dst in (extra_rw_bindings or {}).items():
            host_p = Path(raw_host)
            if host_p.is_symlink():
                raise PermissionError(f"Refusing symlink RW bind mount: {host_p}")
            if resolved_auth_home is not None:
                try:
                    rel_to_auth = host_p.relative_to(auth_home) if auth_home is not None else None
                except ValueError:
                    try:
                        rel_to_auth = host_p.relative_to(resolved_auth_home)
                    except ValueError:
                        rel_to_auth = None
                if rel_to_auth is not None:
                    checked = safe_subpath(resolved_auth_home, *rel_to_auth.parts) if rel_to_auth.parts else resolved_auth_home
                    if checked is None or has_symlink_component(host_p, stop_at=resolved_auth_home):
                        raise PermissionError(f"Refusing escaped auth_home RW bind mount: {host_p}")
            if has_symlink_component(host_p, stop_at=resolved_project):
                try:
                    host_p.relative_to(resolved_project)
                    raise PermissionError(f"Refusing symlinked project RW bind mount: {host_p}")
                except ValueError:
                    pass
            validated_rw.append((host_p.resolve(), raw_dst.rstrip("/")))
    except BaseException:
        shutil.rmtree(staging_home, ignore_errors=True)
        raise

    # Sort rw bindings shallowest sandbox destination first so nested overlays
    # (e.g. `/opt/texbang-home/.codex` then `/opt/texbang-home/.codex/sessions`)
    # always mount in deterministic parent-before-child order.
    ordered_rw: list[tuple[Path, str]] = sorted(
        validated_rw,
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
            for host_ro, dst_ro in (extra_ro_bindings or {}).items():
                clean_dst = dst_ro.rstrip("/")
                if val == clean_dst or val.startswith(clean_dst + "/"):
                    return str(Path(host_ro).resolve()) + val[len(clean_dst):]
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
        extra_ro_bindings=extra_ro_bindings,
        include_python=include_python,
        exclude_ro={str(resolved_project)},
    )
    inner_argv[0] = sandbox_exe

    # Bind staging HOME and non-project private state bindings first.
    project_prefix = str(resolved_project).rstrip("/")
    outside_project_rw: list[tuple[Path, str]] = []
    inside_project_rw: list[tuple[Path, str]] = []
    for host_path, sandbox_dst in ordered_rw:
        if sandbox_dst == project_prefix or sandbox_dst.startswith(project_prefix + "/"):
            inside_project_rw.append((host_path, sandbox_dst))
        else:
            outside_project_rw.append((host_path, sandbox_dst))

    cmd.extend([
        "--bind",
        str(staging_home),
        SANDBOX_HOME,
    ])
    for host_path, sandbox_dst in outside_project_rw:
        ensure_private_dir_nofollow(host_path, mode=0o700)
        cmd.extend(["--bind", str(host_path), sandbox_dst])

    # Bind the single active project directory, immediately mask sensitive control
    # folders (`.git/hooks`, `.git/config`, `.nexttex`), and then mount explicit
    # safe project sub-bindings (such as `.nexttex/attachments` and `.nexttex/context`)
    # on top so they are never shadowed by the parent project bind or tmpfs mask.
    cmd.extend([
        "--bind",
        str(resolved_project),
        str(resolved_project),
    ])
    sandbox.append_project_masks(cmd, resolved_project)
    cmd.extend(config_masks)

    bound_inside_dsts = {dst for _, dst in inside_project_rw}
    nexttex_dir = resolved_project / ".nexttex"
    if nexttex_dir.is_dir() and not nexttex_dir.is_symlink():
        for safe_sub in ("attachments", "context"):
            sub_host = nexttex_dir / safe_sub
            sub_dst = str(sub_host)
            if sub_dst not in bound_inside_dsts and sub_host.is_dir() and not sub_host.is_symlink():
                inside_project_rw.append((sub_host.resolve(), sub_dst))
                bound_inside_dsts.add(sub_dst)
        inside_project_rw.sort(key=lambda item: (len(Path(item[1]).parts), item[1]))

    for host_path, sandbox_dst in inside_project_rw:
        host_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        cmd.extend(["--bind", str(host_path), sandbox_dst])

    cmd.extend([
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

    running_root, status = _resolve_sandbox_policy(mode, multiuser=True)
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
