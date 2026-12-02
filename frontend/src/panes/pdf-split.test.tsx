import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import api, { ApiError, type PdfSplitManifest, type PdfSplitState } from "../api";
import * as chrome from "../chrome";
import { __receive, set } from "../store";
import { mount } from "../ui/mount";
import PdfSplitPanel from "./PdfSplitPanel";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const path = "论文/paper.tex";
const id = "project";
const candidate = { key: "here", file: "章.tex", line: 12, page: 13, shared: true,
  lastBodyPage: 13, title: "Appendix", evidence: "line" };
const manifest: PdfSplitManifest = {
  document: path, revision: 2, snapshotId: "snap-A", exportId: "exp-A", builtAt: 100,
  stale: false, totalPages: 15, fullUrl: "/snap-A/full.pdf", zipUrl: "/exp-A/all.zip",
  parts: [{ id: "p1", cutId: null, name: "正文.pdf", from: 1, to: 13, url: "/exp-A/p1.pdf" },
    { id: "p2", cutId: "appendix", name: "附录.pdf", from: 14, to: 15, url: "/exp-A/p2.pdf" }],
  body: { lastBodyPage: 13, total: 15, limit: 12, overBy: 1, basis: "boundary", candidates: [candidate] },
  issues: [],
};
let state: PdfSplitState;
let view: ReturnType<typeof mount> | undefined;
function button(text: string) {
  const found = [...document.querySelectorAll("button")].find((node) => node.textContent?.trim() === text);
  if (!found) throw new Error(`Missing button: ${text}`);
  return found;
}
async function click(text: string) { await act(async () => { button(text).click(); }); }
function field(label: string) {
  const input = [...document.querySelectorAll("label")].find((el) => el.textContent?.startsWith(label))?.querySelector("input,select");
  if (!input) throw new Error(`Missing field: ${label}`);
  return input as HTMLInputElement | HTMLSelectElement;
}
async function change(label: string, value: string) {
  const el = field(label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
  });
}
async function open() {
  view = mount(<PdfSplitPanel projectId={id} path={path} />);
  await act(async () => { document.querySelector<HTMLButtonElement>('[data-testid="pdf-split-toggle"]')!.click(); });
}
beforeEach(() => {
  state = { document: path, revision: 2, settings: { bodyLimit: 12,
    cuts: [{ id: "appendix", kind: "marker", marker: "\\appendix" }], names: {} }, latest: null, stale: false };
  set({ projectId: id, builds: {} });
  vi.spyOn(api, "pdfSplitSettings").mockImplementation(async () => state);
  vi.spyOn(api, "savePdfSplitSettings").mockImplementation(async (_, __, revision, settings) => {
    state = { ...state, revision: revision + 1, settings };
    return state;
  });
  vi.spyOn(api, "preparePdfSplit").mockImplementation(async () => {
    state = { ...state, latest: manifest };
    return manifest;
  });
});
afterEach(() => { view?.unmount(); view = undefined; vi.restoreAllMocks(); });

it("only reads on open, and saves per-cut Chinese names and a separate body limit without compiling", async () => {
  await open();
  expect(api.pdfSplitSettings).toHaveBeenCalledWith(id, path, expect.any(AbortSignal));
  await change("First PDF name", "正文.pdf");
  await change("New PDF name", "原始附录");
  await click("Add page cut");
  await change("After physical page", "3");
  await change("Body page limit", "10");
  await click("Save settings");
  expect(state.settings.cuts.map((c) => c.kind)).toEqual(["marker", "page"]);
  expect(state.settings.names).toEqual({ first: "正文.pdf", appendix: "原始附录" });
  expect(state.settings.bodyLimit).toBe(10);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
  expect(field("After physical page").value).toBe("3");
});

