#!/usr/bin/python3
"""Deterministic interactive CLI harness for recording TexBang UI tour demos.

Runs inside TexBang's real bubblewrap sandbox via `NEXTTEX_CODEX_BINARY` (or
`NEXTTEX_CLAUDE_BINARY`) so tour animations showcase the genuine PTY terminal,
sandbox isolation, and live LaTeX file updates without calling paid APIs.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

ORANGE = "\x1b[38;5;166m"
TEAL = "\x1b[38;5;36m"
DIM = "\x1b[2m"
BOLD = "\x1b[1m"
GREEN = "\x1b[38;5;34m"
RESET = "\x1b[0m"


def _emit(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def _banner(name: str) -> None:
    cwd = ("/" + (Path.cwd().name or "workspace"))[:15]
    uid = os.getuid()
    ctx = "AGENTS.md" if Path("AGENTS.md").exists() else "workspace"
    _emit("\x1b[2J\x1b[H")
    _emit(f"{ORANGE}{BOLD}╭────────────────────────────────╮{RESET}\r\n")
    _emit(f"{ORANGE}{BOLD}│{RESET} {BOLD}{name:<11}{RESET} {DIM}v0.118 · YOLO{RESET}      {ORANGE}{BOLD}│{RESET}\r\n")
    _emit(f"{ORANGE}{BOLD}│{RESET} {TEAL}bwrap uid={uid:<4}{RESET} {DIM}{cwd:<15}{RESET} {ORANGE}{BOLD}│{RESET}\r\n")
    _emit(f"{ORANGE}{BOLD}╰────────────────────────────────╯{RESET}\r\n")
    _emit(f"{DIM} Context: {ctx} | Auto mode{RESET}\r\n\r\n")


def _edit_main_tex() -> bool:
    target = Path("main.tex")
    if not target.is_file():
        return False
    text = target.read_text(encoding="utf-8")
    anchor = "conical intersection, a point where two electronic states meet."
    addition = " Ultrafast wavepacket branching is resolved with sub-10 fs precision."
    if anchor in text and addition.strip() not in text:
        target.write_text(text.replace(anchor, anchor + addition, 1), encoding="utf-8")
        return True
    return False


def main() -> int:
    if any(arg in ("--version", "-V", "-v") for arg in sys.argv[1:]):
        print("codex-cli 0.118.0")
        return 0

    is_claude = any("dangerously-skip-permissions" in a for a in sys.argv[1:]) or (
        "claude" in Path(sys.argv[0]).name.lower()
    )
    title = "Claude Code" if is_claude else "CodeX CLI"
    _banner(title)

    while True:
        _emit(f"{ORANGE}{BOLD}› {RESET}")
        try:
            line = sys.stdin.readline()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not line:
            return 0
        prompt = line.strip()
        if not prompt:
            continue
        if prompt.lower() in ("exit", "quit", "/exit"):
            _emit(f"{DIM}Session closed.{RESET}\r\n")
            return 0

        _emit(f"\r\n{TEAL}●{RESET} Reading {BOLD}AGENTS.md{RESET} & {BOLD}main.tex{RESET}...\r\n")
        time.sleep(0.35)
        changed = _edit_main_tex()
        if changed:
            _emit(f"{GREEN}✓{RESET} Edited {BOLD}main.tex{RESET} {DIM}(+1 sentence){RESET}\r\n")
            time.sleep(0.25)
            _emit(f"{GREEN}✓{RESET} Saved in {BOLD}bwrap{RESET}; PDF updating.\r\n\r\n")
        else:
            _emit(f"{GREEN}✓{RESET} Checked manuscript ({len(prompt)} chars).\r\n\r\n")


if __name__ == "__main__":
    raise SystemExit(main())
