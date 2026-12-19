// @vitest-environment jsdom
import { act, useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { APPEARANCE_CHANGED } from "../appearance";
import { Handle } from "../chrome";
import CommentCard from "../highlights/CommentCard";
import { usePointerDrag } from "./usePointerDrag";
import { usePublishedHandle } from "./useStableHooks";
import { clampTerminalHeight, TERMINAL_HEIGHT_KEY, useTerminalDock } from "./useTerminalDock";
import { useViewportWidth } from "./useViewport";
import { mount } from "../ui/mount";
import type { Anchor } from "../highlights/geometry";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mounted: ReturnType<typeof mount> | undefined;
const origResizeObserver = globalThis.ResizeObserver;

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.style.removeProperty("--nx-ui-scale");
  document.body.className = "";
  if (typeof globalThis.ResizeObserver === "undefined") {
    globalThis.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
  }
});

afterEach(() => {
  mounted?.unmount();
  mounted = undefined;
  globalThis.ResizeObserver = origResizeObserver;
  vi.restoreAllMocks();
});

describe("usePointerDrag and Handle lifecycle", () => {
  it("reserves room for stacked phone controls only when the editor still fits", () => {
    expect(clampTerminalHeight(150, 800, 720)).toBe(150);
    expect(clampTerminalHeight(150, 800, 375)).toBe(260);
    expect(clampTerminalHeight(150, 320, 375)).toBe(200);
    expect(clampTerminalHeight(350, 800, 375)).toBe(350);
  });

  it("clears body class and skips commit on window blur and pointercancel", () => {
    const deltas: number[] = [];
    const onCommit = vi.fn();
    const onEnd = vi.fn();

    function DragHost() {
      const { start } = usePointerDrag("p1");
      return (
        <div
          data-testid="drag-target"
          onPointerDown={(e) =>
            start(e, {
              axis: "y",
              bodyClass: "nx-dragging-row",
              onDelta: (d) => {
                deltas.push(d);
                return false;
              },
              onCommit,
              onEnd,
            })
          }
        />
      );
    }

    mounted = mount(<DragHost />);
    const target = document.querySelector<HTMLDivElement>('[data-testid="drag-target"]')!;

    act(() => {
      target.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientY: 200 }));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(true);

    act(() => {
      window.dispatchEvent(new Event("blur"));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(false);
    expect(onCommit).toHaveBeenCalledTimes(0);
    expect(onEnd).toHaveBeenCalledTimes(1);

    // Start again and abort with pointercancel: no commit, class removed.
    act(() => {
      target.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientY: 200 }));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(true);
    act(() => {
      window.dispatchEvent(new MouseEvent("pointercancel", { bubbles: true, clientY: 120 }));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(false);
    expect(onCommit).toHaveBeenCalledTimes(0);
    expect(deltas).toEqual([]);

    // Start again and finish cleanly with pointerup: applies delta and commits once.
    document.documentElement.style.setProperty("--nx-ui-scale", "2");
    act(() => {
      target.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientY: 200 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientY: 160 }));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(false);
    expect(deltas).toEqual([-20]);
    expect(onCommit).toHaveBeenCalledTimes(1);
  });

  it("cancels an active vertical terminal drag on unmount or project change", () => {
    function DockHost({ projectId }: { projectId: string }) {
      const area = useRef<HTMLDivElement | null>(null);
      const { startTerminalHeightDrag } = useTerminalDock(area, projectId);
      return (
        <div ref={area}>
          <Handle axis="row" onPointerDown={startTerminalHeightDrag} />
        </div>
      );
    }

    mounted = mount(<DockHost projectId="p1" />);
    const handle = document.querySelector<HTMLDivElement>(".nx-handle")!;

    act(() => {
      handle.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientY: 400 }));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(true);
    expect(handle.dataset.dragging).toBe("true");

    act(() => {
      window.dispatchEvent(new Event("blur"));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(false);
    expect(handle.dataset.dragging).toBeUndefined();
    expect(window.localStorage.getItem(TERMINAL_HEIGHT_KEY)).toBeNull();

    // Unmounting mid-drag removes the body class cleanly.
    act(() => {
      handle.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientY: 400 }));
    });
    expect(document.body.classList.contains("nx-dragging-row")).toBe(true);
    mounted.unmount();
    mounted = undefined;
    expect(document.body.classList.contains("nx-dragging-row")).toBe(false);
  });
});

