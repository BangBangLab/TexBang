"""Probe-only registry for external CLI coding agent harnesses.

Display order is fixed: CodeX, Agy, Claude Code, DSH (followed by No agent in
the broader provider tuple). TexBang never bundles or installs these CLIs; it
only detects binaries already installed for the service account.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any

from nexttex.childenv import without_secrets
from nexttex.safepath import is_safe_regular_file, read_bytes_nofollow, read_text_nofollow, safe_subpath

CLI_HARNESSES: tuple[str, ...] = ("codex", "agy", "claude", "dsh")
ALL_PROVIDERS: tuple[str, ...] = ("codex", "agy", "claude", "dsh", "none")

DEFAULT_PROXY_PROVIDERS: tuple[str, ...] = ("codex", "agy", "claude")
DEFAULT_NO_PROXY = (
    "localhost,127.0.0.1,::1,127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
)

_WINDOWS_SUFFIXES = ("", ".exe", ".cmd", ".bat")
_POSIX_SUFFIXES = ("",)
_PROXY_KEYS = (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "ftp_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "FTP_PROXY",
)


@dataclass(frozen=True)
class HarnessSpec:
    id: str
    name: str
    supports_account: bool
    supports_api_key: bool
    proxy_by_default: bool
    binary_names: tuple[str, ...]
    env_override: str
    fake_auth_env: str
    default_base_url: str = ""
    default_model: str = ""

    def default_auth_mode(self) -> str:
        if self.supports_account:
            return "account"
        return "api_key"


HARNESS_SPECS: dict[str, HarnessSpec] = {
    "codex": HarnessSpec(
        id="codex",
        name="CodeX",
        supports_account=True,
        supports_api_key=True,
        proxy_by_default=True,
        binary_names=("codex",),
        env_override="NEXTTEX_CODEX_BINARY",
        fake_auth_env="NEXTTEX_FAKE_CODEX_AUTH",
    ),
    "agy": HarnessSpec(
        id="agy",
        name="Agy",
        supports_account=True,
        supports_api_key=False,
        proxy_by_default=True,
        binary_names=("agy",),
        env_override="NEXTTEX_AGY_BINARY",
        fake_auth_env="NEXTTEX_FAKE_AGY_AUTH",
    ),
    "claude": HarnessSpec(
        id="claude",
        name="Claude Code",
        supports_account=True,
        supports_api_key=True,
        proxy_by_default=True,
        binary_names=("claude",),
        env_override="NEXTTEX_CLAUDE_BINARY",
        fake_auth_env="NEXTTEX_FAKE_CLAUDE_AUTH",
    ),
    "dsh": HarnessSpec(
        id="dsh",
        name="DSH",
        supports_account=False,
        supports_api_key=True,
        proxy_by_default=False,
        binary_names=("dsh",),
        env_override="NEXTTEX_DSH_BINARY",
        fake_auth_env="NEXTTEX_FAKE_DSH_AUTH",
        default_base_url="",
        default_model="deepseek-flash",
    ),
}


@dataclass(frozen=True)
class HarnessStatus:
    id: str
    name: str
    installed: bool
    version: str
    supports_account: bool
    supports_api_key: bool
    account_logged_in: bool
    account_label: str
    reason: str = ""
    binary_path: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        """Return safe status metadata without leaking host filesystem paths."""
        return {
            "id": self.id,
            "name": self.name,
            "installed": self.installed,
            "version": self.version,
            "supportsAccount": self.supports_account,
            "supportsApiKey": self.supports_api_key,
            "accountLoggedIn": self.account_logged_in,
            "accountLabel": self.account_label,
            "reason": self.reason,
        }


_VERSION_LOCK = threading.Lock()
_VERSION_CACHE: dict[tuple[str, int], str] = {}


def harness_spec(harness_id: str) -> HarnessSpec:
    spec = HARNESS_SPECS.get(harness_id)
    if spec is None:
        raise ValueError(f"Unknown harness: {harness_id}")
    return spec


def harness_display_name(provider: str, default: str = "Claude Code") -> str:
    """Return the human-readable display name for `provider` from `HARNESS_SPECS`."""
    spec = HARNESS_SPECS.get(provider)
    return spec.name if spec is not None else default


def resolve_auth_mode(
    provider: str,
    requested_mode: str = "",
    *,
    api_key: str = "",
    base_url: str = "",
) -> str:
    """Resolve the effective auth mode (`account` | `api_key` | `""`) for `provider`."""
    if provider == "none":
        return ""
    spec = HARNESS_SPECS.get(provider)
    if spec is None:
        return ""
    if not spec.supports_account:
        return "api_key"
    if not spec.supports_api_key:
        return "account"
    clean = (requested_mode or "").strip().lower()
    if clean in ("account", "api_key"):
        return clean
    if (api_key or "").strip() or (base_url or "").strip():
        return "api_key"
    return spec.default_auth_mode()


def mask_key_tail(api_key: str) -> str:
    """Return the last 4 characters of `api_key`, or `""` for keys shorter than 4 chars."""
    clean = (api_key or "").strip()
    return clean[-4:] if len(clean) >= 4 else ""


def is_harness_ready(
    status: HarnessStatus,
    *,
    auth_mode: str,
    has_api_key: bool,
    base_url: str = "",
) -> bool:
    """Whether a probed CLI harness has both its binary and credentials ready to launch."""
    if not status.installed:
        return False
    if auth_mode == "api_key":
        return bool(has_api_key or (base_url or "").strip())
    return bool(status.account_logged_in)


def _search_dirs() -> list[Path]:
    home = Path.home()
    dirs: list[Path] = [
        home / ".local" / "bin",
        home / ".npm-global" / "bin",
        home / ".pnpm",
    ]
    if os.name != "nt":
        dirs.extend([Path("/usr/local/bin"), Path("/usr/bin")])
    return dirs


def harness_binary(harness_id: str) -> str | None:
    """Locate the installed CLI binary for `harness_id`, or return None."""
    spec = HARNESS_SPECS.get(harness_id)
    if spec is None:
        return None
    override = (os.environ.get(spec.env_override) or "").strip()
    if override:
        return override if os.path.exists(override) else None

    for name in spec.binary_names:
        found = shutil.which(name)
        if found:
            return found

    suffixes = _WINDOWS_SUFFIXES if os.name == "nt" else _POSIX_SUFFIXES
    for directory in _search_dirs():
        for name in spec.binary_names:
            for suffix in suffixes:
                candidate = directory / f"{name}{suffix}"
                if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                    return str(candidate)
    return None


def resolve_real_binary(harness_id: str, binary_path: str | None = None) -> str | None:
    """Resolve wrapper scripts (such as root's proxy wrapper around `agy-bin`) to the real executable.

    Inside a bubblewrap sandbox `$HOME` is an isolated tmpfs directory, so shell
    wrappers referencing `$HOME/.config/proxy/env.sh` or `$HOME/.local/bin/agy-bin`
    would fail. Returning the underlying real executable lets `sandbox_exec` mount
    the binary cleanly at a neutral path while applying proxy env vars directly.
    """
    binary = binary_path or harness_binary(harness_id)
    if not binary:
        return None
    path = Path(binary)
    if harness_id == "agy" and path.is_file():
        # Detect small shell wrapper next to `agy-bin`.
        try:
            if path.stat().st_size < 16_384:
                head = path.read_bytes()[:256]
                if head.startswith(b"#!"):
                    sibling = path.with_name("agy-bin")
                    if sibling.is_file() and os.access(sibling, os.X_OK):
                        return str(sibling)
        except OSError:
            pass
    return str(path)


def uses_harness_proxy(harness_id: str) -> bool:
    """Return True when `harness_id` should route through `TEXBANG_HARNESS_PROXY`."""
    raw = os.environ.get("TEXBANG_HARNESS_PROXY_PROVIDERS")
    if raw is None:
        spec = HARNESS_SPECS.get(harness_id)
        return bool(spec and spec.proxy_by_default)
    enabled = {item.strip().lower() for item in raw.split(",") if item.strip()}
    return harness_id.lower() in enabled


def _sanitize_no_proxy(raw: str) -> str:
    """Keep user/default NO_PROXY entries while blocking cloud metadata IP bypass."""
    parts = [item.strip() for item in raw.split(",") if item.strip()]
    filtered = [
        item for item in parts
        if item not in ("169.254.169.254", "169.254.0.0/16", "metadata.google.internal")
    ]
    return ",".join(filtered) or DEFAULT_NO_PROXY


def harness_proxy_env(harness_id: str) -> dict[str, str]:
    """Build proxy environment variables for `harness_id` (empty dict when direct)."""
    proxy_url = (os.environ.get("TEXBANG_HARNESS_PROXY") or "").strip()
    if not proxy_url or not uses_harness_proxy(harness_id):
        return {}
    no_proxy = _sanitize_no_proxy(
        (os.environ.get("TEXBANG_HARNESS_NO_PROXY") or "").strip() or DEFAULT_NO_PROXY
    )
    return {
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "all_proxy": proxy_url,
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": proxy_url,
        "no_proxy": no_proxy,
        "NO_PROXY": no_proxy,
    }


_NO_UPDATE_ENV_BY_HARNESS: dict[str, dict[str, str]] = {
    "codex": {
        "NO_UPDATE_NOTIFIER": "1",
    },
    "agy": {
        "AGY_CLI_DISABLE_AUTO_UPDATE": "1",
        "NO_UPDATE_NOTIFIER": "1",
    },
    "claude": {
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_UPDATES": "1",
        "DISABLE_UPGRADE_COMMAND": "1",
        "NO_UPDATE_NOTIFIER": "1",
    },
    "dsh": {
        "NO_UPDATE_NOTIFIER": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
    },
}


def apply_no_update_env(base_env: dict[str, str], harness_id: str) -> dict[str, str]:
    """Return a copy of `base_env` disabling interactive CLI self-update checks.

    Sandboxed harness processes cannot upgrade host-managed binaries, so update
    prompts are disabled in favor of the server's scheduled updater.
    """
    env = dict(base_env)
    env.update(_NO_UPDATE_ENV_BY_HARNESS.get(harness_id, {"NO_UPDATE_NOTIFIER": "1"}))
    return env


def apply_proxy_env(base_env: dict[str, str], harness_id: str) -> dict[str, str]:
    """Return a copy of `base_env` with proxy variables applied or scrubbed for `harness_id`."""
    env = dict(base_env)
    proxy_vars = harness_proxy_env(harness_id)
    if proxy_vars:
        env.update(proxy_vars)
    elif not uses_harness_proxy(harness_id):
        for key in _PROXY_KEYS:
            env.pop(key, None)
    return env


def codex_home_dir(auth_home: Path | None = None) -> Path:
    """Resolve `.codex` directory (per-user isolated when `auth_home` is set)."""
    if auth_home is not None:
        return Path(auth_home) / ".codex"
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))


def claude_config_dir(auth_home: Path | None = None) -> Path:
    """Resolve `.claude` config directory (per-user isolated when `auth_home` is set)."""
    if auth_home is not None:
        return Path(auth_home) / ".claude"
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))


def agy_token_path(auth_home: Path | None = None) -> Path:
    """Path where Antigravity CLI stores its Google OAuth token."""
    if auth_home is not None:
        return Path(auth_home) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    gemini_dir = os.environ.get("AGY_GEMINI_DIR") or str(Path.home() / ".gemini")
    app_dir = os.environ.get("AGY_APP_DATA_DIR") or "antigravity-cli"
    return Path(gemini_dir) / app_dir / "antigravity-oauth-token"


def host_cli_env(harness_id: str, *, auth_home: Path | None = None) -> dict[str, str]:
    """Build CLI subprocess env with proxy routing and isolated or host `HOME`.

    When `auth_home` is provided (multi-user mode), every harness config path
    (`HOME`, `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `AGY_GEMINI_DIR`, XDG dirs) is
    pinned strictly to that user's directory and host API keys are scrubbed.
    """
    base_env = without_secrets(os.environ) if auth_home is not None else dict(os.environ)
    env = apply_no_update_env(apply_proxy_env(base_env, harness_id), harness_id)
    if auth_home is not None:
        home_path = Path(auth_home).resolve()
        env["HOME"] = str(home_path)
        env["CODEX_HOME"] = str(home_path / ".codex")
        env["CLAUDE_CONFIG_DIR"] = str(home_path / ".claude")
        env["AGY_GEMINI_DIR"] = str(home_path / ".gemini")
        env["XDG_CACHE_HOME"] = str(home_path / ".cache")
        env["XDG_CONFIG_HOME"] = str(home_path / ".config")
        env["XDG_DATA_HOME"] = str(home_path / ".local" / "share")
        env["XDG_STATE_HOME"] = str(home_path / ".local" / "state")
        for secret_var in (
            "OPENAI_API_KEY",
            "CODEX_API_KEY",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_BASE_URL",
            "DEEPSEEK_API_KEY",
            "DEEPSEEK_BASE_URL",
            "AGY_APP_DATA_DIR",
        ):
            env.pop(secret_var, None)
    elif os.name != "nt" and not env.get("HOME"):
        env["HOME"] = str(Path.home())
    return env


def _probe_version(harness_id: str, binary: str) -> str:
    try:
        mtime = Path(binary).stat().st_mtime_ns
    except OSError:
        mtime = 0
    cache_key = (binary, mtime)
    with _VERSION_LOCK:
        cached = _VERSION_CACHE.get(cache_key)
    if cached is not None:
        return cached

    real_bin = resolve_real_binary(harness_id, binary) or binary
    env = host_cli_env(harness_id)
    version = ""
    try:
        proc = subprocess.run(
            [real_bin, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=8,
            check=False,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        if raw:
            first = raw.splitlines()[0].strip()
            match = re.search(r"(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?)", first)
            version = match.group(1) if match else first[:40]
    except (OSError, subprocess.SubprocessError):
        version = ""

    with _VERSION_LOCK:
        _VERSION_CACHE[cache_key] = version
    return version


def _probe_claude_account(binary: str, *, auth_home: Path | None = None) -> tuple[bool, str, str]:
    if auth_home is not None:
        resolved_home = Path(auth_home).resolve()
        cred_file = safe_subpath(resolved_home, ".claude", ".credentials.json", must_exist=True)
        cfg_file = (
            safe_subpath(resolved_home, ".claude", ".claude.json", must_exist=True)
            or safe_subpath(resolved_home, ".claude.json", must_exist=True)
        )
        raw_cred = read_text_nofollow(cred_file, root=resolved_home) if cred_file is not None else None
        raw_cfg = read_text_nofollow(cfg_file, root=resolved_home) if cfg_file is not None else None
        label = ""
        has_cfg_key = False
        if raw_cfg is not None:
            try:
                cfg_data = json.loads(raw_cfg)
                if isinstance(cfg_data, dict):
                    acct = cfg_data.get("oauthAccount")
                    if isinstance(acct, dict):
                        label = str(acct.get("emailAddress") or acct.get("displayName") or "").strip()
                    has_cfg_key = bool(cfg_data.get("primaryApiKey"))
            except ValueError:
                pass
        if raw_cred is not None:
            try:
                cred_data = json.loads(raw_cred)
                if isinstance(cred_data, dict) and bool(cred_data.get("claudeAiOauth")):
                    return True, label, ""
            except ValueError:
                pass
        if has_cfg_key:
            return True, label or "API Key", ""
        # Never execute unsandboxed host CLI against a sandbox-writable user `auth_home`.
        return False, "", ""

    env = host_cli_env("claude", auth_home=None)
    try:
        result = subprocess.run(
            [binary, "auth", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "", str(exc)

    text = (result.stdout or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logged_in = bool(text) and "not logged in" not in text.lower()
        return logged_in, "", "" if logged_in else text[:160]
    logged_in = bool(data.get("loggedIn"))
    label = str(data.get("email") or data.get("account") or data.get("plan") or "").strip()
    return logged_in, label, ""


def _probe_codex_account(binary: str, *, auth_home: Path | None = None) -> tuple[bool, str, str]:
    root_guard = Path(auth_home).resolve() if auth_home is not None else None
    if root_guard is not None:
        auth_file = safe_subpath(root_guard, ".codex", "auth.json", must_exist=True)
    else:
        auth_file = codex_home_dir(None) / "auth.json"
    # Fast symlink-safe check of `auth.json` first so we never leak API keys or run unsandboxed CLI on user homes.
    raw_auth = read_text_nofollow(auth_file, root=root_guard) if auth_file is not None else None
    if raw_auth is not None:
        try:
            payload = json.loads(raw_auth)
            if isinstance(payload, dict):
                tokens = payload.get("tokens")
                if isinstance(tokens, dict) and (
                    tokens.get("access_token") or tokens.get("refresh_token") or tokens.get("id_token")
                ):
                    return True, "ChatGPT", ""
                if payload.get("OPENAI_API_KEY"):
                    return True, "API Key", ""
        except ValueError:
            pass
    if auth_home is not None:
        # Never execute unsandboxed host CLI against a sandbox-writable user `auth_home`.
        return False, "", ""

    env = host_cli_env("codex", auth_home=None)
    try:
        result = subprocess.run(
            [binary, "login", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "", str(exc)
    combined = f"{result.stdout or ''}\n{result.stderr or ''}".strip()
    low = combined.lower()
    if result.returncode == 0 and combined and "not logged in" not in low:
        if "chatgpt" in low:
            return True, "ChatGPT", ""
        if "api key" in low:
            return True, "API Key", ""
        return True, "Signed in", ""
    return False, "", ""


def _probe_agy_account(*, auth_home: Path | None = None) -> tuple[bool, str, str]:
    root_guard = Path(auth_home).resolve() if auth_home is not None else None
    if root_guard is not None:
        token_path = safe_subpath(root_guard, ".gemini", "antigravity-cli", "antigravity-oauth-token", must_exist=True)
    else:
        token_path = agy_token_path(None)
    if token_path is None or not is_safe_regular_file(token_path, root=root_guard):
        return False, "", ""
    data = read_bytes_nofollow(token_path, root=root_guard, max_bytes=32)
    if data is not None and len(data) > 10:
        return True, "Google", ""
    return False, "", ""


def probe_harness(
    harness_id: str,
    *,
    include_version: bool = True,
    auth_home: Path | None = None,
) -> HarnessStatus:
    """Probe installation and account sign-in status for one CLI harness."""
    spec = harness_spec(harness_id)
    if os.environ.get(spec.fake_auth_env) == "1":
        return HarnessStatus(
            id=spec.id,
            name=spec.name,
            installed=True,
            version="test",
            supports_account=spec.supports_account,
            supports_api_key=spec.supports_api_key,
            account_logged_in=spec.supports_account,
            account_label="test" if spec.supports_account else "",
            binary_path=harness_binary(harness_id) or spec.id,
        )

    binary = harness_binary(harness_id)
    if not binary:
        return HarnessStatus(
            id=spec.id,
            name=spec.name,
            installed=False,
            version="",
            supports_account=spec.supports_account,
            supports_api_key=spec.supports_api_key,
            account_logged_in=False,
            account_label="",
            reason=f"{spec.name} CLI is not installed on this server.",
        )

    version = _probe_version(harness_id, binary) if include_version else ""
    logged_in = False
    label = ""
    reason = ""
    if spec.supports_account:
        if harness_id == "claude":
            logged_in, label, reason = _probe_claude_account(binary, auth_home=auth_home)
        elif harness_id == "codex":
            logged_in, label, reason = _probe_codex_account(binary, auth_home=auth_home)
        elif harness_id == "agy":
            logged_in, label, reason = _probe_agy_account(auth_home=auth_home)

    return HarnessStatus(
        id=spec.id,
        name=spec.name,
        installed=True,
        version=version,
        supports_account=spec.supports_account,
        supports_api_key=spec.supports_api_key,
        account_logged_in=logged_in,
        account_label=label,
        reason=reason,
        binary_path=binary,
    )


def probe_all_harnesses(
    *,
    include_version: bool = True,
    auth_home: Path | None = None,
) -> list[HarnessStatus]:
    """Probe all CLI harnesses in fixed display order (`codex`, `agy`, `claude`, `dsh`)."""
    return [
        probe_harness(hid, include_version=include_version, auth_home=auth_home)
        for hid in CLI_HARNESSES
    ]
