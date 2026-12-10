"""External CLI coding agent harnesses: probe-only registry, hardened sandbox, PTY auth, and adapters.

TexBang does not bundle or auto-install any external CLI harness. This package
probes what the deploying OS account has installed, isolates every invocation
inside a Linux bubblewrap sandbox bound strictly to the active project folder,
and translates each harness's native protocol into TexBang's uniform agent loop.
"""

from __future__ import annotations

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
    "HARNESS_SPECS",
    "HarnessSpec",
    "HarnessStatus",
    "harness_binary",
    "harness_proxy_env",
    "harness_spec",
    "probe_all_harnesses",
    "probe_harness",
    "resolve_real_binary",
    "uses_harness_proxy",
]
