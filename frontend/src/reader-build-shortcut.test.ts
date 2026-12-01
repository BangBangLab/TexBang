import { afterEach, expect, it, vi } from "vitest";
import { bindReaderBuildShortcut } from "./reader-build-shortcut";

function key(target: Element, init: KeyboardEventInit = {}) {
  const Keyboard = target.ownerDocument.defaultView!.KeyboardEvent;
  const event = new Keyboard("keydown", {
    key: "b", code: "KeyB", ctrlKey: true, cancelable: true, bubbles: true, ...init,
  });
  target.dispatchEvent(event);
  return event;
}

afterEach(() => document.body.replaceChildren());

it("builds through the current button and consumes held or busy shortcuts", () => {
  const button = document.createElement("button");
  const click = vi.fn();
  button.addEventListener("click", click);
  const ref = { current: button as HTMLButtonElement | null };
  const stop = bindReaderBuildShortcut(document, ref);
  try {
    expect(key(document.body).defaultPrevented).toBe(true);
    expect(key(document.body, { repeat: true }).defaultPrevented).toBe(true);
    button.disabled = true;
    expect(key(document.body).defaultPrevented).toBe(true);
    expect(click).toHaveBeenCalledTimes(1);
    ref.current = null;
    expect(key(document.body).defaultPrevented).toBe(false);
  } finally { stop(); }
});

it("reserves only an unmodified Control+B outside editable fields", () => {
  const button = document.createElement("button");
  const click = vi.fn();
  button.addEventListener("click", click);
  const stop = bindReaderBuildShortcut(document, { current: button });
  try {
    const ignored = [
      { ctrlKey: false }, { ctrlKey: false, metaKey: true }, { metaKey: true },
      { shiftKey: true }, { altKey: true }, { isComposing: true }, { key: "x", code: "KeyX" },
    ];
    for (const modifiers of ignored) expect(key(document.body, modifiers).defaultPrevented).toBe(false);
    const field = document.body.appendChild(document.createElement("input"));
    expect(key(field).defaultPrevented).toBe(false);
    field.addEventListener("keydown", (event) => event.preventDefault(), { once: true });
    key(field);
    expect(click).not.toHaveBeenCalled();
  } finally { stop(); }
});

it("handles the paper document across realms and releases the old document on cleanup", () => {
  const frame = document.body.appendChild(document.createElement("iframe"));
  const paper = frame.contentDocument!;
  const button = document.createElement("button");
  const click = vi.fn();
  button.addEventListener("click", click);
  const stop = bindReaderBuildShortcut(paper, { current: button });
  const paragraph = paper.body.appendChild(paper.createElement("p"));
  try {
    expect(key(paragraph).defaultPrevented).toBe(true);
    const editable = paper.body.appendChild(paper.createElement("div"));
    editable.setAttribute("contenteditable", "plaintext-only");
    expect(key(editable.appendChild(paper.createElement("span"))).defaultPrevented).toBe(false);
    expect(click).toHaveBeenCalledTimes(1);
  } finally { stop(); }
  expect(key(paragraph).defaultPrevented).toBe(false);
  expect(click).toHaveBeenCalledTimes(1);
});
