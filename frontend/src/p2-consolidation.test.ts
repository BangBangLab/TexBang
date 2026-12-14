// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, createElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { DARK_PRESETS } from "./themes";
import { copyText } from "./copy-path";
import { parseProjectSettings } from "./store-project-reset";
import { splitName } from "./tree";
import { isProvider, displayAgentName } from "./agent-name";
import { webBuildIdFromPath } from "./panes/html-frame";
import { clockTime, dayHeading, relativeWhen, shortDay } from "./when";
import { readSession, writeSession, forgetSession } from "./remember";
import { applyAppearance, currentAppearance, DEFAULTS } from "./appearance";
import { useEditorCodeStyle } from "./use-editor-theme";
import api from "./api";
import { get as getStore, patchProjectSettings, set as setStore } from "./store";
import { mount } from "./ui/mount";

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

  it("currentAppearance keeps in-session edits when localStorage.setItem throws", () => {
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem").mockReturnValue(null);
    try {
      applyAppearance({ ...DEFAULTS, scale: 125, terminalPosition: "bottom", wordWrap: false });
      const live = currentAppearance();
      expect(live.scale).toBe(125);
      expect(live.terminalPosition).toBe("bottom");
      expect(live.wordWrap).toBe(false);
    } finally {
      setItemSpy.mockRestore();
      getItemSpy.mockRestore();
      applyAppearance({ ...DEFAULTS });
    }
  });

  it("copyText fallback restores previous activeElement when restoreFocus is omitted", async () => {
    const btn = document.createElement("button");
    document.body.append(btn);
    btn.focus();
    const origClipboard = navigator.clipboard;
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    const origExec = document.execCommand;
    document.execCommand = vi.fn().mockReturnValue(true);
    try {
      expect(await copyText("auto-focus")).toBe(true);
      expect(document.activeElement).toBe(btn);
    } finally {
      btn.remove();
      Object.defineProperty(navigator, "clipboard", { value: origClipboard, configurable: true });
      document.execCommand = origExec;
    }
  });

  it("patchProjectSettings rolls back only patched keys and respects project switches", async () => {
    const orig = api.setProjectSettings;
    let rejectFirst!: (err: Error) => void;
    api.setProjectSettings = vi.fn().mockImplementation(
      () => new Promise((_res, rej) => { rejectFirst = rej; }),
    ) as typeof api.setProjectSettings;
    try {
      setStore({
        projectId: "pA",
        error: null,
        settings: { ...getStore().settings, autocompile: true, markWarnings: true },
      });
      const pending = patchProjectSettings("pA", { autocompile: false }, "save failed");
      expect(getStore().settings.autocompile).toBe(false);
      // Unrelated edit while request is in flight stays intact on rollback.
      setStore({ settings: { ...getStore().settings, markWarnings: false } });
      rejectFirst(new Error("boom"));
      expect(await pending).toBe(false);
      expect(getStore().settings.autocompile).toBe(true);
      expect(getStore().settings.markWarnings).toBe(false);

      // Switching projects before rejection must not roll back Project B.
      const pendingB = patchProjectSettings("pA", { autocompile: false }, "save failed");
      setStore({
        projectId: "pB",
        error: null,
        settings: { ...getStore().settings, autocompile: false },
      });
      rejectFirst(new Error("late"));
      await pendingB;
      expect(getStore().projectId).toBe("pB");
      expect(getStore().settings.autocompile).toBe(false);
      expect(getStore().error).toBeNull();
    } finally {
      api.setProjectSettings = orig;
    }
  });

  it("useEditorCodeStyle avoids re-renders when unrelated appearance fields change", () => {
    (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    applyAppearance({ ...DEFAULTS });
    let renders = 0;
    function Probe() {
      renders += 1;
      const style = useEditorCodeStyle();
      return createElement("span", { "data-testid": "cs" }, style.active);
    }
    const mounted = mount(createElement(Probe));
    try {
      expect(renders).toBe(1);
      act(() => {
        applyAppearance({ ...DEFAULTS, scale: 125, wordWrap: false });
      });
      expect(renders).toBe(1);
    } finally {
      mounted.unmount();
      applyAppearance({ ...DEFAULTS });
    }
  });
});
