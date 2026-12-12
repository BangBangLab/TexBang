import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";
import { captureHtmlPlace, restoreHtmlPlace, transferHtmlPlace, type HtmlBookmark } from "./html-place";
import HtmlPreview from "./HtmlPreview";

vi.mock("./html-place", () => ({ captureHtmlPlace: vi.fn(), restoreHtmlPlace: vi.fn(), transferHtmlPlace: vi.fn() }));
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
  applyLocale(DEFAULT_LOCALE);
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

it("names the automatic appearance Default on both readers and stores the existing auto preference", () => {
  ui.rerender(<>
    <HtmlPreview projectId="synthetic" document="paper.tex" />
    <HtmlPreview projectId="synthetic" document="paper.tex" readerBuildButton={{ current: null }} />
  </>);
  const zhGroups = [...ui.container.querySelectorAll('[role="group"][aria-label="HTML 外观"]')];
  const zhButtons = zhGroups.map((group) => [...group.querySelectorAll("button")]);
  expect(zhButtons).toHaveLength(2);
  for (const modes of zhButtons) {
    expect(modes.map((button) => button.textContent)).toEqual(["默认", "浅色", "深色"]);
    expect(modes[0].getAttribute("aria-label") ?? modes[0].textContent).toBe("默认");
  }
  act(() => { applyLocale("en"); });
  const groups = [...ui.container.querySelectorAll('[role="group"][aria-label="HTML appearance"]')];
  const buttons = groups.map((group) => [...group.querySelectorAll("button")]);
  expect(buttons).toHaveLength(2);
  for (const modes of buttons) {
    expect(modes.map((button) => button.textContent)).toEqual(["Default", "Light", "Dark"]);
    expect(modes[0].getAttribute("aria-label") ?? modes[0].textContent).toBe("Default");
  }
  act(() => buttons[1][2].click());
  expect(buttons[0][2].getAttribute("aria-pressed")).toBe("true");
  act(() => buttons[0][0].click());
  expect(buttons[1][0].getAttribute("aria-pressed")).toBe("true");
  expect(localStorage.getItem("nexttex.html.theme")).toBe("auto");
});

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

it("saves the iframe before React detaches it even without a header click", () => {
  ui.unmount();
  const bookmark: HtmlBookmark = { zoom: 1.4 };
  ui = mount(<HtmlPreview projectId="synthetic" document="paper.tex" bookmark={bookmark} />);
  publish("one");
  const original = loaded(current());
  const place = { fraction: 0.4, left: 0, marks: [] };
  vi.mocked(captureHtmlPlace).mockReturnValue(place);
  expect(original.documentElement.style.getPropertyValue("--nexttex-paper-zoom")).toBe("1.4");
  ui.rerender(<div />);
  expect(captureHtmlPlace).toHaveBeenCalledWith(original);
  expect(bookmark).toEqual({ place, zoom: 1.4 });
});

it("resumes the reading window's own place only on its first paper load after a switch", async () => {
  ui.unmount();
  const bookmark: HtmlBookmark = {};
  const viewer = <HtmlPreview projectId="synthetic" document="paper.tex" bookmark={bookmark} />;
  ui = mount(viewer);
  publish("one");
  const original = loaded(current());
  const place = { fraction: 0.6, left: 0, marks: [] };
  vi.mocked(captureHtmlPlace).mockReturnValue(place);
  ui.unmount();
  expect(captureHtmlPlace).toHaveBeenCalledExactlyOnceWith(original);
  ui = mount(viewer);
  publish("two");
  const resumed = loaded(current());
  await act(async () => {});
  expect(restoreHtmlPlace).toHaveBeenCalledExactlyOnceWith(resumed, place);
  loaded(current(), { hash: "bibliography" });
  expect(restoreHtmlPlace).toHaveBeenCalledOnce();
});

it("keeps a reader's new scroll if they move while returning paper fonts are loading", async () => {
  ui.unmount();
  const bookmark: HtmlBookmark = { place: { fraction: 0.6, left: 0, marks: [] } };
  ui = mount(<HtmlPreview projectId="synthetic" document="paper.tex" bookmark={bookmark} />);
  publish("one");
  let finish!: () => void;
  const resumed = loaded(current(), { fonts: new Promise<void>((done) => { finish = done; }) });
  resumed.documentElement.scrollTop = 240;
  await act(async () => { finish(); });
  expect(restoreHtmlPlace).not.toHaveBeenCalled();
});

it("keeps the bookmark when history leaves a frame with a URL but no root element yet", () => {
  ui.unmount();
  const place = { fraction: 0.6, left: 0, marks: [] };
  const bookmark: HtmlBookmark = { place, zoom: 1.4 };
  ui = mount(<HtmlPreview projectId="synthetic" document="paper.tex" bookmark={bookmark} />);
  publish("one");
  const frame = current();
  Object.defineProperty(frame, "contentDocument", {
    configurable: true, value: { location: new URL(frame.src), documentElement: null },
  });
  ui.rerender(<div />);
  expect(captureHtmlPlace).not.toHaveBeenCalled();
  expect(bookmark).toEqual({ place, zoom: 1.4 });
});

it("retains the previous bookmark if the reader leaves before it has been restored", async () => {
  ui.unmount();
  const place = { fraction: 0.6, left: 0, marks: [] };
  const bookmark: HtmlBookmark = { place };
  ui = mount(<HtmlPreview projectId="synthetic" document="paper.tex" bookmark={bookmark} />);
  publish("one");
  let finish!: () => void;
  const resumed = loaded(current(), { fonts: new Promise<void>((done) => { finish = done; }) });
  ui.rerender(<div />);
  expect(captureHtmlPlace).not.toHaveBeenCalled();
  expect(bookmark.place).toBe(place);
  await act(async () => { finish(); });
  expect(restoreHtmlPlace).not.toHaveBeenCalledWith(resumed, place);
  ui.rerender(<HtmlPreview projectId="synthetic" document="paper.tex" bookmark={bookmark} />);
  publish("two");
  const next = loaded(current(), { fonts: new Promise(() => {}) });
  next.documentElement.scrollTop = 240;
  ui.rerender(<div />);
  expect(captureHtmlPlace).toHaveBeenCalledExactlyOnceWith(next);
});
