// @vitest-environment jsdom
import { act, useState } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const openCount = vi.fn();
const closeCount = vi.fn();
const attachMock = vi.fn();
const fitCount = vi.fn();
let nextFitDims: { cols: number; rows: number } | null = null;

type FakeTerminalInstance = {
  cols: number;
  rows: number;
  options: Record<string, unknown>;
  pasted: string[];
  selectionText: string;
  oscHandlers: Map<number, (data: string) => boolean | Promise<boolean>>;
  keyHandler: ((ev: KeyboardEvent) => boolean) | null;
  focusCount: number;
  clearAtlasCount: number;
  measureCount: number;
  loadAddon(): void;
  open(): void;
  focus(): void;
  write(): void;
  paste(text: string): void;
  hasSelection(): boolean;
  getSelection(): string;
  clearTextureAtlas(): void;
  attachCustomKeyEventHandler(fn: (ev: KeyboardEvent) => boolean): void;
  parser: {
    registerOscHandler(ident: number, cb: (data: string) => boolean | Promise<boolean>): { dispose(): void };
  };
  dispose(): void;
  onData(): { dispose(): void };
};

let lastTerminal: FakeTerminalInstance | null = null;

vi.mock("@xterm/xterm", () => {
  class FakeTerminal {
    cols = 80;
    rows = 24;
    options: Record<string, unknown> = {};
    pasted: string[] = [];
    selectionText = "";
    oscHandlers = new Map<number, (data: string) => boolean | Promise<boolean>>();
    keyHandler: ((ev: KeyboardEvent) => boolean) | null = null;
    focusCount = 0;
    clearAtlasCount = 0;
    measureCount = 0;
    _core = {
      _charSizeService: {
        measure: () => {
          this.measureCount += 1;
        },
      },
    };
    parser = {
      registerOscHandler: (ident: number, cb: (data: string) => boolean | Promise<boolean>) => {
        this.oscHandlers.set(ident, cb);
        return {
          dispose: () => {
            this.oscHandlers.delete(ident);
          },
        };
      },
    };
    constructor() {
      lastTerminal = this as unknown as FakeTerminalInstance;
    }
    loadAddon() {}
    open() {}
    focus() {
      this.focusCount += 1;
    }
    write() {}
    paste(text: string) {
      this.pasted.push(text);
    }
    hasSelection() {
      return this.selectionText.length > 0;
    }
    getSelection() {
      return this.selectionText;
    }
    clearTextureAtlas() {
      this.clearAtlasCount += 1;
    }
    attachCustomKeyEventHandler(fn: (ev: KeyboardEvent) => boolean) {
      this.keyHandler = fn;
    }
    dispose() {}
    onData() {
      return { dispose() {} };
    }
  }
  return { Terminal: FakeTerminal };
});

vi.mock("@xterm/addon-fit", () => ({
  FitAddon: class {
    fit() {
      fitCount();
      if (nextFitDims && lastTerminal) {
        lastTerminal.cols = nextFitDims.cols;
        lastTerminal.rows = nextFitDims.rows;
      }
    }
  },
}));

vi.mock("@xterm/addon-web-links", () => ({
  WebLinksAddon: class {},
}));

vi.mock("../api", () => ({
  default: {
    attach: (...args: unknown[]) => attachMock(...args),
  },
}));

import HarnessTerminal, { type HarnessTerminalHandle } from "./HarnessTerminal";

let lastWs: FakeWebSocket | null = null;

class FakeWebSocket {
  static OPEN = 1;
  static CONNECTING = 0;
  static CLOSED = 3;
  static initialState = FakeWebSocket.OPEN;
  readyState = FakeWebSocket.initialState;
  binaryType = "arraybuffer";
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  url: string;
  sent: unknown[] = [];
  constructor(url: string) {
    this.url = url;
    lastWs = this;
    openCount(url);
  }
  send(data: unknown) {
    this.sent.push(data);
  }
  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }
  close() {
    this.readyState = FakeWebSocket.CLOSED;
    closeCount(this.url);
  }
}

let mounted: ReturnType<typeof mount> | undefined;
const origWs = globalThis.WebSocket;
const origClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value });
}

