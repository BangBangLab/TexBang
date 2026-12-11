import { act, useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EditorState, Text } from "@codemirror/state";
import { StreamLanguage } from "@codemirror/language";
import * as Y from "yjs";
import {
  DEFAULTS,
  applyAppearance,
  storedAppearance,
  syncInterfaceTheme,
} from "./appearance";
import { ProjectCollab } from "./collab";
import { clampTerminalHeight } from "./hooks/useTerminalDock";
import {
  localKeygenAndCopyCommand,
  resolveGitSshHost,
} from "./lab/ssh-guide/commands";
import { settingItems } from "./palette-items";
import { bibtexMode } from "./panes/bibtex-mode";
import { findMatchingEnvironment } from "./panes/env-matching";
import { leadingIndentOffsets } from "./panes/indent-guides";
import { inlineMath } from "./panes/latex-families";
import { displayMathSpansInRange } from "./panes/math-spans";
import { formatPastedImagePath } from "./panes/terminal-clipboard";
import { get, resetProjectState, set, setActivePreview } from "./store";
import { useDismiss } from "./useDismiss";
import { mount } from "./ui/mount";

describe("Batch 3 store lifecycle resets and preview sync", () => {
  it("clears all project-scoped slices on resetProjectState while keeping overrides", () => {
    set({
      projectId: "proj-a",
      projectName: "Alpha",
      activePath: "main.tex",
      tabs: [{ path: "main.tex" }, { path: "ch1.tex" }],
      activePreview: "main.tex",
      previews: ["main.tex", "supp.tex"],
      builds: {
        "main.tex": {
          compiling: false,
          stale: true,
          result: {
            outcome: "ok",
            build: 3,
            scope: "full",
            enginePass: "full",
            durationMs: 120,
            diagnostics: [{ file: "main.tex", line: 4, severity: "error", message: "boom" }],
          },
          pdfStamp: 99,
        },
      },
      diagnostics: [{ file: "main.tex", line: 4, severity: "error", message: "boom" }],
      lint: [{ file: "main.tex", line: 2, severity: "warning", message: "lint" }],
      chat: [{ id: "1", kind: "user", text: "hi" }] as any,
      comments: [{ id: "c1" }] as any,
      openThread: "c1",
      history: [{ sha: "abc" }] as any,
      trash: [{ id: "t1" }] as any,
      script: { running: false, path: "plot.py" } as any,
      pendingOpen: { path: "ch1.tex", nonce: 1 },
      error: "stale error",
    });

    resetProjectState({ projectId: "proj-b", projectName: "Beta" });

    const s = get();
    expect(s.projectId).toBe("proj-b");
    expect(s.projectName).toBe("Beta");
    expect(s.activePath).toBeNull();
    expect(s.tabs).toEqual([]);
    expect(s.builds).toEqual({});
    expect(s.diagnostics).toEqual([]);
    expect(s.lint).toEqual([]);
    expect(s.chat).toEqual([]);
    expect(s.comments).toEqual([]);
    expect(s.openThread).toBeNull();
    expect(s.history).toEqual([]);
    expect(s.trash).toEqual([]);
    expect(s.script).toBeNull();
    expect(s.pendingOpen).toBeNull();
    expect(s.error).toBeNull();
  });

  it("syncs visible build state and diagnostics when setActivePreview switches preview document", () => {
    resetProjectState({
      projectId: "proj-c",
      activePreview: "main.tex",
      previews: ["main.tex", "supp.tex"],
      diagnosticsByDoc: {
        "main.tex": [],
        "supp.tex": [{ file: "supp.tex", line: 7, severity: "error", message: "missing" }],
      },
      builds: {
        "main.tex": {
          compiling: false,
          stale: false,
          result: {
            outcome: "ok",
            build: 1,
            scope: "full",
            enginePass: "full",
            durationMs: 80,
            diagnostics: [],
          },
          pdfStamp: 10,
        },
        "supp.tex": {
          compiling: false,
          stale: true,
          result: {
            outcome: "errors",
            build: 2,
            scope: "full",
            enginePass: "full",
            durationMs: 90,
            diagnostics: [{ file: "supp.tex", line: 7, severity: "error", message: "missing" }],
          },
          pdfStamp: 20,
        },
      },
    });

    setActivePreview("supp.tex");
    expect(get().activePreview).toBe("supp.tex");
    expect(get().compile?.build).toBe(2);
    expect(get().compile?.outcome).toBe("errors");
    expect(get().pdfStamp).toBe(20);
    expect(get().stale).toBe(true);
    expect(get().diagnostics).toHaveLength(1);
    expect(get().diagnostics[0].file).toBe("supp.tex");
    expect(get().diagnostics[0].document).toBe("supp.tex");
  });
});

