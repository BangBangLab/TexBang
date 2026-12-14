#!/usr/bin/env python3
"""Offline PTY peer for browser tests. Input is displayed and never executed."""

import json
import os
from pathlib import Path
import sys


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
    print("Offline terminal ready", flush=True)
    for line in sys.stdin:
        print("Received " + line.rstrip(), flush=True)


if __name__ == "__main__":
    main()
