import { act } from "react";
import { afterEach, beforeEach, expect, it, vi, type MockInstance } from "vitest";
import api, { ApiError } from "../api";
import { lineFingerprint, makePreviewIntent, type HtmlSourceMap, type PreviewIntent } from "../preview-navigation";
import type { QuickInputRule } from "../quick-input";
import type { PreviewQuickInput } from "../quick-input-preview";
import { mount } from "../ui/mount";
import HtmlSourceSync from "./HtmlSourceSync";

const project = "fixture";
const main = "根稿.tex";
const build = "a".repeat(64);
const path = `/api/projects/fixture/web-builds/${build}/site/index.html`;
const map: HtmlSourceMap = { version: 1, build, document: main, sources: { "0": {
  path: main, sha256: "", lines: ["first", "second", "third"].map(lineFingerprint),
} } };
const notice = vi.fn();
const jump = vi.fn();
let paper: { doc: Document; path: string };
let ui: ReturnType<typeof mount>;
let scrolled: ReturnType<typeof vi.fn>;
let fetchMap: MockInstance<typeof api.websiteSourceMap>;
function where(line: number): PreviewIntent { return makePreviewIntent(main, main, line, 0); }
function view(intent: PreviewIntent | null, pending = false) {
  return <HtmlSourceSync document={main} projectId={project} paper={paper} intent={intent}
    pending={pending} onSourceJump={jump} notify={notice} />;
}
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const doc = document.implementation.createHTMLDocument();
  doc.body.innerHTML = '<p data-sourcepos="0:1:1">first</p><p data-sourcepos="0:2:1">second</p><p data-sourcepos="0:3:1">third</p>';
  for (const [i, item] of [...doc.querySelectorAll("p")].entries()) {
    vi.spyOn(item, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 600 * (i + 1), 100, 20));
  }
  scrolled = vi.fn();
  Object.defineProperties(doc.documentElement, { scrollTo: { value: scrolled }, clientHeight: { value: 300 } });
  paper = { doc, path };
  fetchMap = vi.spyOn(api, "websiteSourceMap").mockResolvedValue(map);
});
afterEach(() => { ui?.unmount(); vi.restoreAllMocks(); vi.clearAllMocks(); vi.useRealTimers(); });

function holdMap() {
  let resolve!: (value: HtmlSourceMap) => void;
  let reject!: (error: Error) => void;
  fetchMap.mockReturnValueOnce(new Promise<HtmlSourceMap>((yes, no) => { resolve = yes; reject = no; }));
  return { resolve, reject };
}

function gesture(line: number, type = "dblclick") {
  const target = paper.doc.querySelectorAll("p")[line - 1];
  act(() => target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true })));
}

it("requests only the displayed build and latest target after fonts and a frame swap are ready", async () => {
  let ready!: () => void;
  Object.defineProperty(paper.doc, "fonts", { value: { status: "loading", ready: new Promise<void>((r) => { ready = r; }) } });
  ui = mount(view(where(1), true));
  await act(async () => {});
  expect(fetchMap).toHaveBeenCalledExactlyOnceWith(project, build, main, expect.any(AbortSignal));
  ui.rerender(view(where(2)));
  ui.rerender(view(where(3)));
  expect(scrolled).not.toHaveBeenCalled();
  await act(async () => { ready(); });
  expect(scrolled).toHaveBeenCalledExactlyOnceWith({ top: 1700, behavior: "instant" });
});

it("a reader's wheel cancels a waiting jump and ordinary interaction never sends a reverse message", async () => {
  const initial = where(1);
  ui = mount(view(initial, true));
  await act(async () => {});
  act(() => paper.doc.dispatchEvent(new WheelEvent("wheel")));
  ui.rerender(view(initial));
  expect(scrolled).not.toHaveBeenCalled();
  expect(jump).not.toHaveBeenCalled();
  ui.rerender(view(where(2)));
  expect(scrolled).toHaveBeenCalledTimes(1);
  const paragraph = paper.doc.querySelector("p")!;
  act(() => paragraph.dispatchEvent(new MouseEvent("dblclick", { bubbles: true, cancelable: true })));
  expect(jump).toHaveBeenCalledWith(expect.objectContaining({ document: main, path: main, line: 1 }));
});

it("keeps a manual scroll made after typing but before either build can send its follow", async () => {
  ui = mount(view(null));
  await act(async () => {});
  const edit = Date.now() - 50;
  act(() => paper.doc.dispatchEvent(new WheelEvent("wheel")));
  ui.rerender(view({ ...where(2), gentle: true, since: edit, htmlOnly: true }));
  ui.rerender(view({ ...where(2), gentle: true, since: edit, pdfBuild: 9 }));
  expect(scrolled).not.toHaveBeenCalled();
  ui.rerender(view({ ...where(2), gentle: true, since: Date.now() + 1 }));
  expect(scrolled).toHaveBeenCalledOnce();
});

it("late maps are ignored after unmount and old builds never fall back to a different map", async () => {
  fetchMap.mockResolvedValue({ ...map, build: "b".repeat(64) });
  ui = mount(view(where(1)));
  await act(async () => {});
  expect(notice).toHaveBeenLastCalledWith(expect.stringContaining("Source mapping is unavailable"));
  expect(scrolled).not.toHaveBeenCalled();
  const signal = fetchMap.mock.calls[0][3]!;
  expect(signal.aborted).toBe(false);
  ui.unmount();
  expect(signal.aborted).toBe(true);
  ui = mount(<div />);
});