describe("Batch 3 appearance, command palette syntax, and cross-tab sync", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    document.documentElement.removeAttribute("data-preset");
    document.documentElement.removeAttribute("data-editor-theme");
    document.documentElement.removeAttribute("data-code-style");
    document.documentElement.removeAttribute("data-code-style-choice");
    document.documentElement.removeAttribute("data-code-mode");
    document.documentElement.removeAttribute("data-syntax");
  });

  it("updates codeStyle when switching syntax from the command palette", () => {
    const items = settingItems();
    const subtleItem = items.find((i) => i.id === "syntax:subtle")!;
    const colourItem = items.find((i) => i.id === "syntax:colour")!;

    applyAppearance(DEFAULTS);
    expect(document.documentElement.dataset.syntax).toBe("colour");

    const nextSubtle = subtleItem.apply(storedAppearance());
    expect(nextSubtle.codeStyle).toBe("subtle");
    applyAppearance(nextSubtle);
    expect(document.documentElement.dataset.syntax).toBe("subtle");
    expect(document.documentElement.dataset.codeStyle).toBe("subtle");

    const nextColour = colourItem.apply(storedAppearance());
    expect(nextColour.codeStyle).toBe("auto");
    applyAppearance(nextColour);
    expect(document.documentElement.dataset.syntax).toBe("colour");
  });

  it("migrates legacy nexttex.editor.syntax=subtle when texbang.editor.codeStyle is absent", () => {
    window.localStorage.setItem("nexttex.editor.syntax", "subtle");
    const look = storedAppearance();
    expect(look.codeStyle).toBe("subtle");
    expect(look.syntax).toBe("subtle");
  });

  it("re-stamps code-mode and code-style attributes in syncInterfaceTheme on cross-tab changes", () => {
    applyAppearance({ ...DEFAULTS, theme: "light", preset: "tangerine-cloud", codeStyle: "auto" });
    expect(document.documentElement.dataset.codeMode).toBe("light");

    window.localStorage.setItem("nexttex.theme", "dark");
    window.localStorage.setItem("texbang.preset", "plum-nebula");
    window.localStorage.setItem("texbang.editor.codeStyle", "subtle");
    syncInterfaceTheme(new StorageEvent("storage", { key: "texbang.preset" }));

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.documentElement.dataset.preset).toBe("plum-nebula");
    expect(document.documentElement.dataset.codeMode).toBe("dark");
    expect(document.documentElement.dataset.codeStyle).toBe("subtle");
    expect(document.documentElement.dataset.syntax).toBe("subtle");
  });
});