describe("usePublishedHandle", () => {
  it("ignores inline callback identity changes and publishes null only on unmount", () => {
    const published: Array<{ value: number } | null> = [];
    const created = vi.fn();

    function Child({
      value,
      handleRef,
    }: {
      value: number;
      handleRef: (h: { value: number } | null) => void;
    }) {
      usePublishedHandle(
        handleRef,
        () => {
          created();
          return { value };
        },
        [value],
      );
      return null;
    }

    function Parent() {
      const [unrelated, setUnrelated] = useState(0);
      const [value, setValue] = useState(1);
      const [open, setOpen] = useState(true);
      return (
        <div>
          <button type="button" data-testid="bump-parent" onClick={() => setUnrelated((n) => n + 1)}>
            {unrelated}
          </button>
          <button type="button" data-testid="bump-value" onClick={() => setValue((n) => n + 1)}>
            value
          </button>
          <button type="button" data-testid="hide" onClick={() => setOpen(false)}>
            hide
          </button>
          {open ? <Child value={value} handleRef={(h) => published.push(h)} /> : null}
        </div>
      );
    }

    mounted = mount(<Parent />);
    expect(created).toHaveBeenCalledTimes(1);
    expect(published).toEqual([{ value: 1 }]);

    act(() => {
      document.querySelector<HTMLButtonElement>('[data-testid="bump-parent"]')!.click();
      document.querySelector<HTMLButtonElement>('[data-testid="bump-parent"]')!.click();
    });
    expect(created).toHaveBeenCalledTimes(1);
    expect(published).toEqual([{ value: 1 }]);

    act(() => {
      document.querySelector<HTMLButtonElement>('[data-testid="bump-value"]')!.click();
    });
    expect(created).toHaveBeenCalledTimes(2);
    expect(published).toEqual([{ value: 1 }, { value: 2 }]);

    act(() => {
      document.querySelector<HTMLButtonElement>('[data-testid="hide"]')!.click();
    });
    expect(published).toEqual([{ value: 1 }, { value: 2 }, null]);
  });
});

