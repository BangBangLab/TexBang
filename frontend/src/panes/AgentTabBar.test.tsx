// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { AgentWindow } from "../api";
import { mount } from "../ui/mount";
import { AgentTabBar } from "./AgentTabBar";

async function click(el: HTMLElement) {
  await act(async () => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
  });
}

const ONE_WINDOW: AgentWindow[] = [
  { id: "w1", provider: "claude", seq: 1, dshSlot: "", running: true, createdAt: 1 },
];

const THREE_WINDOWS: AgentWindow[] = [
  { id: "w1", provider: "claude", seq: 1, dshSlot: "", running: true, createdAt: 1 },
  { id: "w2", provider: "codex", seq: 1, dshSlot: "", running: true, createdAt: 2 },
  { id: "w3", provider: "claude", seq: 2, dshSlot: "", running: true, createdAt: 3 },
];

const FOUR_WINDOWS: AgentWindow[] = [
  ...THREE_WINDOWS,
  { id: "w4", provider: "dsh", seq: 1, dshSlot: "", running: true, createdAt: 4 },
];

function firePointer(target: EventTarget, type: string, init: Record<string, unknown>) {
  const ctor = typeof PointerEvent === "function" ? PointerEvent : MouseEvent;
  target.dispatchEvent(new ctor(type, { bubbles: true, cancelable: true, ...init }));
}

