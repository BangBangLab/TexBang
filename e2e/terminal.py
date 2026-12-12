#!/usr/bin/env python3
"""Offline PTY peer for browser tests. Input is displayed and never executed."""

import json
import sys


def main():
    if "--version" in sys.argv:
        print("Offline terminal 1.0.0")
        return
    if sys.argv[1:3] == ["auth", "status"]:
        print(json.dumps({"loggedIn": True, "email": "test@example.invalid"}))
        return
    print("Offline terminal ready", flush=True)
    for line in sys.stdin:
        print("Received " + line.rstrip(), flush=True)


if __name__ == "__main__":
    main()