describe("useViewportWidth and CommentCard portal space", () => {
  it("recomputes zoomed shell width immediately on APPEARANCE_CHANGED", () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1200 });
    document.documentElement.style.setProperty("--nx-ui-scale", "1");

    function Reader() {
      const width = useViewportWidth();
      return <span data-testid="vw">{Math.round(width)}</span>;
    }

    mounted = mount(<Reader />);
    expect(document.querySelector('[data-testid="vw"]')?.textContent).toBe("1200");

    act(() => {
      document.documentElement.style.setProperty("--nx-ui-scale", "1.5");
      window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED));
    });
    expect(document.querySelector('[data-testid="vw"]')?.textContent).toBe("800");
  });

  it("portals the CommentCard overflow menu inside #root instead of document.body", () => {
    const root = document.createElement("div");
    root.id = "root";
    document.body.appendChild(root);

    const box: Anchor = {
      left: 40,
      top: 40,
      width: 100,
      height: 20,
      fragment: 0,
      mark: {
        id: "m1",
        purpose: "discussion",
        status: "open",
        revision: 1,
        round: 1,
        author: "user",
        document: "main.tex",
        comment: null,
        ranges: [{ element: { type: "prose" }, file: "main.tex", startLine: 1, startColumn: 1, endLine: 1, endColumn: 5, location: "exact" }],
        created: Date.now(),
        quote: "hello",
        suggestion: "",
        resolved: {},
        messages: [{ id: "msg1", body: "note", author: "user", at: Date.now() }],
        history: [],
        canSuggest: false,
        canRevise: true,
        canDelete: true,
        canInstruct: false,
        needsConfirmation: false,
      } as any,
    };

    try {
      mounted = mount(
        <CommentCard
          box={box}
          area={{ left: 0, top: 0, width: 800, height: 600 }}
          focus={false}
          thread={true}
          canEdit={true}
          stay={() => {}}
          leave={() => {}}
          dismiss={() => {}}
          send={async () => undefined}
          switchView={() => {}}
          count={1}
        />,
      );

      act(() => {
        document.querySelector<HTMLButtonElement>('[data-testid="comment-more"]')!.click();
      });

      const menu = document.querySelector('[data-testid="comment-menu"]');
      expect(menu).not.toBeNull();
      expect(root.contains(menu)).toBe(true);
    } finally {
      mounted?.unmount();
      mounted = undefined;
      root.remove();
    }
  });

  it("accumulates sub-pixel drag deltas cleanly at 200% UI zoom and clamps on viewport shrink", () => {
    const origRaf = window.requestAnimationFrame;
    const origCancelRaf = window.cancelAnimationFrame;
    const rafQueue = new Map<number, FrameRequestCallback>();
    let rafSeq = 0;
    window.requestAnimationFrame = ((cb: FrameRequestCallback) => {
      rafSeq += 1;
      rafQueue.set(rafSeq, cb);
      return rafSeq;
    }) as typeof window.requestAnimationFrame;
    window.cancelAnimationFrame = ((id: number) => {
      rafQueue.delete(id);
    }) as typeof window.cancelAnimationFrame;

    const flushRaf = () => {
      const batch = Array.from(rafQueue.values());
      rafQueue.clear();
      for (const fn of batch) fn(16);
    };

    try {
      Object.defineProperty(window, "innerHeight", { configurable: true, value: 900 });
      document.documentElement.style.setProperty("--nx-ui-scale", "2");

      function DockHarness() {
        const ref = useRef<HTMLDivElement | null>(null);
        const dock = useTerminalDock(ref, "p1");
        return (
          <div ref={ref}>
            <span data-testid="dock-h">{dock.terminalHeight}</span>
            <div data-testid="dock-handle" onPointerDown={dock.startTerminalHeightDrag} />
          </div>
        );
      }

      mounted = mount(<DockHarness />);
      const startH = Number(document.querySelector('[data-testid="dock-h"]')!.textContent);
      const handle = document.querySelector<HTMLElement>('[data-testid="dock-handle"]')!;

      // Drag downward in 1px viewport steps at 200% zoom (0.5 shell px per step),
      // flushing rAF on every frame so each move exercises rounding + anchor handling.
      // Twenty 1px steps must lower height by 10 shell px instead of freezing on Math.round.
      act(() => {
        handle.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientY: 300 }));
        for (let i = 1; i <= 20; i += 1) {
          window.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientY: 300 + i }));
          flushRaf();
        }
        window.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientY: 320 }));
      });
      const afterDrag = Number(document.querySelector('[data-testid="dock-h"]')!.textContent);
      expect(afterDrag).toBe(startH - 10);

      // Shrinking the window clamps bottom terminal height automatically.
      act(() => {
        Object.defineProperty(window, "innerHeight", { configurable: true, value: 400 });
        window.dispatchEvent(new Event("resize"));
        flushRaf();
      });
      const afterShrink = Number(document.querySelector('[data-testid="dock-h"]')!.textContent);
      expect(afterShrink).toBeLessThan(afterDrag);
    } finally {
      window.requestAnimationFrame = origRaf;
      window.cancelAnimationFrame = origCancelRaf;
    }
  });
});
