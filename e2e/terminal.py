#!/usr/bin/env python3
"""Offline PTY peer for browser tests. Input is displayed and never executed."""

import json
import os
from pathlib import Path
import signal
import sys


def _winsize() -> str:
    try:
        import fcntl
        import struct
        import termios

        rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\x00" * 8))
        return f"{cols}x{rows}"
    except Exception:
        return "0x0"


def main():
    if "--version" in sys.argv:
        print("Offline terminal 1.0.0")
        return
    if sys.argv[1:3] == ["auth", "login"]:
        home = Path.home().resolve()
        config = Path(os.environ["CLAUDE_CONFIG_DIR"]).resolve()
        if config != home / ".claude" or not (
            home == Path("/opt/texbang-home")
            or any(part.startswith("nexttex-e2e-") for part in home.parts)
        ):
            raise RuntimeError("Test login needs an isolated home")
        # A realistic authorization link wraps across several terminal rows.
        print("https://claude.ai/oauth/authorize?code=offline&state=" + "abc123" * 48)
        if input("Paste the code here: ").strip() != "offline-authorization-code":
            sys.exit(1)
        # The real multi-user status probe reads this file after PTY exit.
        config.mkdir(exist_ok=True)
        with (config / ".credentials.json").open("x", encoding="utf-8") as output:
            json.dump({"claudeAiOauth": {"accessToken": "offline-test"}}, output)
        return
    if sys.argv[1:3] == ["auth", "status"]:
        print(json.dumps({"loggedIn": True, "email": "test@example.invalid"}))
        return
    winches = 0
    if hasattr(signal, "SIGWINCH"):
        def _on_winch(_sig, _frame):
            nonlocal winches
            winches += 1
        signal.signal(signal.SIGWINCH, _on_winch)
    print("Offline terminal ready", flush=True)
    for line in sys.stdin:
        text = line.rstrip()
        if text == "__SIZE__" or text.startswith("__SIZE__:"):
            tag = text.split(":", 1)[1] if ":" in text else ""
            prefix = f"PTY_SIZE:{tag}" if tag else "PTY_SIZE"
            print(f"{prefix} {_winsize()} WINCH={winches}", flush=True)
            continue
        print("Received " + text, flush=True)


if __name__ == "__main__":
    main()
