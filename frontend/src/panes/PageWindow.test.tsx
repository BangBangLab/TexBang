import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import api from "../api";
import { pageWindowRequest } from "../page-window";
import * as follow from "../reader-follow";
import { connect, disconnect, get, set } from "../store";
import { mount } from "../ui/mount";
import PageWindow from "./PageWindow";

vi.mock("../store", async (original) => ({
  ...(await original<typeof import("../store")>()), connect: vi.fn(), disconnect: vi.fn(),
}));
vi.mock("./Pdf", () => ({ default: ({ document, intent }: { document: string; intent?: { line: number } }) =>
  <div data-test-pdf={document} data-test-line={intent?.line} /> }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

class Stream {
  static instances: Stream[] = [];
  close = vi.fn();
  constructor(public url: string) { Stream.instances.push(this); }
}
const projectId = "reader-project";
const paper = "chapters/论文 #+&.tex";
const lists = { previews: ["main.tex", paper], candidates: ["main.tex", paper], owners: {}, visible: paper };
let ui: ReturnType<typeof mount>;

beforeEach(() => {
  Stream.instances = [];
  vi.stubGlobal("EventSource", Stream);
  vi.spyOn(api, "open").mockResolvedValue({ ...lists, name: "Example", autocompile: false });
  vi.spyOn(api, "documents").mockResolvedValue({ ...lists, autocompile: false });
  vi.spyOn(api, "compile").mockRejectedValue(new Error("PDF build failed"));
  vi.spyOn(api, "buildWebsite").mockRejectedValue(new Error("HTML build failed"));
  set({ previewFormat: "pdf", candidates: [], previews: [], activePreview: "" });
});
afterEach(() => {
  ui?.unmount();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

async function renderReader(search: string) {
  history.replaceState(null, "", search);
  ui = mount(<PageWindow request={pageWindowRequest(location.search)!} />);
  await settled();
}
const settled = () => act(async () => { await vi.dynamicImportSettled(); });
function link(name: "PDF" | "HTML") {
  const nav = ui.container.querySelector("nav.nx-segmented")!;
  return [...nav.querySelectorAll("a")].find((a) => a.textContent === name)!;
}
async function choose(name: "PDF" | "HTML") {
  await act(async () => { link(name).click(); await vi.dynamicImportSettled(); });
}
async function rebuild() {
  await act(async () => {
    document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "b", code: "KeyB", ctrlKey: true, bubbles: true, cancelable: true }));
  });
}

it("pins a legacy address, switches just this reader and follows its history with the current build shortcut", async () => {
  await renderReader(`/?page=${projectId}&layout=small#reader`);
  expect(new URL(location.href).searchParams.get("document")).toBe(paper);
  const pdfUrl = location.href;
  expect(ui.container.querySelector("[data-test-pdf]")?.getAttribute("data-test-pdf")).toBe(paper);
  expect(link("PDF").getAttribute("aria-current")).toBe("page");
  expect(connect).toHaveBeenCalledExactlyOnceWith(projectId);
  expect(api.compile).not.toHaveBeenCalled();

  await choose("HTML");
  expect([new URL(location.href).searchParams.get("layout"), location.hash]).toEqual(["small", "#reader"]);
  expect(link("HTML").getAttribute("aria-current")).toBe("page");
  expect(ui.container.querySelector("[data-test-pdf]")).toBeNull();
  expect(disconnect).toHaveBeenCalledTimes(1);
  expect(new URL(Stream.instances[0].url, location.origin).searchParams.get("document")).toBe(paper);
  await rebuild();
  expect(api.buildWebsite).toHaveBeenCalledExactlyOnceWith(projectId, paper);
  expect(ui.container.textContent).toContain("HTML build failed");

  await act(async () => {
    history.replaceState(null, "", pdfUrl);
    window.dispatchEvent(new PopStateEvent("popstate"));
    await vi.dynamicImportSettled();
  });
  expect(link("PDF").getAttribute("aria-current")).toBe("page");
  expect(Stream.instances[0].close).toHaveBeenCalledOnce();
  expect(api.compile).not.toHaveBeenCalled();
  await rebuild();
  expect(api.compile).toHaveBeenCalledExactlyOnceWith(projectId, false, paper);
  expect(ui.container.textContent).toContain("PDF build failed");
  expect(api.open).toHaveBeenCalledOnce();
  expect(get().previewFormat).toBe("pdf");
});

it("reuses the build on PDF re-entry, and skips an entry superseded while reading membership", async () => {
  vi.mocked(api.open).mockResolvedValue({ ...lists, autocompile: true });
  vi.mocked(api.documents).mockResolvedValue({ ...lists, autocompile: true });
  await renderReader(`/?page=${projectId}&document=${encodeURIComponent(paper)}`);
  expect(api.compile).toHaveBeenCalledExactlyOnceWith(projectId, false, paper, "page");
  await choose("HTML");
  let resolve!: (next: typeof lists & { autocompile: boolean }) => void;
  vi.mocked(api.documents).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  await choose("PDF");
  await choose("HTML");
  await act(async () => { resolve({ ...lists, autocompile: true }); });
  expect(api.compile).toHaveBeenCalledOnce();
  await choose("PDF");
  await choose("PDF");
  expect(api.compile).toHaveBeenCalledTimes(2);
  expect(api.compile).toHaveBeenLastCalledWith(projectId, false, paper, "open");
});

it("keeps the other format's bookmark and delivers a subsequent command at the same source line", async () => {
  let intent = { document: paper, path: paper, line: 32, column: 0 };
  vi.spyOn(follow, "useReaderFollow").mockImplementation(() => ({
    status: "connected", intent, enabled: true, connected: true, canFindAnother: true,
    toggle: vi.fn(), findAnother: vi.fn(), reverse: vi.fn(), buildPhase: vi.fn(),
  }));
  await renderReader(`/?page=${projectId}&document=${encodeURIComponent(paper)}&format=html`);
  await choose("PDF");
  expect(ui.container.querySelector("[data-test-pdf]")?.getAttribute("data-test-line")).toBeNull();
  intent = { ...intent };
  await act(async () => { set({ projectName: "New editor command" }); });
  expect(ui.container.querySelector("[data-test-pdf]")?.getAttribute("data-test-line")).toBe("32");
});

it("honours the other window's current automatic-build setting when returning to the PDF", async () => {
  vi.mocked(api.open).mockResolvedValue({ ...lists, autocompile: true });
  await renderReader(`/?page=${projectId}&document=${encodeURIComponent(paper)}&format=html`);
  await choose("PDF");
  expect(ui.container.querySelector("[data-test-pdf]")).toBeTruthy();
  expect(api.compile).not.toHaveBeenCalled();
  await choose("HTML");
  vi.mocked(api.documents).mockResolvedValue({ ...lists, autocompile: true });
  await choose("PDF");
  expect(api.compile).toHaveBeenCalledExactlyOnceWith(projectId, false, paper, "open");
  await choose("HTML");
  vi.mocked(api.documents).mockRejectedValueOnce(new Error("Offline"));
  await choose("PDF");
  expect(ui.container.querySelector("[data-test-pdf]")).toBeTruthy();
  expect(api.compile).toHaveBeenCalledOnce();
});

it("offers explicit PDF registration for a candidate without ever previewing another paper", async () => {
  const unregistered = { ...lists, previews: ["main.tex"], visible: "main.tex" };
  vi.mocked(api.open).mockResolvedValue({ ...unregistered, autocompile: true });
  vi.mocked(api.documents).mockResolvedValue({ ...unregistered, autocompile: true });
  const enable = vi.spyOn(api, "addPreview").mockResolvedValue({ ...lists, document: paper });
  await renderReader(`/?page=${projectId}&document=${encodeURIComponent(paper)}&format=html`);
  await choose("PDF");
  await rebuild();
  expect(ui.container.querySelector("[data-test-pdf]")).toBeNull();
  expect(enable).not.toHaveBeenCalled();
  expect(api.compile).not.toHaveBeenCalled();
  await choose("HTML");
  await choose("PDF");
  const button = [...ui.container.querySelectorAll("button")].find(
    (b) => b.textContent === "启用 PDF 预览" || b.textContent === "Enable PDF preview",
  )!;
  await act(async () => { button.click(); await vi.dynamicImportSettled(); });
  expect(enable).toHaveBeenCalledExactlyOnceWith(projectId, paper);
  expect(ui.container.querySelector("[data-test-pdf]")?.getAttribute("data-test-pdf")).toBe(paper);
  expect(api.compile).not.toHaveBeenCalled();
});
