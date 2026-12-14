import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { DARK_PRESETS } from "./themes";
import { copyText } from "./copy-path";
import { parseProjectSettings } from "./store-project-reset";
import { splitName } from "./tree";
import { isProvider, displayAgentName } from "./agent-name";
import { webBuildIdFromPath } from "./panes/html-frame";
import { clockTime, dayHeading, relativeWhen, shortDay } from "./when";
import { readSession, writeSession, forgetSession } from "./remember";

describe("dark theme preset parity across frontend and auth pages", () => {
  it("matches between themes.ts, frontend/index.html, and server/auth_pages.py", () => {
    const repoRoot = join(__dirname, "..", "..");
    const canonical = DARK_PRESETS.map((p) => p.id).sort();

    const indexHtml = readFileSync(join(repoRoot, "frontend", "index.html"), "utf8");
    const indexBlock = /var DARK_PRESETS = \{([\s\S]*?)\};/.exec(indexHtml)?.[1] ?? "";
    const indexPresets = [...indexBlock.matchAll(/"([a-z0-9-]+)"\s*:/g)]
      .map((m) => m[1])
      .sort();

    const authPages = readFileSync(join(repoRoot, "server", "auth_pages.py"), "utf8");
    const authBlock = /var darks = \{\{([^}]*)\}\}/.exec(authPages)?.[1] ?? "";
    const authPresets = [...authBlock.matchAll(/'([a-z0-9-]+)'\s*:\s*1/g)]
      .map((m) => m[1])
      .sort();

    expect(indexPresets).toEqual(canonical);
    expect(authPresets).toEqual(canonical);
  });
});

describe("P2 shared frontend helpers", () => {
  it("copyText falls back to execCommand and restores focus", async () => {
    const restoreFocus = vi.fn();
    const origClipboard = navigator.clipboard;
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("insecure")) },
      configurable: true,
    });
    const origExec = document.execCommand;
    document.execCommand = vi.fn().mockReturnValue(true);
    try {
      const ok = await copyText("hello", { restoreFocus });
      expect(ok).toBe(true);
      expect(restoreFocus).toHaveBeenCalledTimes(1);
    } finally {
      Object.defineProperty(navigator, "clipboard", { value: origClipboard, configurable: true });
      document.execCommand = origExec;
    }
  });

  it("parseProjectSettings normalizes missing and invalid fields", () => {
    const parsed = parseProjectSettings({
      autocompile: false,
      engine: "xelatex",
      shellEscape: "on",
      pageLimit: 8,
      notShared: ["secret.bib", 42],
      notSharedDefaults: false,
    });
    expect(parsed.autocompile).toBe(false);
    expect(parsed.markErrors).toBe(true);
    expect(parsed.engine).toBe("xelatex");
    expect(parsed.shellEscape).toBe("on");
    expect(parsed.pageLimit).toBe(8);
    expect(parsed.notShared).toEqual(["secret.bib"]);
    expect(parsed.notSharedDefaults).toBe(false);
  });

  it("splitName keeps dotfiles intact and splits ordinary extensions", () => {
    expect(splitName("main.tex")).toEqual(["main", ".tex"]);
    expect(splitName("archive.tar.gz")).toEqual(["archive.tar", ".gz"]);
    expect(splitName(".gitignore")).toEqual([".gitignore", ""]);
    expect(splitName("README")).toEqual(["README", ""]);
  });

  it("validates providers and extracts HTML web build ids", () => {
    expect(isProvider("codex")).toBe(true);
    expect(isProvider("dsh")).toBe(true);
    expect(isProvider("unknown")).toBe(false);
    expect(displayAgentName("codex")).toBe("CodeX");
    expect(
      webBuildIdFromPath(
        `/api/projects/p1/web-builds/${"a".repeat(64)}/index.html`,
      ),
    ).toBe("a".repeat(64));
    expect(webBuildIdFromPath("/api/projects/p1/web-builds/short/index.html")).toBe("");
  });

  it("sessionStorage wrappers survive and round-trip", () => {
    expect(writeSession("p2.test.key", "val")).toBe(true);
    expect(readSession("p2.test.key")).toBe("val");
    forgetSession("p2.test.key");
    expect(readSession("p2.test.key")).toBeNull();
  });

  it("when formatters format clock, day, and relative timestamps", () => {
    const now = new Date(2026, 6, 10, 14, 30, 0).getTime();
    expect(clockTime(now, "en")).toMatch(/\d{2}:\d{2}/);
    expect(dayHeading(now, now, "en")).toBe("Today");
    expect(dayHeading(now - 86_400_000, now, "en")).toBe("Yesterday");
    expect(shortDay(now, now, "en")).toBeTruthy();
    expect(relativeWhen(now, { now, weekday: true, locale: "en" })).toMatch(/\d{2}:\d{2}/);
  });
});
