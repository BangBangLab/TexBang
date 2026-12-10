// @vitest-environment jsdom
import { act, useState } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";

const openCount = vi.fn();
const closeCount = vi.fn();

vi.mock("@xterm/xterm", () => {
  class FakeTerminal {
    cols = 80;
    rows = 24;
    options: Record<string, unknown> = {};
    loadAddon() {}
    open() {}
    focus() {}
    write() {}
    dispose() {}
    onData() {
      return { dispose() {} };
    }
  }
  return { Terminal: FakeTerminal };
});

vi.mock("@xterm/addon-fit", () => ({
  FitAddon: class {
    fit() {}
  },
}));

vi.mock("@xterm/addon-web-links", () => ({
  WebLinksAddon: class {},
}));

import HarnessTerminal from "./HarnessTerminal";

class FakeWebSocket {
  static OPEN = 1;
  static CONNECTING = 0;
  static CLOSED = 3;
  readyState = FakeWebSocket.OPEN;
  binaryType = "arraybuffer";
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  url: string;
  constructor(url: string) {
    this.url = url;
    openCount(url);
  }
  send() {}
  close() {
    this.readyState = FakeWebSocket.CLOSED;
    closeCount(this.url);
  }
}

let mounted: ReturnType<typeof mount> | undefined;
const origWs = globalThis.WebSocket;

beforeEach(() => {
  openCount.mockReset();
  closeCount.mockReset();
  (globalThis as unknown as { WebSocket: typeof FakeWebSocket }).WebSocket = FakeWebSocket;
  applyLocale(DEFAULT_LOCALE);
});

afterEach(() => {
  mounted?.unmount();
  mounted = undefined;
  (globalThis as unknown as { WebSocket: typeof WebSocket }).WebSocket = origWs;
  applyLocale(DEFAULT_LOCALE);
});

describe("HarnessTerminal session stability", () => {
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

    // Simulate multiple drag-resize re-renders of the parent shell.
    const resizeBtn = document.querySelector<HTMLButtonElement>('[data-testid="simulate-resize"]')!;
    for (let i = 0; i < 5; i += 1) {
      await act(async () => {
        resizeBtn.click();
        await Promise.resolve();
      });
    }
    expect(openCount).toHaveBeenCalledTimes(1);
    expect(closeCount).toHaveBeenCalledTimes(0);

    // Switching interface language also keeps the live PTY session intact.
    await act(async () => {
      applyLocale("en");
      await Promise.resolve();
      applyLocale("zh-CN");
      await Promise.resolve();
    });
    expect(openCount).toHaveBeenCalledTimes(1);
    expect(closeCount).toHaveBeenCalledTimes(0);

    // Only an explicit Restart click closes and reconnects.
    const restartBtn = document.querySelector<HTMLButtonElement>('[data-testid="cli-restart"]')!;
    await act(async () => {
      restartBtn.click();
      await Promise.resolve();
    });
    expect(openCount).toHaveBeenCalledTimes(2);
    expect(closeCount).toHaveBeenCalledTimes(1);
  });
});