describe("Batch 3 editor highlighting, BibTeX mode, and indent guides", () => {
  it("tokenizes parentheses, percent signs, and quotes inside BibTeX braced fields without corruption", () => {
    const lang = StreamLanguage.define(bibtexMode);
    const source = [
      "@article{smith2026,",
      '  title = {A 100% Fast (New) "Method" for {LaTeX}},',
      "  author = {Alice Smith},",
      "  year = 2026",
      "}",
      "@book(jones2025,",
      '  title = "Second (Book) 50%",',
      "  year = 2025",
      ")",
    ].join("\n");
    const state = EditorState.create({ doc: source, extensions: [lang] });
    const tree = lang.parser.parse(source);
    expect(tree.length).toBe(source.length);
    // Run the stream tokenizer directly to confirm braceDepth returns to 0 after each entry.
    const tok = bibtexMode.startState!(2);
    for (const line of source.split("\n")) {
      let pos = 0;
      const stream: any = {
        pos: 0,
        start: 0,
        sol: () => pos === 0,
        eol: () => pos >= line.length,
        peek: () => line[pos],
        next: () => line[pos++],
        eatSpace: () => {
          const before = pos;
          while (pos < line.length && /\s/.test(line[pos])) pos += 1;
          return pos > before;
        },
        skipToEnd: () => { pos = line.length; },
        match: (pattern: RegExp | string) => {
          const slice = line.slice(pos);
          if (typeof pattern === "string") {
            if (slice.startsWith(pattern)) {
              pos += pattern.length;
              return true;
            }
            return false;
          }
          const m = pattern.exec(slice);
          if (!m) return null;
          pos += m[0].length;
          return m;
        },
      };
      while (pos < line.length) {
        const before = pos;
        bibtexMode.token(stream, tok);
        if (pos === before) pos += 1;
      }
    }
    expect(tok.braceDepth).toBe(0);
    expect(tok.inQuote).toBe(false);
    expect(tok.entryClose).toBeNull();
    expect(state.doc.lines).toBe(9);
  });

  it("highlights adjacent inline math $a$$b$ as two separate math spans", () => {
    const spans = inlineMath("See $a$$b$ here.");
    expect(spans).toEqual([
      { from: 4, to: 7 },
      { from: 7, to: 10 },
    ]);
  });

  it("ignores escaped \\\\begin and verbatim blocks in findMatchingEnvironment", () => {
    const doc = Text.of([
      "\\begin{document}",
      "Line break \\\\begin{fake}",
      "\\begin{verbatim}",
      "\\begin{equation}",
      "\\end{verbatim}",
      "\\end{document}",
    ]);
    const match = findMatchingEnvironment(doc, 3);
    expect(match).not.toBeNull();
    expect(match!.matched).toBe(true);
    if (match && match.matched) {
      expect(doc.sliceString(match.open.from, match.open.to)).toBe("\\begin{document}");
      expect(doc.sliceString(match.close.from, match.close.to)).toBe("\\end{document}");
    }
  });

  it("advances tabs to real tab stops in leadingIndentOffsets for mixed spaces and tabs", () => {
    // 1 space + 1 tab with step=2 reaches column 2 (1 stop: offset 0), not column 3.
    expect(leadingIndentOffsets(" \t\\item", 2)).toEqual([0]);
    // 2 spaces + 1 tab with step=2 reaches column 4 (stops at offset 0 and offset 2).
    expect(leadingIndentOffsets("  \t\\item", 2)).toEqual([0, 2]);
  });

  it("scans display math only within the requested line range", () => {
    const doc = Text.of([
      "Intro text",
      "$$",
      "x = 1",
      "$$",
      "Middle",
      "\\[",
      "y = 2",
      "\\]",
    ]);
    const spans = displayMathSpansInRange(doc, 5, 8);
    expect(spans.every((s) => s.line >= 6 && s.line <= 8)).toBe(true);
    expect(spans.length).toBeGreaterThanOrEqual(3);
  });
});

describe("Batch 3 nested useDismiss stack", () => {
  let mounted: ReturnType<typeof mount> | null = null;
  afterEach(() => {
    mounted?.unmount();
    mounted = null;
  });

  it("closes only the topmost dialog on Escape and traps Tab inside the topmost modal only", () => {
    const outerClosed = vi.fn();
    const innerClosed = vi.fn();

    function NestedDialogs() {
      const [outerOpen, setOuterOpen] = useState(true);
      const [innerOpen, setInnerOpen] = useState(true);
      const outerRef = useRef<HTMLDivElement | null>(null);
      const innerRef = useRef<HTMLDivElement | null>(null);

      useDismiss(outerRef, outerOpen, () => {
        outerClosed();
        setOuterOpen(false);
      });
      useDismiss(innerRef, innerOpen, () => {
        innerClosed();
        setInnerOpen(false);
      });

      return (
        <div>
          {outerOpen ? (
            <div ref={outerRef} role="dialog" data-testid="outer">
              <button type="button" data-testid="outer-btn">Outer</button>
            </div>
          ) : null}
          {innerOpen ? (
            <div ref={innerRef} role="dialog" data-testid="inner">
              <button type="button" data-testid="inner-first">First</button>
              <button type="button" data-testid="inner-last">Last</button>
            </div>
          ) : null}
        </div>
      );
    }

    mounted = mount(<NestedDialogs />);
    const innerFirst = mounted.container.querySelector<HTMLButtonElement>('[data-testid="inner-first"]')!;
    const innerLast = mounted.container.querySelector<HTMLButtonElement>('[data-testid="inner-last"]')!;
    innerLast.focus();

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(innerFirst);

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    expect(innerClosed).toHaveBeenCalledTimes(1);
    expect(outerClosed).toHaveBeenCalledTimes(0);
    expect(mounted.container.querySelector('[data-testid="outer"]')).not.toBeNull();

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    expect(outerClosed).toHaveBeenCalledTimes(1);
  });
});

