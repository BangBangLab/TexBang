"""External CLI coding agent harnesses: probe-only registry, hardened sandbox, persistent config, and PTY terminal.

TexBang does not bundle or auto-install any external CLI harness. This package
probes what the deploying OS account has installed, isolates every invocation
inside a Linux bubblewrap sandbox bound strictly to the active project folder
and that user's persistent per-harness config directory, and bridges browser
terminals directly to each CLI over WebSocket.
"""

from __future__ import annotations

from .dsh_web import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_PER_USER,
    DshWebError,
    DshWebInstance,
    DshWebManager,
)
from .pty_manager import (
    ManagedPtySession,
    PtySessionError,
    PtySessionManager,
    validate_window_id,
)
from .registry import (
    ALL_PROVIDERS,
    CLI_HARNESSES,
    HARNESS_SPECS,
    HarnessSpec,
    HarnessStatus,
    harness_binary,
    harness_proxy_env,
    harness_spec,
    probe_all_harnesses,
    probe_harness,
    resolve_real_binary,
    uses_harness_proxy,
)

__all__ = [
    "ALL_PROVIDERS",
    "CLI_HARNESSES",
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_PER_USER",
    "DshWebError",
    "DshWebInstance",
    "DshWebManager",
    "HARNESS_SPECS",
    "HarnessSpec",
    "HarnessStatus",
    "ManagedPtySession",
    "PtySessionError",
    "PtySessionManager",
    "harness_binary",
    "harness_proxy_env",
    "harness_spec",
    "probe_all_harnesses",
    "probe_harness",
    "resolve_real_binary",
    "uses_harness_proxy",
    "validate_window_id",
]
