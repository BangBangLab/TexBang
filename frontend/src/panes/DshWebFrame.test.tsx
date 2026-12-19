// @vitest-environment jsdom
import { act, useState } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";
import DshWebFrame, { type DshWebFrameHandle } from "./DshWebFrame";

async function flushMicrotasks(rounds = 6) {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

describe("DshWebFrame", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    applyLocale(DEFAULT_LOCALE);
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  test("loads status once, renders the same-origin iframe, and does not reload on rerenders or locale switches", async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({ ready: true, url: "/api/projects/p1/agent/dsh-web/" }),
    });

    let bump!: () => void;
    function Harness() {
      const [n, setN] = useState(0);
      bump = () => setN((v) => v + 1);
      return (
        <div data-render={n}>
          <DshWebFrame projectId="p1" />
        </div>
      );
    }

    const view = mount(<Harness />);
    await flushMicrotasks();

    const iframe = view.container.querySelector('[data-testid="dsh-web-iframe"]') as HTMLIFrameElement | null;
    expect(iframe).not.toBeNull();
    expect(iframe!.getAttribute("src")).toBe("/api/projects/p1/agent/dsh-web/");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Rerenders and locale changes must NOT trigger a new status fetch or remount the iframe.
    act(() => {
      applyLocale("en");
      bump();
      bump();
    });
    await flushMicrotasks();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(view.container.querySelector('[data-testid="dsh-web-iframe"]')).toBe(iframe);
    view.unmount();
  });

  test("a focus request can be retried once the status response mounts the frame", async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({ ready: true }),
    });
    const attempts: boolean[] = [];
    const view = mount(
      <DshWebFrame projectId="p1" handleRef={(h) => {
        if (h) attempts.push(h.focus());
      }} />,
    );
    await flushMicrotasks();
    expect(attempts).toEqual([false, true]);
    expect(document.activeElement).toBe(view.container.querySelector("iframe"));
    view.unmount();
  });

  test("shows Configure API Key button when DSH key is missing", async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({
        ready: false,
        needsApiKey: true,
        error: "DSH requires a DeepSeek API key.",
      }),
    });
    const onConfigure = vi.fn();
    const view = mount(<DshWebFrame projectId="p1" onConfigureAgent={onConfigure} />);
    await flushMicrotasks();

    const btn = view.container.querySelector('[data-testid="dsh-web-configure"]') as HTMLButtonElement | null;
    expect(btn).not.toBeNull();
    act(() => {
      btn!.click();
    });
    expect(onConfigure).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  test("restarts the DSH WebUI backend when handle.restart() is invoked", async () => {
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ready: true, url: "/api/projects/p1/agent/dsh-web/" }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ok: true }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ready: true, url: "/api/projects/p1/agent/dsh-web/" }),
      });

    let handle: DshWebFrameHandle | null = null;
    const view = mount(
      <DshWebFrame
        projectId="p1"
        handleRef={(h) => {
          handle = h;
        }}
      />,
    );
    await flushMicrotasks();
    expect(view.container.querySelector('[data-testid="dsh-web-iframe"]')).not.toBeNull();

    act(() => {
      handle?.restart();
    });
    await flushMicrotasks();

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/projects/p1/agent/dsh-web-restart");
    expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: "POST" });
    view.unmount();
  });
});