beforeEach(() => {
  openCount.mockReset();
  closeCount.mockReset();
  attachMock.mockReset();
  fitCount.mockReset();
  nextFitDims = null;
  lastTerminal = null;
  lastWs = null;
  FakeWebSocket.initialState = FakeWebSocket.OPEN;
  (globalThis as unknown as { WebSocket: typeof FakeWebSocket }).WebSocket = FakeWebSocket;
  applyLocale(DEFAULT_LOCALE);
});

afterEach(() => {
  mounted?.unmount();
  mounted = undefined;
  (globalThis as unknown as { WebSocket: typeof WebSocket }).WebSocket = origWs;
  if (origClipboard) Object.defineProperty(navigator, "clipboard", origClipboard);
  else Reflect.deleteProperty(navigator, "clipboard");
  applyLocale(DEFAULT_LOCALE);
});

describe("HarnessTerminal session stability and clipboard", () => {
  test("an immediate editor hand-off waits for its socket and never adds Enter", () => {
    FakeWebSocket.initialState = FakeWebSocket.CONNECTING;
    let handle!: HarnessTerminalHandle;
    mounted = mount(
      <HarnessTerminal wsPath="/terminal" title="CLI" handleRef={(input) => {
        if (!input) return;
        handle = input;
        input.write("Fix: 公式");
        input.focus();
      }} />,
    );
    handle.write(" (main.tex:2)");
    expect(lastWs!.sent).toEqual([]);
    expect(lastTerminal!.focusCount).toBe(1);
    act(() => lastWs!.open());
    handle.write(" now");
    expect(lastWs!.sent).toEqual(["Fix: 公式", " (main.tex:2)", " now"].map((text) => new TextEncoder().encode(text)));
    expect(lastTerminal!.focusCount).toBe(1);
  });

  test.each(["restart", "project"])("pending prompts cannot cross a %s change", (change) => {
    FakeWebSocket.initialState = FakeWebSocket.CONNECTING;
    let handle!: HarnessTerminalHandle;
    const terminal = (path: string) => (
      <HarnessTerminal wsPath={path} title="CLI" handleRef={(input) => { if (input) handle = input; }} />
    );
    mounted = mount(terminal("/p1"));
    const stale = handle;
    const previous = lastWs!;
    stale.write("private draft");
    if (change === "restart") act(() => stale.restart());
    else mounted.rerender(terminal("/p2"));
    const current = lastWs!;
    expect(current).not.toBe(previous);
    handle.write("new draft");
    act(() => { previous.open(); current.open(); });
    stale.write("late write");
    expect(previous.sent).toEqual([]);
    expect(current.sent).toEqual([new TextEncoder().encode("new draft")]);
  });

  test("opening or reconnecting the socket never takes focus from the editor", () => {
    mounted = mount(<HarnessTerminal fill wsPath="/terminal" title="CLI" testid="cli" />);
    act(() => lastWs!.onopen?.());
    expect(lastTerminal!.focusCount).toBe(0);
    act(() => document.querySelector<HTMLButtonElement>('[data-testid="cli-restart"]')!.click());
    act(() => lastWs!.onopen?.());
    expect(lastTerminal!.focusCount).toBe(0);
  });

  test("never restarts the WebSocket on parent re-renders (resizes) or locale switches", async () => {
    function Parent() {
      const [width, setWidth] = useState(380);
      return (
        <div style={{ width }}>
          <button
            type="button"
            data-testid="simulate-resize"
            onClick={() => setWidth((w) => w + 40)}
          >
            resize
          </button>
          <HarnessTerminal
            fill
            wsPath="/api/projects/p1/agent/cli?provider=codex"
            title="CodeX CLI"
            testid="cli"
            projectId="p1"
            onExit={() => undefined}
          />
        </div>
      );
    }

    mounted = mount(<Parent />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(openCount).toHaveBeenCalledTimes(1);
    expect(closeCount).toHaveBeenCalledTimes(0);

    const resizeBtn = document.querySelector<HTMLButtonElement>('[data-testid="simulate-resize"]')!;
    for (let i = 0; i < 5; i += 1) {
      await act(async () => {
        resizeBtn.click();
        await Promise.resolve();
      });
    }
    expect(openCount).toHaveBeenCalledTimes(1);
    expect(closeCount).toHaveBeenCalledTimes(0);

    await act(async () => {
      applyLocale("en");
      await Promise.resolve();
      applyLocale("zh-CN");
      await Promise.resolve();
    });
    expect(openCount).toHaveBeenCalledTimes(1);
    expect(closeCount).toHaveBeenCalledTimes(0);

    const restartBtn = document.querySelector<HTMLButtonElement>('[data-testid="cli-restart"]')!;
    await act(async () => {
      restartBtn.click();
      await Promise.resolve();
    });
    expect(openCount).toHaveBeenCalledTimes(2);
    expect(closeCount).toHaveBeenCalledTimes(1);
  });

  test("handles OSC 52 UTF-8 copy and offers one-click fallback button when async copy is blocked", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });

    mounted = mount(
      <HarnessTerminal
        fill
        wsPath="/api/projects/p1/agent/cli?provider=codex"
        title="CodeX CLI"
        testid="cli"
        projectId="p1"
      />,
    );
    await act(async () => {
      await Promise.resolve();
    });

    const osc52 = lastTerminal!.oscHandlers.get(52);
    expect(osc52).toBeTypeOf("function");

    // UTF-8 Chinese text base64 encoded.
    const bytes = new TextEncoder().encode("复制成功：TexBang");
    const b64 = btoa(String.fromCharCode(...bytes));

    await act(async () => {
      osc52!(`c;${b64}`);
      await Promise.resolve();
    });

    expect(writeText).toHaveBeenCalledWith("复制成功：TexBang");
    expect(document.querySelector('[data-testid="cli-clip-status"]')?.textContent).toBe("已复制");
    expect(document.querySelector('[data-testid="cli-copy-pending"]')).toBeNull();

    // When browser blocks async clipboard write, surface a clickable fallback button.
    writeText.mockRejectedValueOnce(new Error("NotAllowedError"));
    await act(async () => {
      osc52!(`c;${b64}`);
      await Promise.resolve();
      await Promise.resolve();
    });

    const fallbackBtn = document.querySelector<HTMLButtonElement>('[data-testid="cli-copy-pending"]');
    expect(fallbackBtn).not.toBeNull();
    writeText.mockResolvedValueOnce(undefined);
    await act(async () => {
      fallbackBtn!.click();
      await Promise.resolve();
    });
    expect(writeText).toHaveBeenLastCalledWith("复制成功：TexBang");
    expect(document.querySelector('[data-testid="cli-copy-pending"]')).toBeNull();
  });

  test("blocks raw Ctrl+V, pastes text via bracketed paste, and uploads pasted images to sandbox path", async () => {
    attachMock.mockResolvedValue({
      path: ".nexttex/attachments/2026-12-11-abc-clipboard-image.png",
      absPath: "/srv/My Project/.nexttex/attachments/2026-12-11-abc-clipboard-image.png",
      name: "2026-12-11-abc-clipboard-image.png",
      bytes: 68,
    });

    mounted = mount(
      <HarnessTerminal
        fill
        wsPath="/api/projects/p1/agent/cli?provider=codex"
        title="CodeX CLI"
        testid="cli"
        projectId="p1"
      />,
    );
    await act(async () => {
      await Promise.resolve();
    });

    // Ctrl+V must return false so xterm never forwards raw 0x16 into the PTY.
    const ctrlV = new KeyboardEvent("keydown", { key: "v", ctrlKey: true });
    expect(lastTerminal!.keyHandler!(ctrlV)).toBe(false);

    // Plain Ctrl+C without selection passes through (SIGINT); with selection copies instead.
    const ctrlC = new KeyboardEvent("keydown", { key: "c", ctrlKey: true });
    expect(lastTerminal!.keyHandler!(ctrlC)).toBe(true);
    lastTerminal!.selectionText = "selected text";
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    await act(async () => {
      expect(lastTerminal!.keyHandler!(ctrlC)).toBe(false);
      await Promise.resolve();
    });
    expect(writeText).toHaveBeenCalledWith("selected text");

    // Capture-phase text paste goes through `term.paste`.
    const viewport = document.querySelector<HTMLDivElement>(".nx-cli-viewport")!;
    const textPaste = new Event("paste", { bubbles: true, cancelable: true }) as ClipboardEvent;
    Object.defineProperty(textPaste, "clipboardData", {
      value: {
        items: [],
        files: [],
        getData: (type: string) => (type === "text/plain" ? "第一行\n第二行" : ""),
      },
    });
    await act(async () => {
      viewport.dispatchEvent(textPaste);
      await Promise.resolve();
    });
    expect(textPaste.defaultPrevented).toBe(true);
    expect(lastTerminal!.pasted).toContain("第一行\n第二行");

    // Capture-phase image paste uploads via api.attach and pastes escaped absolute sandbox path.
    const png = new File([new Uint8Array([137, 80, 78, 71])], "shot.png", { type: "image/png" });
    const imgPaste = new Event("paste", { bubbles: true, cancelable: true }) as ClipboardEvent;
    Object.defineProperty(imgPaste, "clipboardData", {
      value: {
        items: [{ kind: "file", type: "image/png", getAsFile: () => png }],
        files: [png],
        getData: () => "",
      },
    });
    await act(async () => {
      viewport.dispatchEvent(imgPaste);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(imgPaste.defaultPrevented).toBe(true);
    expect(attachMock).toHaveBeenCalledWith("p1", png);
    expect(lastTerminal!.pasted).toContain(
      "/srv/My\\ Project/.nexttex/attachments/2026-12-11-abc-clipboard-image.png",
    );
    expect(document.querySelector('[data-testid="cli-clip-status"]')?.textContent).toBe("已粘贴图片");
  });

  test("lets the user dismiss individual detected terminal links and keeps them ignored until restart", async () => {
    mounted = mount(
      <HarnessTerminal
        fill
        wsPath="/api/projects/p1/agent/cli?provider=codex"
        title="CodeX CLI"
        testid="cli"
        projectId="p1"
      />,
    );
    await act(async () => {
      await Promise.resolve();
    });

    const emitUrl = async (url: string) => {
      await act(async () => {
        lastWs!.onmessage?.({ data: JSON.stringify({ type: "url", url }) } as MessageEvent);
        await Promise.resolve();
      });
    };

    await emitUrl("https://auth.example.com/device");
    await emitUrl("https://docs.example.com/guide");

    let rows = Array.from(document.querySelectorAll('[data-testid="cli-link-row"]'));
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("https://auth.example.com/device");
    expect(rows[1].textContent).toContain("https://docs.example.com/guide");

    const focusBefore = lastTerminal!.focusCount;
    const dismissButtons = Array.from(
      document.querySelectorAll<HTMLButtonElement>('[data-testid="cli-dismiss-link"]'),
    );
    expect(dismissButtons).toHaveLength(2);

    // Dismiss the first link; the second remains and focus returns to the terminal.
    await act(async () => {
      dismissButtons[0].click();
      await Promise.resolve();
    });
    rows = Array.from(document.querySelectorAll('[data-testid="cli-link-row"]'));
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain("https://docs.example.com/guide");
    expect(lastTerminal!.focusCount).toBeGreaterThan(focusBefore);

    // Re-emitting the dismissed link in the same session keeps it hidden.
    await emitUrl("https://auth.example.com/device");
    expect(document.querySelectorAll('[data-testid="cli-link-row"]')).toHaveLength(1);

    // Dismissing the last link collapses the entire links strip.
    const lastDismiss = document.querySelector<HTMLButtonElement>('[data-testid="cli-dismiss-link"]')!;
    await act(async () => {
      lastDismiss.click();
      await Promise.resolve();
    });
    expect(document.querySelector('[data-testid="cli-links"]')).toBeNull();

    // Restarting the session clears dismissed history so links in the new session show again.
    const restartBtn = document.querySelector<HTMLButtonElement>('[data-testid="cli-restart"]')!;
    await act(async () => {
      restartBtn.click();
      await Promise.resolve();
    });
    await emitUrl("https://auth.example.com/device");
    expect(document.querySelectorAll('[data-testid="cli-link-row"]')).toHaveLength(1);
  });

  test("coalesces ResizeObserver frames, skips hidden 0x0 fits, and toggles fill without restarting the socket", async () => {
    const origResizeObserver = globalThis.ResizeObserver;
    const origRaf = window.requestAnimationFrame;
    const origCancelRaf = window.cancelAnimationFrame;
    const observers: ResizeObserverCallback[] = [];
    const rafQueue = new Map<number, FrameRequestCallback>();
    let rafSeq = 0;

    class FakeResizeObserver {
      constructor(cb: ResizeObserverCallback) {
        observers.push(cb);
      }
      observe() {}
      disconnect() {}
      unobserve() {}
    }
    (globalThis as unknown as { ResizeObserver: typeof FakeResizeObserver }).ResizeObserver = FakeResizeObserver;
    window.requestAnimationFrame = ((cb: FrameRequestCallback) => {
      rafSeq += 1;
      rafQueue.set(rafSeq, cb);
      return rafSeq;
    }) as typeof window.requestAnimationFrame;
    window.cancelAnimationFrame = ((id: number) => {
      rafQueue.delete(id);
    }) as typeof window.cancelAnimationFrame;

    const flushRaf = async () => {
      const batch = Array.from(rafQueue.values());
      rafQueue.clear();
      await act(async () => {
        for (const fn of batch) fn(16);
        await Promise.resolve();
      });
    };

    try {
      function HarnessHost() {
        const [fill, setFill] = useState(true);
        return (
          <div>
            <button type="button" data-testid="toggle-fill" onClick={() => setFill((f) => !f)}>
              toggle
            </button>
            <HarnessTerminal
              fill={fill}
              wsPath="/api/projects/p1/agent/cli?provider=codex"
              title="CodeX CLI"
              testid="cli"
              projectId="p1"
            />
          </div>
        );
      }

      mounted = mount(<HarnessHost />);
      await act(async () => {
        await Promise.resolve();
      });
      expect(openCount).toHaveBeenCalledTimes(1);
      expect(closeCount).toHaveBeenCalledTimes(0);

      const host = document.querySelector<HTMLElement>(".nx-cli-viewport")!;
      let width = 0;
      let height = 0;
      Object.defineProperty(host, "clientWidth", { configurable: true, get: () => width });
      Object.defineProperty(host, "clientHeight", { configurable: true, get: () => height });

      // While folded/hidden (0x0), ResizeObserver callbacks must skip fit and send no resize frames.
      nextFitDims = { cols: 2, rows: 1 };
      observers.forEach((cb) => cb([], {} as ResizeObserver));
      await flushRaf();
      expect(fitCount).toHaveBeenCalledTimes(0);
      expect(lastWs!.sent).toHaveLength(0);

      // Once visible, burst ResizeObserver callbacks coalesce into one frame and one resize payload.
      width = 640;
      height = 360;
      nextFitDims = { cols: 112, rows: 34 };
      observers.forEach((cb) => cb([], {} as ResizeObserver));
      observers.forEach((cb) => cb([], {} as ResizeObserver));
      observers.forEach((cb) => cb([], {} as ResizeObserver));
      await flushRaf();
      expect(fitCount).toHaveBeenCalledTimes(1);
      expect(lastWs!.sent).toEqual([JSON.stringify({ type: "resize", cols: 112, rows: 34 })]);

      // Toggling fill updates fontSize and schedules a fit without restarting the WebSocket.
      nextFitDims = { cols: 120, rows: 38 };
      await act(async () => {
        document.querySelector<HTMLButtonElement>('[data-testid="toggle-fill"]')!.click();
        await Promise.resolve();
      });
      await flushRaf();
      expect(lastTerminal!.options.fontSize).toBe(12);
      expect(lastWs!.sent).toEqual([
        JSON.stringify({ type: "resize", cols: 112, rows: 34 }),
        JSON.stringify({ type: "resize", cols: 120, rows: 38 }),
      ]);

      // UI zoom / appearance changes re-measure character cells and send updated grid size without restart.
      nextFitDims = { cols: 96, rows: 30 };
      window.dispatchEvent(new Event("nexttex:appearance"));
      await flushRaf();
      expect(lastTerminal!.clearAtlasCount).toBeGreaterThanOrEqual(1);
      expect(lastTerminal!.measureCount).toBeGreaterThanOrEqual(1);
      expect(lastWs!.sent.at(-1)).toBe(JSON.stringify({ type: "resize", cols: 96, rows: 30 }));

      // Window resize also triggers a fit without restarting the socket.
      nextFitDims = { cols: 84, rows: 28 };
      window.dispatchEvent(new Event("resize"));
      await flushRaf();
      expect(lastWs!.sent.at(-1)).toBe(JSON.stringify({ type: "resize", cols: 84, rows: 28 }));

      expect(openCount).toHaveBeenCalledTimes(1);
      expect(closeCount).toHaveBeenCalledTimes(0);
    } finally {
      (globalThis as unknown as { ResizeObserver: typeof ResizeObserver }).ResizeObserver = origResizeObserver;
      window.requestAnimationFrame = origRaf;
      window.cancelAnimationFrame = origCancelRaf;
    }
  });
});
