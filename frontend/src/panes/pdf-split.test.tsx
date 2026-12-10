import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import api, { ApiError, type PdfSplitManifest, type PdfSplitState } from "../api";
import * as chrome from "../chrome";
import { applyLocale } from "../i18n";
import { __receive, set } from "../store";
import { mount } from "../ui/mount";
import PdfSplitPanel from "./PdfSplitPanel";
import { pageCheck } from "./pdf-split-rules";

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
  rows: [{ id: "first", from: 1, to: 13, pages: 13, check: "<=12", status: "fail", partId: "p1" },
    { id: "appendix", from: 13, to: 15, pages: 3, check: "", status: "off", partId: "p2" }],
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
  const input = [...document.querySelectorAll("input,select,textarea")].find((el) => el.getAttribute("aria-label") === label)
    ?? [...document.querySelectorAll("label")].find((el) => el.textContent?.startsWith(label))?.querySelector("input,select,textarea");
  if (!input) throw new Error(`Missing field: ${label}`);
  return input as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
}
async function change(label: string, value: string) {
  const el = field(label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
  });
}
async function clickLabel(label: string) {
  const el = Array.from(document.querySelectorAll<HTMLButtonElement>("button")).find((button) => button.ariaLabel === label);
  if (!el) throw new Error("Missing " + label);
  await act(async () => el.click());
}
function row(id: string) { return document.querySelector<HTMLTableRowElement>('[data-rule-id="' + id + '"]')!; }
async function key(el: HTMLElement, value: string) {
  await act(async () => { el.dispatchEvent(new KeyboardEvent("keydown", { key: value, bubbles: true, cancelable: true })); });
}
async function open() {
  await act(async () => { view = mount(<PdfSplitPanel projectId={id} path={path} />); });
}
beforeEach(() => {
  applyLocale("en");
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
afterEach(() => { view?.unmount(); view = undefined; applyLocale("zh-CN"); vi.restoreAllMocks(); });

it("only reads on open, and saves per-cut Chinese names and a separate body limit without compiling", async () => {
  await open();
  expect(api.pdfSplitSettings).toHaveBeenCalledWith(id, path, expect.any(AbortSignal));
  expect([...document.querySelectorAll("thead th")].map((cell) => cell.textContent)).toEqual(["", "Type", "Split", "Name", "Check", "Cut", "", ""]);
  expect(row("first").cells[2].textContent).toBe("");
  expect(row("first").cells[5].children.length).toBe(0);
  expect(field("Body check").value).toBe("<=12");
  await change("Body name", "正文.pdf");
  await change("Cut 1 name", "原始附录");
  await click("Add Page Cut");
  await change("After physical page for Cut 2", "3");
  await change("Body check", "<=10");
  await click("Save settings");
  expect(state.settings.cuts.map((c) => c.kind)).toEqual(["marker", "page"]);
  expect(state.settings.names).toEqual({ first: "正文.pdf", appendix: "原始附录" });
  expect(state.settings.checks).toEqual({ first: "<=10" });
  expect(state.settings.cuts.every((cut) => cut.enabled)).toBe(true);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
  expect(field("After physical page for Cut 2").value).toBe("3");
});

it("edits each long value in its original cell and keeps composition and focus through a rerender", async () => {
  await open();
  const rule = row("appendix");
  const type = field("Cut 1 type") as HTMLSelectElement;
  expect(Array.from(type.options, (option) => option.text)).toEqual(["Physical page", "References", "Appendix", "Custom source marker"]);
  expect(type.previousElementSibling?.textContent).toBe("TeX");
  expect(rule.cells).toHaveLength(8);
  expect(field("Split PDF at Cut 1").closest("td")).toBe(rule.cells[5]);
  expect(rule.cells[6].querySelector("button")?.getAttribute("aria-label")).toBe("Download PDF for Cut 1");
  expect(rule.cells[7].querySelector("button")?.getAttribute("aria-label")).toBe("Delete Cut 1");

  const fields = [
    { label: "Source marker for Cut 1", column: 2, value: "\\label{附录中使用的长标签}" },
    { label: "Cut 1 name", column: 3, value: "测量结果与误差分析 英文 supplementary figures.pdf" },
    { label: "Cut 1 check", column: 4, value: "> 2 & <= 12, 15 ~ 19" },
  ];
  for (const { label, column, value } of fields) {
    const original = field(label);
    expect(original).toBeInstanceOf(HTMLInputElement);
    expect((original as HTMLInputElement).type).toBe("text");
    await act(async () => original.focus());
    await change(label, value);
    expect(field(label)).toBe(original);
    expect(original.parentElement).toBe(rule.cells[column]);
    expect(rule.cells[column].children).toHaveLength(1);
    expect(document.activeElement).toBe(original);
    expect(original.value).toBe(value);
    const composing = new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true });
    await act(async () => { original.dispatchEvent(composing); });
    expect(composing.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(original);
    await key(original, "Enter");
    expect(document.activeElement).toBe(original);
  }
  await change("Cut 1 name", "附录\n补充.pdf");
  expect(field("Cut 1 name").value).toBe("附录补充.pdf");
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it("fetches the ZIP, all PDFs, and one PDF from the displayed version", async () => {
  state.latest = manifest;
  const download = vi.spyOn(chrome, "saveAttachment").mockResolvedValue(new Response());
  await open();
  expect(document.querySelector(".nx-split-over")?.textContent).toContain("13 pages · Failed");
  await click("Download ZIP");
  await click("Download all PDFs");
  await clickLabel("Download 附录.pdf for Cut 1");
  expect(download.mock.calls.map(([url, name]) => [url, name])).toEqual([
    ["/exp-A/all.zip", "papers.zip"], ["/exp-A/p1.pdf", "正文.pdf"], ["/exp-A/p2.pdf", "附录.pdf"],
    ["/exp-A/p2.pdf", "附录.pdf"],
  ]);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it.each(["mouse", "touch"])("saves the focused single-line field once from a %s click", async (pointer) => {
  await open();
  const name = field("Cut 1 name"), rule = row("appendix");
  await act(async () => name.focus());
  await change("Cut 1 name", "附录和补充实验数据");
  const save = button("Save settings");
  expect(rule.querySelector("textarea")).toBeNull();
  await act(async () => {
    save.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    if (pointer === "touch") save.dispatchEvent(new Event("pointerup", { bubbles: true }));
    save.focus();
  });
  await act(async () => {
    if (pointer === "mouse") save.dispatchEvent(new Event("pointerup", { bubbles: true }));
    save.click();
  });
  expect(state.settings.names.appendix).toBe("附录和补充实验数据");
  expect(api.savePdfSplitSettings).toHaveBeenCalledTimes(1);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it("resolves occurrences and shared sheets on the pinned PDF; both logical checks include the shared page", async () => {
  const another = { ...candidate, key: "other", line: 16, page: 14 };
  const uncertain: PdfSplitManifest = { ...manifest, parts: [], zipUrl: null,
    body: { ...manifest.body, basis: "ambiguous", overBy: null, lastBodyPage: null },
    issues: [{ cutId: "appendix", kind: "occurrence", message: "Choose a location.", candidates: [candidate, another] }] };
  const shared: PdfSplitManifest = { ...uncertain, exportId: "shared",
    issues: [{ cutId: "appendix", kind: "shared", message: "Choose which part includes this physical page.", candidates: [candidate] }] };
  const equal: PdfSplitManifest = { ...manifest, exportId: "fixed", body: { ...manifest.body,
    basis: "manual", lastBodyPage: 12, overBy: 0 }, rows: [
      { ...manifest.rows![0], pages: 12, to: 12, status: "pass" }, ...manifest.rows!.slice(1),
    ] };
  state.latest = uncertain;
  vi.mocked(api.preparePdfSplit).mockImplementation(async (_, __, ___, ____ , choices) => {
    const result = choices?.sharedPages ? equal : shared;
    state = { ...state, latest: result };
    return result;
  });
  await open();
  await change("Source occurrence", "here");
  await click("Apply to this PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, "snap-A",
    { occurrences: { appendix: "here" } }, expect.any(AbortSignal));
  expect(button("Preview page 13")).toBeDefined();
  await change("Include the shared page in", "previous");
  await click("Apply to this PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, "snap-A",
    { sharedPages: { appendix: "previous" } }, expect.any(AbortSignal));
  expect(document.querySelector(".nx-split-over")).toBeNull();
  expect(row("first").textContent).toContain("12 pages · Passed");
  expect(row("appendix").textContent).toContain("pp. 13–15");
  await click("Check current PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, undefined, undefined, expect.any(AbortSignal));
});

it("preserves edits on a remote revision change and ignores another document’s event", async () => {
  await open();
  await change("Body name", "草稿");
  vi.mocked(api.pdfSplitSettings).mockClear();
  await act(async () => { __receive({ type: "pdf_split_changed", document: "other.tex", revision: 4 }); });
  expect(api.pdfSplitSettings).not.toHaveBeenCalled();
  state = { ...state, revision: 3, settings: { ...state.settings, names: { first: "另一份" } } };
  await act(async () => { __receive({ type: "pdf_split_changed", document: path, revision: 3 }); });
  expect(field("Body name").value).toBe("草稿");
  expect(button("Save settings").disabled).toBe(true);
  await click("Use saved settings");
  expect(field("Body name").value).toBe("另一份");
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

it("checks exact counts, ranges, and AND before OR, including while a row's count is pending", () => {
  for (const expr of ["12", "=12", "<13", ">=12&<=12", " 9 ~ 12 ", "1,>10&<=12"]) {
    expect(pageCheck(expr, 12)).toBe("pass");
  }
  for (const expr of ["<12", "13", "1, >12 & <20", "0~11"]) expect(pageCheck(expr, 12)).toBe("fail");
  for (const expr of [">=-2", "2~1", "1.5", "=<1", "1,", "12,invalid", "1&&2", "1234567890", "(1)"]) {
    expect(pageCheck(expr, null)).toBe("invalid");
  }
  expect(pageCheck("<= 0", null)).toBe("unknown");
  expect(pageCheck(" ", null)).toBe("off");
});

it("moves all settings with their stable cut, preserves cancellation, and deletes only the selected row", async () => {
  await open();
  await click("Add Source Marker");
  await click("References");
  const id2 = document.querySelectorAll<HTMLTableRowElement>("tbody tr")[2].dataset.ruleId!;
  await change("Cut 2 name", "文献");
  await change("Cut 2 check", "1~3");
  await act(async () => (field("Split PDF at Cut 2") as HTMLInputElement).click());
  const handle = row(id2).querySelector("button")!;
  await key(handle, " "); await key(handle, "ArrowUp"); await key(handle, "Escape");
  expect(handle.textContent).toContain("Cut2");
  await key(handle, " "); await key(handle, "ArrowUp"); await key(handle, "Enter");
  expect(row(id2).querySelector("th")!.textContent).toContain("Cut1");
  expect(field("Cut 1 type").value).toBe("references");
  expect(field("Cut 1 name").value).toBe("文献");
  expect(field("Cut 1 check").value).toBe("1~3");
  expect((field("Split PDF at Cut 1") as HTMLInputElement).checked).toBe(false);
  await click("Save settings");
  expect(state.settings.cuts.map((cut) => cut.id)).toEqual([id2, "appendix"]);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
  await clickLabel("Delete Cut 1");
  await click("Save settings");
  expect(state.settings.cuts.map((cut) => cut.id)).toEqual(["appendix"]);
  expect(state.settings.names[id2]).toBeUndefined();
  expect(state.settings.checks?.[id2]).toBeUndefined();
});

it("downloads the true containing file of an unchecked row and keeps unrelated outputs available", async () => {
  state.settings = { ...state.settings, cuts: [
    { id: "refs", kind: "references", enabled: false }, ...state.settings.cuts,
    { id: "unused", kind: "marker", marker: "\\noSuchMark", enabled: false },
  ] };
  state.latest = { ...manifest, rows: [...manifest.rows!, {
    id: "refs", from: 10, to: 13, pages: 4, check: "", status: "off", partId: "p1",
  }, { id: "unused", from: null, to: null, pages: null, check: "<3", status: "unknown", partId: null }],
  issues: [{ cutId: "unused", kind: "unresolved", message: "Unknown marker.", blocking: false, candidates: [] }] };
  const download = vi.spyOn(chrome, "saveAttachment").mockResolvedValue(new Response());
  await open();
  const summary = row("refs").querySelector(".nx-split-summary")!;
  expect(summary.textContent).toContain("4 pages");
  expect(summary.textContent).toContain("Merged into 正文.pdf");
  expect(summary.querySelector(".nx-split-merged-name")?.getAttribute("title")).toBe("正文.pdf");
  expect(row("unused").textContent).toContain("Pending confirmation");
  await clickLabel("Download 正文.pdf for Cut 1");
  await click("Download all PDFs");
  expect(download.mock.calls.map(([url]) => url)).toEqual(["/exp-A/p1.pdf", "/exp-A/p1.pdf", "/exp-A/p2.pdf"]);
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it("updates a typed check immediately and remeasures only its existing snapshot when saving", async () => {
  state.latest = manifest;
  await open();
  await change("Body check", "1~3, >9 & <=13");
  expect(row("first").textContent).toContain("13 pages · Passed");
  expect(row("first").querySelector(".nx-split-pass")?.textContent).toBe("Passed");
  expect(row("first").querySelector(".nx-split-over")).toBeNull();
  await change("Body check", "<=");
  expect(field("Body check").getAttribute("aria-invalid")).toBe("true");
  expect(row("first").textContent).toContain("Invalid check");
  expect(row("first").querySelector(".nx-split-pass")).toBeNull();
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
  await click("Save settings");
  expect(api.preparePdfSplit).toHaveBeenCalledWith(id, path, 3, "snap-A", undefined, expect.any(AbortSignal));
});

it("confirms an ambiguous body on its displayed sheet when there is no effective cut", async () => {
  state.settings = { ...state.settings, cuts: [{ id: "off", kind: "page", after: 0, enabled: true }] };
  state.latest = { ...manifest, body: { ...manifest.body, basis: "ambiguous", lastBodyPage: null, overBy: null },
    rows: [{ ...manifest.rows![0], pages: null, from: null, to: null, status: "unknown" }] };
  await open();
  await change("Last physical page of the body", "12");
  await click("Apply to this PDF");
  expect(api.preparePdfSplit).toHaveBeenLastCalledWith(id, path, 2, "snap-A", { lastBodyPage: 12 }, expect.any(AbortSignal));
});

it("upgrades historical exports on explicit action without compiling or guessing the stored row ranges", async () => {
  state.latest = { ...manifest, rows: undefined };
  await open();
  expect(document.body.textContent).toContain("check to measure each row");
  expect(row("first").textContent).not.toContain("Failed");
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
  await click("Check current PDF");
  expect(api.preparePdfSplit).toHaveBeenCalledWith(id, path, 2, "snap-A", undefined, expect.any(AbortSignal));
  expect(row("first").textContent).toContain("pp. 1–13");
});

it("opens multiple document tables with only settings reads", async () => {
  vi.mocked(api.pdfSplitSettings).mockImplementation(async (_, document) => ({ ...state, document }));
  await act(async () => { view = mount(<>
    <PdfSplitPanel projectId={id} path={path} /><PdfSplitPanel projectId={id} path="second.tex" />
  </>); });
  expect(document.querySelectorAll("[data-testid=pdf-split-table]")).toHaveLength(2);
  expect(api.pdfSplitSettings).toHaveBeenCalledTimes(2);
  expect(api.savePdfSplitSettings).not.toHaveBeenCalled();
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it("marks the exact row and field named by the server while preserving the draft", async () => {
  vi.mocked(api.savePdfSplitSettings).mockRejectedValueOnce(new ApiError(422, "Use a filename without folders.", {
    code: "invalid_name", cutId: "appendix", field: "name",
  }));
  await open();
  await change("Cut 1 name", "bad/path");
  await click("Save settings");
  expect(field("Cut 1 name").value).toBe("bad/path");
  expect(field("Cut 1 name").getAttribute("aria-invalid")).toBe("true");
  const feedback = document.getElementById(field("Cut 1 name").getAttribute("aria-describedby")!)!;
  expect(feedback.closest("tr")).toBe(row("appendix"));
  expect(feedback.querySelector('[role="alert"]')?.textContent).toBe("Use a filename without folders.");
  expect(api.preparePdfSplit).not.toHaveBeenCalled();
});

it("renders Simplified Chinese headers, controls, and status in zh-CN locale", async () => {
  applyLocale("zh-CN");
  state.latest = manifest;
  await open();
  expect([...document.querySelectorAll("thead th")].map((cell) => cell.textContent)).toEqual(["", "类型", "位置", "名称", "检查", "拆", "", ""]);
  expect(button("保存设置")).toBeDefined();
  expect(button("检查当前 PDF")).toBeDefined();
  expect(row("first").textContent).toContain("第 1–13 页");
  expect(row("first").textContent).toContain("13 页 · 未通过");
});
