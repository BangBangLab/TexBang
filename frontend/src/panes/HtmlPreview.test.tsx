import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { mount } from "../ui/mount";
import { transferHtmlPlace } from "./html-place";
import HtmlPreview from "./HtmlPreview";

vi.mock("./html-place", () => ({ transferHtmlPlace: vi.fn() }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

class Stream {
  static latest: Stream;
  onmessage?: (message: { data: string }) => void;
  close = vi.fn();
  constructor() { Stream.latest = this; }
}

let ui: ReturnType<typeof mount>;
beforeEach(() => {
  vi.stubGlobal("EventSource", Stream);
  ui = mount(<HtmlPreview projectId="synthetic" document="paper.tex" />);
});
afterEach(() => {
  ui.unmount();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function publish(build: string) {
  const preview = `/api/projects/synthetic/web-builds/${build}/site/index.html`;
  const result = { document: "paper.tex", building: false, stale: false, error: "", result: { preview } };
  act(() => Stream.latest.onmessage?.({ data: JSON.stringify(result) }));
}
function current() { return ui.container.querySelector<HTMLIFrameElement>('[data-testid="html-document"]')!; }
function pending() { return ui.container.querySelector<HTMLIFrameElement>("iframe[inert]")!; }

function loaded(frame: HTMLIFrameElement, options: { fonts?: Promise<unknown>; discoverOnLayout?: boolean; hash?: string; noFonts?: boolean } = {}) {
  const location = new URL(frame.src);
  location.hash = options.hash ?? "";
  const root = document.createElement("html");
  let laidOut = false;
  vi.spyOn(root, "getBoundingClientRect").mockImplementation(() => { laidOut = true; return new DOMRect(); });
  const doc = {
    location, documentElement: root,
    fonts: options.noFonts ? undefined : {
      get status() { return options.fonts && (!options.discoverOnLayout || laidOut) ? "loading" : "loaded"; },
      get ready() { return options.discoverOnLayout && !laidOut ? Promise.resolve() : options.fonts ?? Promise.resolve(); },
    },
  };
  Object.defineProperty(frame, "contentDocument", { configurable: true, value: doc });
  act(() => frame.dispatchEvent(new Event("load")));
  return doc;
}

it("keeps the latest reading position live through a superseded load and a slow font", async () => {
  publish("one");
  const initial = current();
  const first = loaded(initial);
  publish("two");
  let resolveFont!: () => void;
  loaded(pending(), { fonts: new Promise<void>((resolve) => { resolveFont = resolve; }) });
  publish("three");
  const wanted = pending();
  let newestReady!: () => void;
  const newest = loaded(wanted, { discoverOnLayout: true, fonts: new Promise<void>((resolve) => { newestReady = resolve; }) });
  await act(async () => { resolveFont(); });
  expect(current()).toBe(initial);
  expect(transferHtmlPlace).not.toHaveBeenCalled();
  // The old frame is still the actual reader, including changes made while waiting.
  first.location.hash = "section-clicked-during-build";
  await act(async () => { newestReady(); });
  expect(transferHtmlPlace).toHaveBeenCalledExactlyOnceWith(first, newest);
  expect(current()).toBe(wanted);
  expect(ui.container.querySelectorAll("iframe")).toHaveLength(1);
  expect(wanted.getAttribute("sandbox")).toBe("allow-same-origin");
});

it("leaves in-paper navigation and an explicit new fragment in charge", () => {
  publish("one");
  const visible = current();
  loaded(visible, { hash: "contents" });
  publish("one");
  expect(current()).toBe(visible);
  expect(pending()).toBeNull();
  expect(transferHtmlPlace).not.toHaveBeenCalled();
  publish("two");
  const next = pending();
  loaded(next, { hash: "explicit-target", noFonts: true });
  expect(current()).toBe(next);
  expect(transferHtmlPlace).not.toHaveBeenCalled();
});

it("publishes the latest HTML once when its font stalls or fails", async () => {
  vi.useFakeTimers();
  publish("one");
  loaded(current());
  publish("two");
  const stalled = pending();
  let finishFont!: () => void;
  loaded(stalled, { fonts: new Promise<void>((resolve) => { finishFont = resolve; }) });
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(current()).toBe(stalled);
  await act(async () => { finishFont(); });
  expect(transferHtmlPlace).toHaveBeenCalledTimes(1);
  publish("three");
  const failed = pending();
  await act(async () => { loaded(failed, { fonts: Promise.reject(new Error("font unavailable")) }); });
  expect(current()).toBe(failed);
  expect(transferHtmlPlace).toHaveBeenCalledTimes(2);
});
