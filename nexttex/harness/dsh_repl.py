"""Interactive DSH CLI REPL helpers for sandboxed PTY terminals."""

from __future__ import annotations

import shlex

DSH_REPL_MJS = r"""#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { spawn } from "node:child_process";

const dshBin = process.env.TEXBANG_DSH_BIN || "dsh";
const dshHome = process.env.DSH_HOME || path.join(process.env.HOME || "/tmp", ".dsh");
const patchPath = path.join(dshHome, "cordis.patch.yml");
const historyPath = path.join(dshHome, "repl_history");
const sessionsDir = path.join(dshHome, "sessions");
const defaultModel = process.env.TEXBANG_DSH_DEFAULT_MODEL || "deepseek-flash";

function readConfig() {
  let model = defaultModel;
  let baseURL = (process.env.DEEPSEEK_BASE_URL || "").trim().replace(/\/+$/, "");
  try {
    const raw = fs.readFileSync(patchPath, "utf8");
    let section = "";
    for (const line of raw.split(/\r?\n/)) {
      if (/^-\s+id:/.test(line)) {
        section = line.replace(/^-\s+id:\s*/, "").trim().replace(/^['"]|['"]$/g, "");
        continue;
      }
      if (/^-\s+/.test(line)) {
        section = "";
        continue;
      }
      const s = line.trim();
      if (section === "agent-default-model" && s.startsWith("model:")) {
        const val = s.slice(6).trim();
        try {
          const parsed = JSON.parse(val);
          if (typeof parsed === "string" && parsed.trim()) model = parsed.trim();
        } catch {
          model = val.replace(/^['"]|['"]$/g, "") || model;
        }
      }
      if (section === "llm-deepseek" && s.startsWith("baseURL:")) {
        const val = s.slice(8).trim();
        try {
          const parsed = JSON.parse(val);
          if (typeof parsed === "string" && parsed.trim()) baseURL = parsed.trim().replace(/\/+$/, "");
        } catch {
          baseURL = val.replace(/^['"]|['"]$/g, "").replace(/\/+$/, "") || baseURL;
        }
      }
    }
  } catch {}
  return { model, baseURL };
}

function saveModel(nextModel) {
  const { baseURL } = readConfig();
  const modelEntry = [
    "- id: agent-default-model",
    "  config:",
    '    provider: "deepseek-official"',
    `    model: ${JSON.stringify(nextModel)}`,
  ];
  let existing = "";
  try {
    existing = fs.readFileSync(patchPath, "utf8");
  } catch {}
  let output = "";
  const nonComment = existing
    .split(/\r?\n/)
    .filter((l) => l.trim() && !l.trimStart().startsWith("#"))
    .join("\n")
    .trim();
  if (!nonComment || nonComment === "[]") {
    const lines = [
      "- id: llm-deepseek",
      "  config:",
      '    apiKeyEnv: "DEEPSEEK_API_KEY"',
    ];
    if (baseURL) lines.push(`    baseURL: ${JSON.stringify(baseURL)}`);
    lines.push("", ...modelEntry, "");
    output = lines.join("\n");
  } else {
    const lines = existing.split(/\r?\n/);
    const out = [];
    let replaced = false;
    let i = 0;
    while (i < lines.length) {
      if (/^-\s+id:\s*['"]?agent-default-model['"]?\s*(?:#.*)?$/.test(lines[i])) {
        if (!replaced) {
          out.push(...modelEntry);
          replaced = true;
        }
        i += 1;
        while (i < lines.length && !/^-\s+/.test(lines[i])) {
          i += 1;
        }
        continue;
      }
      out.push(lines[i]);
      i += 1;
    }
    if (!replaced) {
      if (out.length && out[out.length - 1].trim()) out.push("");
      out.push(...modelEntry);
    }
    output = out.join("\n").replace(/\n*$/, "\n");
  }
  fs.mkdirSync(dshHome, { recursive: true, mode: 0o700 });
  const tmp = `${patchPath}.tmp.${process.pid}.${Date.now()}`;
  fs.writeFileSync(tmp, output, { mode: 0o600 });
  fs.renameSync(tmp, patchPath);
}

function snapshotSessions() {
  const map = new Map();
  try {
    for (const name of fs.readdirSync(sessionsDir)) {
      const full = path.join(sessionsDir, name);
      try {
        const st = fs.statSync(full);
        map.set(name, st.mtimeMs);
      } catch {}
    }
  } catch {}
  return map;
}

function detectNewSession(before) {
  let best = "";
  let bestTime = 0;
  try {
    for (const name of fs.readdirSync(sessionsDir)) {
      const full = path.join(sessionsDir, name);
      try {
        const st = fs.statSync(full);
        const prev = before.get(name);
        if ((prev === undefined || st.mtimeMs > prev) && st.mtimeMs >= bestTime) {
          bestTime = st.mtimeMs;
          best = name.replace(/\.jsonl$/i, "");
        }
      } catch {}
    }
  } catch {}
  return best;
}

let savedHistory = [];
try {
  savedHistory = fs
    .readFileSync(historyPath, "utf8")
    .split(/\r?\n/)
    .filter(Boolean)
    .slice(-200)
    .reverse();
} catch {}

let currentSessionId = "";
let activeChild = null;
const initCfg = readConfig();

process.stdout.write(
  `\x1b[1;36mDSH CLI\x1b[0m  model=\x1b[1;32m${initCfg.model}\x1b[0m  mode=\x1b[1;33mdanger-full-access\x1b[0m\r\n` +
    `\x1b[2mCommands: /model <name>, /new, /help, /exit\x1b[0m\r\n`,
);

const rl = readline.createInterface({
  input: process.stdin,
  output: process.stdout,
  history: savedHistory,
  historySize: 200,
  terminal: true,
});

function showPrompt() {
  const { model } = readConfig();
  rl.setPrompt(`\x1b[1;33mdsh\x1b[0m(\x1b[36m${model}\x1b[0m)> `);
  rl.prompt();
}

rl.on("SIGINT", () => {
  if (activeChild && !activeChild.killed) {
    activeChild.kill("SIGINT");
    return;
  }
  process.stdout.write("^C\r\n");
  showPrompt();
});

rl.on("line", (rawLine) => {
  const line = rawLine.trim();
  if (!line) {
    showPrompt();
    return;
  }
  try {
    fs.mkdirSync(dshHome, { recursive: true, mode: 0o700 });
    fs.appendFileSync(historyPath, line + "\n", { mode: 0o600 });
  } catch {}

  if (line === "exit" || line === "quit" || line === "/exit" || line === "/quit") {
    rl.close();
    return;
  }
  if (line === "/help") {
    process.stdout.write(
      "  /model          Show saved model\r\n" +
        "  /model <name>   Switch & persist default model in $DSH_HOME/cordis.patch.yml\r\n" +
        "  /new            Start a fresh conversation session\r\n" +
        "  /exit           Exit DSH CLI\r\n",
    );
    showPrompt();
    return;
  }
  if (line === "/new") {
    currentSessionId = "";
    process.stdout.write("\x1b[2mStarted a new session.\x1b[0m\r\n");
    showPrompt();
    return;
  }
  if (line === "/model" || line.startsWith("/model ")) {
    const arg = line.slice(6).trim();
    if (!arg) {
      process.stdout.write(`Current model: ${readConfig().model}\r\n`);
    } else {
      saveModel(arg);
      process.stdout.write(`\x1b[32mSaved model:\x1b[0m ${arg}\r\n`);
    }
    showPrompt();
    return;
  }

  rl.pause();
  const before = snapshotSessions();
  const args = [
    "--profile",
    "headless",
    ...(process.env.TEXBANG_REVIEW_PATCH ? ["--patch", process.env.TEXBANG_REVIEW_PATCH] : []),
    "--permission-mode",
    "danger-full-access",
    "--approval-policy",
    "never",
  ];
  if (currentSessionId) {
    args.push("--session-id", currentSessionId);
  }
  args.push(line);

  const child = spawn(dshBin, args, {
    stdio: "inherit",
    env: { ...process.env, DSH_PERMISSION_MODE: "danger-full-access" },
  });
  activeChild = child;
  child.on("exit", () => {
    activeChild = null;
    if (!currentSessionId) {
      const found = detectNewSession(before);
      if (found) currentSessionId = found;
    }
    process.stdout.write("\r\n");
    rl.resume();
    showPrompt();
  });
  child.on("error", (err) => {
    activeChild = null;
    process.stderr.write(`DSH error: ${err.message}\r\n`);
    rl.resume();
    showPrompt();
  });
});

rl.on("close", () => {
  process.exit(0);
});

showPrompt();
"""


def build_dsh_shell_fallback(binary: str) -> str:
    """Build a POSIX `/bin/sh` DSH REPL fallback with strict shell quoting."""
    quoted_bin = shlex.quote(binary)
    return (
        "#!/bin/sh\n"
        "printf '\\033[1;36mDSH CLI\\033[0m (danger-full-access, Ctrl+D to exit)\\n'\n"
        "while printf '\\033[1;33mdsh> \\033[0m'; IFS= read -r line; do\n"
        '  [ -z "$line" ] && continue\n'
        '  case "$line" in exit|quit|/exit|/quit) break ;; esac\n'
        f'  {quoted_bin} --profile headless ${{TEXBANG_REVIEW_PATCH:+--patch "$TEXBANG_REVIEW_PATCH"}} --permission-mode danger-full-access '
        '--approval-policy never "$line" || true\n'
        "  printf '\\n'\n"
        "done\n"
    )