it("fetches the ZIP, all PDFs, and one PDF from the displayed version", async () => {
  state.latest = manifest;
  const download = vi.spyOn(chrome, "saveAttachment").mockResolvedValue(new Response());
  await open();
  expect(document.querySelector(".nx-split-over")?.textContent).toContain("13 / 12 pages, 1 over the limit");
  await click("Download ZIP");
  await click("Download all PDFs");
  await click("附录.pdf");
  expect(download.mock.calls.map(([url, name]) => [url, name])).toEqual([
    ["/exp-A/all.zip", "papers.zip"], ["/exp-A/p1.pdf", "正文.pdf"], ["/exp-A/p2.pdf", "附录.pdf"],
    ["/exp-A/p2.pdf", "附录.pdf"],
  ]);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it("resolves an occurrence, shared sheet and uncertain body on the pinned PDF", async () => {
  const another = { ...candidate, key: "other", line: 16, page: 14 };
  const uncertain: PdfSplitManifest = { ...manifest, parts: [], zipUrl: null,
    body: { ...manifest.body, basis: "ambiguous", overBy: null, lastBodyPage: null },
    issues: [{ cutId: "appendix", kind: "occurrence", message: "Choose a location.", candidates: [candidate, another] }] };
  const shared: PdfSplitManifest = { ...uncertain, exportId: "shared",
    issues: [{ cutId: "appendix", kind: "shared", message: "Choose which part includes this physical page.", candidates: [candidate] }] };
  const equal: PdfSplitManifest = { ...manifest, exportId: "fixed", body: { ...manifest.body,
    basis: "manual", lastBodyPage: 12, overBy: 0 } };
  state.latest = uncertain;
  vi.mocked(api.preparePdfSplit).mockImplementation(async (_, __, ___, ____ , choices) => {
    const result = choices?.sharedPages ? equal : shared;
    state = { ...state, latest: result };
    return result;
  });
  await open();
  await change("Source occurrence", "here");
  await change("Last physical page of the body", "12");
  await click("Apply to this PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, "snap-A",
    { occurrences: { appendix: "here" }, lastBodyPage: 12 }, expect.any(AbortSignal));
  expect(button("Preview page 13")).toBeDefined();
  await change("Include the shared page in", "previous");
  await click("Apply to this PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, "snap-A",
    { occurrences: { appendix: "here" }, sharedPages: { appendix: "previous" }, lastBodyPage: 12 }, expect.any(AbortSignal));
  expect(document.querySelector(".nx-split-over")).toBeNull();
  expect(document.querySelector(".nx-split-count")?.textContent).toContain("12 / 12");
  await click("Check current PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, undefined, undefined, expect.any(AbortSignal));
});

it("preserves edits on a remote revision change and ignores another document’s event", async () => {
  await open();
  await change("First PDF name", "草稿");
  vi.mocked(api.pdfSplitSettings).mockClear();
  await act(async () => { __receive({ type: "pdf_split_changed", document: "other.tex", revision: 4 }); });
  expect(api.pdfSplitSettings).not.toHaveBeenCalled();
  state = { ...state, revision: 3, settings: { ...state.settings, names: { first: "另一份" } } };
  await act(async () => { __receive({ type: "pdf_split_changed", document: path, revision: 3 }); });
  expect(field("First PDF name").value).toBe("草稿");
  expect(button("Save settings").disabled).toBe(true);
  await click("Use saved settings");
  expect(field("First PDF name").value).toBe("另一份");
  expect(api.savePdfSplitSettings).not.toHaveBeenCalled();
});

it("identifies a failed current build and uses the previous snapshot only on request", async () => {
  state.latest = manifest;
  vi.mocked(api.preparePdfSplit).mockRejectedValueOnce(new ApiError(422, "TeX failed on page one.", {
    code: "compile_failed", previousSnapshotId: "snap-A",
  }));
  await open();
  await click("Check current PDF");
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("TeX failed on page one.");
  await click("Use last successful PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, "snap-A", undefined, expect.any(AbortSignal));
});

it("prefers an encoded UTF-8 attachment and refuses unsafe or malformed filenames", () => {
  const name = chrome.attachmentName;
  expect(name("attachment; filename=paper.pdf; filename*=UTF-8''%E9%99%84%E5%BD%95.pdf", "x")).toBe("附录.pdf");
  expect(name("attachment; filename*=UTF-8''..%2Funsafe.pdf; filename=safe.pdf", "x")).toBe("safe.pdf");
  expect(name("attachment; filename*=UTF-8''%XX.pdf", "fallback.pdf")).toBe("fallback.pdf");
});