describe("Batch 3 ProjectCollab close and concurrent release safety", () => {
  class MockSocket {
    static created: MockSocket[] = [];
    static OPEN = 1;
    readyState = 0;
    binaryType = "";
    closed = false;
    onopen: (() => void) | null = null;
    onmessage: ((ev: unknown) => void) | null = null;
    onclose: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(readonly url: string) {
      MockSocket.created.push(this);
    }
    send() {}
    close() {
      this.closed = true;
    }
  }

  beforeEach(() => {
    MockSocket.created = [];
    vi.stubGlobal("WebSocket", MockSocket);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("aborts pending open() cleanly when close() runs before manifest arrives", async () => {
    const collab = new ProjectCollab("p-close", { name: "User", colour: "#111" });
    const pending = collab.open("late.tex");
    collab.close();
    expect(await pending).toBeNull();
    const fileSockets = MockSocket.created.filter((s) => s.url.includes("/sync/text/"));
    expect(fileSockets).toHaveLength(0);
  });

  it("keeps byPath mapping until the final concurrent reader releases a renamed file", async () => {
    const collab = new ProjectCollab("p-rename", { name: "User", colour: "#111" });
    const record = new Y.Map<unknown>();
    collab.manifest.getMap("files").set("f-rn", record);
    record.set("path", "old.tex");

    await Promise.all([collab.open("old.tex"), collab.open("old.tex")]);
    const sockets = MockSocket.created.filter((s) => s.url.endsWith("/sync/text/f-rn"));
    expect(sockets).toHaveLength(1);

    collab.release("old.tex");
    expect(sockets[0].closed).toBe(false);
    // File gets renamed in manifest before the second reader releases the original path.
    record.set("path", "new.tex");
    collab.release("old.tex");
    expect(sockets[0].closed).toBe(true);
    collab.close();
  });
});

describe("Batch 3 terminal dock clamp, clipboard escaping, and SSH commands", () => {
  it("clamps bottom terminal height so the editor never collapses on small screens", () => {
    expect(clampTerminalHeight(500, 900)).toBe(500);
    expect(clampTerminalHeight(900, 900)).toBe(648);
    expect(clampTerminalHeight(500, 320)).toBe(200);
    expect(clampTerminalHeight(500, 200)).toBe(80);
  });

  it("escapes spaces and parentheses in formatPastedImagePath", () => {
    expect(formatPastedImagePath("/proj/fig (1) copy.png")).toBe("/proj/fig\\ \\(1\\)\\ copy.png");
  });

  it("normalizes protocol, user, path, and port in resolveGitSshHost while preserving IPv6", () => {
    expect(resolveGitSshHost({ publicHost: "https://tex.lab.edu:8443/app" }, "127.0.0.1")).toBe("tex.lab.edu");
    expect(resolveGitSshHost({ publicHost: "ssh://texbang@10.1.2.3:2222/repo.git" }, "127.0.0.1")).toBe("10.1.2.3");
    expect(resolveGitSshHost({ publicHost: "tex.lab.edu:2222" }, "127.0.0.1")).toBe("tex.lab.edu");
    expect(resolveGitSshHost({ publicHost: "[2001:db8::1]:2222" }, "127.0.0.1")).toBe("[2001:db8::1]");
    expect(resolveGitSshHost({ publicHost: "2001:db8::1" }, "127.0.0.1")).toBe("[2001:db8::1]");
  });

  it("creates ~/.ssh directory before ssh-keygen -f on all platforms", () => {
    expect(localKeygenAndCopyCommand("windows")).toContain('New-Item -ItemType Directory -Force "$HOME\\.ssh"');
    expect(localKeygenAndCopyCommand("macos")).toContain("mkdir -p ~/.ssh && chmod 700 ~/.ssh");
    expect(localKeygenAndCopyCommand("linux")).toContain("mkdir -p ~/.ssh && chmod 700 ~/.ssh");
  });
});