describe("AgentTabBar", () => {
  afterEach(() => {
    document.body.className = "";
    vi.restoreAllMocks();
  });

  test("single window keeps classic agent-open control, shows + button, and ignores right-click", async () => {
    const onConfigure = vi.fn();
    const onAdd = vi.fn();
    const view = await mount(
      <AgentTabBar
        windows={ONE_WINDOW}
        activeId="w1"
        onSelect={vi.fn()}
        onConfigure={onConfigure}
        onAdd={onAdd}
        onClose={vi.fn()}
        onReorder={vi.fn()}
      />,
    );

    const openBtn = view.container.querySelector<HTMLButtonElement>('[data-testid="agent-open"]')!;
    expect(openBtn).not.toBeNull();
    expect(openBtn.textContent).toContain("Claude Code");

    await click(openBtn);
    expect(onConfigure).toHaveBeenCalledWith("w1");

    const addBtn = view.container.querySelector<HTMLButtonElement>('[data-testid="agent-add"]')!;
    expect(addBtn.disabled).toBe(false);
    await click(addBtn);
    expect(onAdd).toHaveBeenCalledTimes(1);

    // Single window must NOT open right-click close menu.
    const slot = view.container.querySelector<HTMLElement>('[data-testid="agent-tab-0"]')!;
    await act(async () => {
      slot.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 40, clientY: 20 }));
    });
    expect(document.querySelector('[data-testid="agent-tab-menu"]')).toBeNull();
    await view.unmount();
  });

  test("multi-window switches on inactive click, configures on active click, and caps + at 4", async () => {
    const onSelect = vi.fn();
    const onConfigure = vi.fn();
    const view = await mount(
      <AgentTabBar
        windows={FOUR_WINDOWS}
        activeId="w1"
        onSelect={onSelect}
        onConfigure={onConfigure}
        onAdd={vi.fn()}
        onClose={vi.fn()}
        onReorder={vi.fn()}
      />,
    );

    // Duplicate Claude windows carry stable seq numbers.
    expect(view.container.querySelector('[data-testid="agent-tab-0"]')!.textContent).toContain("Claude Code 1");
    expect(view.container.querySelector('[data-testid="agent-tab-1"]')!.textContent).toContain("CodeX");
    expect(view.container.querySelector('[data-testid="agent-tab-2"]')!.textContent).toContain("Claude Code 2");
    expect(view.container.querySelector('[data-testid="agent-tab-3"]')!.textContent).toContain("DSH");

    // + button is disabled at max (4).
    const addBtn = view.container.querySelector<HTMLButtonElement>('[data-testid="agent-add"]')!;
    expect(addBtn.disabled).toBe(true);

    // Clicking active card opens configure; clicking inactive card switches.
    await click(view.container.querySelector<HTMLElement>('[data-testid="agent-open"]')!);
    expect(onConfigure).toHaveBeenCalledWith("w1");

    const secondBtn = view.container.querySelector<HTMLElement>('[data-testid="agent-tab-1"] button')!;
    await click(secondBtn);
    expect(onSelect).toHaveBeenCalledWith("w2");

    await view.unmount();
  });

  test("right-click menu opens when >1 windows exist, respects Shift+RightClick, and closes target", async () => {
    const onConfigure = vi.fn();
    const onClose = vi.fn();
    const view = await mount(
      <AgentTabBar
        windows={THREE_WINDOWS}
        activeId="w1"
        onSelect={vi.fn()}
        onConfigure={onConfigure}
        onAdd={vi.fn()}
        onClose={onClose}
        onReorder={vi.fn()}
      />,
    );

    const tab1 = view.container.querySelector<HTMLElement>('[data-testid="agent-tab-1"]')!;

    // Shift+RightClick stays the browser's.
    await act(async () => {
      tab1.dispatchEvent(
        new MouseEvent("contextmenu", { bubbles: true, cancelable: true, shiftKey: true, clientX: 80, clientY: 20 }),
      );
    });
    expect(document.querySelector('[data-testid="agent-tab-menu"]')).toBeNull();

    // Plain right-click opens kit Menu with configure + destructive close.
    await act(async () => {
      tab1.dispatchEvent(
        new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 80, clientY: 20 }),
      );
    });
    const menu = document.querySelector<HTMLElement>('[data-testid="agent-tab-menu"]')!;
    expect(menu).not.toBeNull();
    expect(menu.textContent).toContain("CodeX");

    await click(menu.querySelector<HTMLElement>('[data-testid="agent-tab-close"]')!);
    expect(onClose).toHaveBeenCalledWith("w2");
    expect(document.querySelector('[data-testid="agent-tab-menu"]')).toBeNull();

    await view.unmount();
  });

  test("pointer drag reorders cards horizontally and keyboard Alt+Arrow reorders cleanly", async () => {
    const onReorder = vi.fn();
    const view = await mount(
      <AgentTabBar
        windows={THREE_WINDOWS}
        activeId="w1"
        onSelect={vi.fn()}
        onConfigure={vi.fn()}
        onAdd={vi.fn()}
        onClose={vi.fn()}
        onReorder={onReorder}
      />,
    );

    const tabs = [0, 1, 2].map(
      (i) => view.container.querySelector<HTMLElement>(`[data-testid="agent-tab-${i}"]`)!,
    );
    tabs.forEach((el, idx) => {
      vi.spyOn(el, "getBoundingClientRect").mockReturnValue({
        left: idx * 100,
        right: (idx + 1) * 100,
        top: 0,
        bottom: 32,
        width: 100,
        height: 32,
        x: idx * 100,
        y: 0,
        toJSON: () => ({}),
      });
    });

    // Drag card 0 across card 2's midpoint -> moves w1 to the end.
    await act(async () => {
      firePointer(tabs[0], "pointerdown", { button: 0, clientX: 40, clientY: 16 });
      firePointer(window, "pointermove", { clientX: 280, clientY: 16 });
    });
    expect(document.body.classList.contains("nx-reordering-agents")).toBe(true);
    expect(tabs[2].getAttribute("data-drop-after")).toBe("true");

    await act(async () => {
      firePointer(window, "pointerup", { clientX: 280, clientY: 16 });
    });
    expect(document.body.classList.contains("nx-reordering-agents")).toBe(false);
    expect(onReorder).toHaveBeenCalledWith(["w2", "w3", "w1"]);

    // Keyboard Alt+ArrowLeft on card 1 moves w2 before w1.
    const btn1 = tabs[1].querySelector<HTMLButtonElement>("button")!;
    await act(async () => {
      btn1.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", altKey: true, bubbles: true, cancelable: true }));
    });
    expect(onReorder).toHaveBeenLastCalledWith(["w2", "w1", "w3"]);

    await view.unmount();
  });
});