it("uses only the last explicit gesture and captures its original word before the map is ready", async () => {
  const held = holdMap();
  ui = mount(view(null));
  const paragraphs = paper.doc.querySelectorAll("p");
  let caret = paragraphs[0].firstChild;
  Object.defineProperty(paper.doc, "caretPositionFromPoint", { value: () => ({ offsetNode: caret, offset: 1 }) });
  gesture(1);
  caret = paragraphs[2].firstChild;
  gesture(3);
  caret = paragraphs[1].firstChild;
  expect(jump).not.toHaveBeenCalled();
  expect(notice).toHaveBeenLastCalledWith(expect.stringContaining("Loading the source map"));
  await act(async () => held.resolve(map));
  expect(jump).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ line: 3, hint: expect.objectContaining({ word: "third" }) }));
});

it("only an accepted source menu command navigates, including while the map is loading", async () => {
  const held = holdMap();
  Object.defineProperty(paper.doc, "defaultView", { value: { frameElement: document.createElement("iframe") } });
  ui = mount(view(null));
  gesture(1, "click");
  gesture(2, "contextmenu");
  expect(jump).not.toHaveBeenCalled();
  expect(notice).not.toHaveBeenCalledWith(expect.stringContaining("Loading the source map"));
  act(() => ui.container.querySelector<HTMLButtonElement>('[role="menuitem"]')!.click());
  expect(notice).toHaveBeenLastCalledWith(expect.stringContaining("Loading the source map"));
  await act(async () => held.resolve(map));
  expect(jump).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ line: 2 }));
  gesture(3, "contextmenu");
  expect(jump).toHaveBeenCalledTimes(1);
});

it("copies and inserts the captured selection with source following disabled", async () => {
  const frame = document.body.appendChild(document.createElement("iframe"));
  const originalClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  try {
    paper = { doc: frame.contentDocument!, path };
    paper.doc.body.innerHTML = '<p data-sourcepos="0:1:1">alpha <strong>beta</strong> gamma</p>';
    const paragraph = paper.doc.querySelector("p")!;
    const range = paper.doc.createRange();
    range.setStart(paragraph.firstChild!, 2);
    range.setEnd(paragraph.querySelector("strong")!.firstChild!, 2);
    paper.doc.getSelection()!.addRange(range);
    const rule: QuickInputRule = {
      id: "review", name: "Review", command: "", shortcut: "", showInMenu: true,
      prefix: { text: "[", enabled: true, ownLine: false },
      suffix: { text: "]", enabled: true, ownLine: false },
    };
    const insert = vi.fn<PreviewQuickInput["insert"]>();
    const held = holdMap();
    const quickView = () => <HtmlSourceSync document={main} projectId={project} paper={paper}
      pending={false} syncEnabled={false} onSourceJump={jump} notify={notice}
      quickInput={{ rules: [rule], insert }} />;
    ui = mount(quickView());
    const button = (label: string) => [...ui.container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')]
      .find((item) => item.textContent === label);

    gesture(1);
    expect(jump).not.toHaveBeenCalled();
    gesture(1, "contextmenu");
    expect(button("Show this in the source")).toBeUndefined();
    await act(async () => { button("Copy")!.click(); });
    expect(writeText).toHaveBeenCalledWith("pha be");
    gesture(1, "contextmenu");
    act(() => button("Review")!.click());
    expect(notice).toHaveBeenLastCalledWith(expect.stringContaining("Loading the source map"));
    // The menu captured the range before focusing one of its buttons.
    paper.doc.getSelection()!.removeAllRanges();
    await act(async () => held.resolve(map));
    expect(insert).toHaveBeenCalledExactlyOnceWith(rule, {
      document: main, version: `html:${map.build}`, selection: "pha be",
      start: { jump: expect.objectContaining({ path: main, line: 1 }), text: {
        word: "alpha", offset: 2, before: "", after: " beta gamma",
      } },
      end: { jump: expect.objectContaining({ path: main, line: 1 }), text: {
        word: "beta", offset: 2, before: "alpha ", after: " gamma",
      } },
    }, expect.any(Function));
    const isCurrent = insert.mock.calls[0][2];
    expect(isCurrent()).toBe(true);
    paper = { doc: document.implementation.createHTMLDocument(), path: path.replace(build, "b".repeat(64)) };
    ui.rerender(quickView());
    expect(isCurrent()).toBe(false);
  } finally {
    frame.remove();
    if (originalClipboard) Object.defineProperty(navigator, "clipboard", originalClipboard);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
  await act(async () => {});
});

it.each(["wheel", "disabled", "document", "newer source jump", "timeout"])("cancels a pending reverse after %s", async (change) => {
  const held = holdMap();
  vi.useFakeTimers();
  ui = mount(view(null));
  gesture(2);
  if (change === "wheel") act(() => paper.doc.dispatchEvent(new WheelEvent("wheel")));
  if (change === "disabled") ui.rerender(<div />);
  if (change === "document") {
    paper = { doc: document.implementation.createHTMLDocument(), path: path.replace(build, "b".repeat(64)) };
    ui.rerender(view(null));
  }
  if (change === "newer source jump") ui.rerender(view(where(3)));
  if (change === "timeout") {
    act(() => vi.advanceTimersByTime(10000));
    expect(notice).toHaveBeenLastCalledWith(expect.stringContaining("still loading"));
  }
  await act(async () => held.resolve(map));
  expect(jump).not.toHaveBeenCalled();
});

it.each([[404, "unavailable for this version"], [500, "Could not load the source map"]] as const)(
  "reports a failed map (%s) and clears the waiting command", async (status, message) => {
    const held = holdMap();
    ui = mount(view(null));
    gesture(2);
    await act(async () => held.reject(new ApiError(status, "fixture")));
    expect(notice).toHaveBeenLastCalledWith(expect.stringContaining(message));
    expect(jump).not.toHaveBeenCalled();
  });
