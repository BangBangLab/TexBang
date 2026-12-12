import { openWorkspace } from "../session";
import { test, expect, openProject } from "../fixtures";
import type { Download, Page } from "@playwright/test";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { namesIn } from "../zip";
import { ROOT } from "../server";
import { spawnSync } from "node:child_process";

// A NextTex of its own: this spec reads a row of the projects screen, and a
// shared server holds every other test's projects and choices.
test.use({ ownServer: true });

/** Taking a copy of the whole project away, from inside it.
 *
 *  The writer reported the ZIP failing from inside an open project with
 *  the browser's "Check internet connection", while the same download
 *  from the project list worked.  Both screens ask the same route through
 *  the same anchor, so the difference is the open session: a store
 *  flushing the shared documents, a watcher, a build writing under
 *  `build/`.  This spec downloads with all three going and reads the
 *  archive back, from inside the project and from the list.
 */

async function zipOf(download: Download): Promise<Buffer> {
  expect(await download.failure()).toBeNull();
  const path = await download.path();
  return readFileSync(path!);
}

async function downloadFromInside(page: Page): Promise<Download> {
  // The drawer stays open across downloads; the bar's press would fold
  // it a second time.
  if (!(await page.getByTestId("download-panel").isVisible())) await page.getByTestId("bar-download").click();
  const waiting = page.waitForEvent("download");
  await page.getByTestId("download-zip").click();
  return waiting;
}

test("copies the title and expanded Markdown abstract of an unbuilt document", async ({ app, project, page }) => {
  test.setTimeout(150_000);
  test.skip(!existsSync(join(ROOT, ".omnitex/runtime/oxide/usr/bin/latexml_oxide")) &&
    spawnSync("latexml_oxide", ["--version"]).status === null, "Needs LaTeXML oxide");
  const source = String.raw`\documentclass{article}
\usepackage{amsmath,submission-macros}
\title{Results for \Method}
\begin{document}
\maketitle
\begin{abstract}
\Method{} uses $\Norm{x}$ with a change of $+\$1.67$.

An \emph{independent} result.
\[\Norm{y} = 2\]
\end{abstract}
\end{document}
`;
  writeFileSync(join(project.root, "supplement.tex"), source);
  writeFileSync(join(project.root, "submission-macros.sty"), String.raw`
\newcommand{\Method}{\textbf{Atlas}}
\newcommand{\Norm}[1]{\lVert #1\rVert}
`);
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await page.getByTestId("bar-download").click();
  const supplement = page.locator('[data-testid="download-row"][data-document="supplement.tex"]');
  const main = page.locator('[data-testid="download-row"][data-document="main.tex"]');
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText());
  await expect(supplement.getByTestId("download-pdf")).toBeDisabled();
  await supplement.getByTestId("copy-title").click();
  await expect(supplement.getByText("Title copied.")).toBeVisible({ timeout: 45_000 });
  expect(await clipboard()).toBe("Results for Atlas");

  await supplement.getByTestId("copy-abstract").click();
  await expect(supplement.getByText("Abstract copied.")).toBeVisible({ timeout: 45_000 });
  expect(await clipboard()).toBe(
    "**Atlas** uses $\\lVert x\\rVert$ with a change of $+\\$1.67$.\n\nAn *independent* result.\n\n$$\n\\lVert y\\rVert=2\n$$",
  );
  await expect(supplement.getByTestId("download-pdf")).toBeDisabled();
  await main.getByTestId("copy-title").click();
  await expect(main.getByText("Title copied.")).toBeVisible({ timeout: 45_000 });
  expect(await clipboard()).toBe("A Working Title");
});

test("checks standalone math before copying and offers manual copy when permission is denied", async ({ tab }) => {
  let reply = { text: "A formula with $\\AnUnexpandedMacro{x}$.", formulas: [{ tex: "\\AnUnexpandedMacro{x}", display: false }] };
  await tab.route("**/submission-text?*", (route) => route.fulfill({ json: reply }));
  await tab.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await tab.evaluate(() => navigator.clipboard.writeText("Original clipboard"));
  await tab.getByTestId("bar-download").click();
  const doc = tab.locator('[data-testid="download-row"][data-document="main.tex"]');
  await doc.getByTestId("copy-abstract").click();
  await expect(doc.getByText(/Could not render abstract formula 1/)).toContainText("AnUnexpandedMacro");
  expect(await tab.evaluate(() => navigator.clipboard.readText())).toBe("Original clipboard");

  reply = { text: "A *valid* result with $x^2$.", formulas: [{ tex: "x^2", display: false }] };
  await tab.evaluate(() => {
    const blocked = async () => { throw new DOMException("Clipboard blocked in this test", "NotAllowedError"); };
    Object.defineProperties(navigator.clipboard, {
      write: { value: blocked }, writeText: { value: blocked },
    });
    document.execCommand = () => false;
  });
  await doc.getByTestId("copy-abstract").click();
  const selectable = doc.getByRole("textbox", { name: "Abstract to copy" });
  await expect(selectable).toHaveValue(reply.text);
  await expect(selectable).toHaveAttribute("readonly", "");
  await selectable.focus();
  expect(await selectable.evaluate((element: HTMLTextAreaElement) => [element.selectionStart, element.selectionEnd]))
    .toEqual([0, reply.text.length]);
});

test("eight split columns fit the drawer and a long name stays in its single-line input", async ({ tab }) => {
  const prepares: string[] = [];
  tab.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname.endsWith("/pdf-split")) prepares.push(request.url());
  });
  if (!(await tab.getByTestId("download-panel").isVisible())) await tab.getByTestId("bar-download").click();
  const doc = tab.locator('[data-testid="download-row"][data-document="main.tex"]');
  const table = doc.getByTestId("pdf-split-table");
  const fits = () => table.evaluate((el) => {
    const grid = el as HTMLTableElement;
    const drawer = grid.closest<HTMLElement>('[data-testid="drawer"]')!;
    const right = Math.min(drawer.getBoundingClientRect().right, window.innerWidth);
    for (let box: HTMLElement | null = grid; box; box = box.parentElement) {
      if (box.scrollWidth > box.clientWidth + 1) return false;
      if (box === drawer) break;
    }
    return Array.from(grid.rows).every((row) => row.cells.length === 8 && Array.from(row.cells).every((cell) => {
      const rect = cell.getBoundingClientRect();
      return rect.width > 0 && rect.left >= drawer.getBoundingClientRect().left - 1 && rect.right <= right + 1;
    }));
  });
  await expect(table.locator("thead th")).toHaveText(["", "Type", "Split", "Name", "Check", "Cut", "", ""]);
  // A 240px drawer on a system with a 15px vertical scrollbar leaves 203px
  // for the table. Reproduce that usable width even with overlay scrollbars.
  const divider = tab.getByRole("separator", { name: "Resize the side drawer" });
  const grip = (await divider.boundingBox())!, usable = (await table.boundingBox())!.width;
  const x = grip.x + grip.width / 2, y = grip.y + grip.height / 2;
  await tab.mouse.move(x, y);
  await tab.mouse.down();
  await tab.mouse.move(x + 203 - usable, y, { steps: 6 });
  await tab.mouse.up();
  await expect.poll(async () => Math.abs((await table.boundingBox())!.width - 203)).toBeLessThan(2);
  const columns = await table.locator("thead th").evaluateAll((cells) => cells.map((cell) => cell.getBoundingClientRect().width));
  expect(columns[2]).toBeGreaterThan(24);
  expect(columns[4]).toBeLessThan(30);
  for (const width of columns.slice(5)) expect(width).toBeLessThan(23);
  const words = table.locator("thead th span, .nx-split-id, .nx-split-body-type");
  expect(await words.evaluateAll((labels) => labels.every((label) => {
    const text = document.createRange();
    text.selectNodeContents(label);
    const word = text.getBoundingClientRect(), cell = label.closest("td, th")!.getBoundingClientRect();
    return text.getClientRects().length === 1 && word.left >= cell.left - 1 && word.right <= cell.right + 1;
  }))).toBe(true);
  await doc.getByRole("button", { name: "Add Page Cut" }).click();
  await doc.getByRole("button", { name: "Add Source Marker" }).click();
  await doc.getByRole("button", { name: "References", exact: true }).click();
  const cut = table.locator("tbody tr").nth(2);
  const stable = await cut.getAttribute("data-rule-id");
  const name = cut.getByRole("textbox", { name: "Cut 2 name" });
  const fullName = "参考资料与实验数据的完整中文文件名_AdditionalMeasurementsAndResults.pdf";
  const geometry = () => name.evaluate((element) => {
    const input = element.getBoundingClientRect(), cell = element.closest("td")!, box = cell.getBoundingClientRect();
    return [input.x - box.x, input.y - box.y, input.width, input.height, cell.parentElement!.getBoundingClientRect().height];
  });
  const originalField = await name.elementHandle();
  const before = await geometry();
  await name.click();
  await name.fill(fullName);
  expect(await geometry()).toEqual(before);
  expect(await name.evaluate((input, original) => {
    const cell = input.closest("td")!, row = cell.parentElement as HTMLTableRowElement;
    const field = input.getBoundingClientRect(), bounds = cell.getBoundingClientRect();
    return input === original && input === document.activeElement && input instanceof HTMLInputElement && input.type === "text" &&
      cell.cellIndex === 3 && field.left >= bounds.left - 1 && field.right <= bounds.right + 1 &&
      row.querySelectorAll("textarea").length === 0 && Array.from(row.querySelectorAll("td button")).every((action) => {
        const rect = action.getBoundingClientRect();
        return action.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
      });
  }, originalField)).toBe(true);
  await name.press("Tab");
  await expect(cut.getByRole("textbox", { name: "Cut 2 check" })).toBeFocused();
  await expect(name).toHaveValue(fullName);
  await originalField.dispose();
  await expect.poll(fits).toBe(true);
  const handle = cut.getByRole("button", { name: "Move Cut 2" });
  await handle.press("Space");
  await handle.press("ArrowUp");
  await handle.press("Enter");
  await expect(table.locator("tbody tr").nth(1)).toHaveAttribute("data-rule-id", stable!);
  await expect(doc.getByRole("textbox", { name: "Cut 1 name" })).toHaveValue(fullName);
  await doc.getByRole("button", { name: "Save settings" }).click();
  await expect(doc.getByText("Settings saved.")).toBeVisible();
  expect(prepares).toEqual([]);

  const bar = tab.getByTestId("bar-download");
  await bar.click();
  await expect(tab.getByTestId("drawer")).toHaveCount(0);
  await tab.setViewportSize({ width: 320, height: 850 });
  await bar.click();
  await expect(doc.getByRole("textbox", { name: "Cut 1 name" })).toHaveValue(fullName);
  await expect.poll(fits).toBe(true);
  const remove = doc.getByRole("button", { name: "Delete Cut 1" });
  await remove.focus();
  await expect(remove).toBeFocused();
  await expect.poll(fits).toBe(true);
  expect(await tab.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
});

test("a checked document keeps its table and draft visible when another window saves", async ({ app, project, page, browser }) => {
  writeFileSync(join(project.root, "main.tex"), [
    "\\documentclass{article}", "\\begin{document}", "First body page.", "\\newpage",
    "Last body page.", "\\begin{thebibliography}{1}", "\\bibitem{sample} First reference.",
    "\\end{thebibliography}", "\\newpage", "\\appendix", "\\section{Supporting material}",
    "Appendix page.", "\\end{document}",
  ].join("\n"));
  const settings = {
    cuts: [{ id: "refs", kind: "references", enabled: false }, { id: "extra", kind: "appendix", enabled: true }],
    names: { first: "正文与参考资料_CombinedMeasurementsAndResults.pdf" }, checks: { first: "<=2", refs: "=1", extra: "=1" },
  };
  const endpoint = app.base + "/api/projects/" + project.id + "/pdf-split";
  const headers = { "x-nexttex-token": app.token };
  const saved = await page.request.put(endpoint + "/settings", { headers, data: { document: "main.tex", revision: 0, settings } });
  expect(saved.ok()).toBe(true);
  const built = await page.request.post(endpoint, { headers, data: { document: "main.tex", revision: (await saved.json()).revision } });
  expect(built.ok()).toBe(true);
  expect((await built.json()).rows.map((row: { pages: number }) => row.pages)).toEqual([2, 1, 1]);

  const open = async (window: Page) => {
    await openWorkspace(window, app);
    await openProject(window, project.root);
    await window.getByTestId("bar-download").click();
    return window.locator('[data-testid="download-row"][data-document="main.tex"]');
  };
  const first = await open(page);
  const reference = first.locator('tr[data-rule-id="refs"]');
  const merged = reference.getByText(settings.names.first, { exact: true });
  await expect(merged).toHaveAttribute("title", settings.names.first);
  const passed = reference.getByText("Passed", { exact: true });
  const summary = await passed.boundingBox(), file = await merged.boundingBox();
  expect(Math.abs(summary!.y + summary!.height / 2 - file!.y - file!.height / 2)).toBeLessThan(3);
  await expect(reference.getByRole("button", { name: "Download " + settings.names.first + " for Cut 1" })).toBeEnabled();

  const other = await browser.newContext();
  try {
    const second = await open(await other.newPage());
    const draft = second.getByRole("textbox", { name: "Body name" });
    const table = second.getByTestId("pdf-split-table");
    await expect(table.locator("tbody tr")).toHaveCount(3);
    await draft.fill("My unsaved draft");
    const width = (await table.boundingBox())!.width;
    expect(width).toBeGreaterThan(150);
    await first.getByRole("textbox", { name: "Body check" }).fill("=2");
    await first.getByRole("button", { name: "Save settings" }).click();
    await expect(second.getByText("Settings changed in another window.")).toBeVisible();
    await expect(draft).toBeVisible();
    await expect(draft).toBeFocused();
    expect((await table.boundingBox())!.width).toBeCloseTo(width, 0);
    await expect(draft).toHaveValue("My unsaved draft");
    await second.getByRole("button", { name: "Use saved settings" }).click();
    await expect(second.getByRole("textbox", { name: "Body check" })).toHaveValue("=2");
  } finally {
    await other.close();
  }
});

test("one touch on Save lands while a long single-line name is focused", async ({ app, browser, project }) => {
  const phone = await browser.newContext({ hasTouch: true, isMobile: true, viewport: { width: 320, height: 850 } });
  try {
    const page = await phone.newPage();
    await openWorkspace(page, app);
    await openProject(page, project.root);
    await page.getByTestId("bar-download").tap();
    const doc = page.locator('[data-testid="download-row"][data-document="main.tex"]');
    await doc.getByRole("button", { name: "Add Page Cut" }).tap();
    const name = doc.getByRole("textbox", { name: "Body name" });
    await name.fill("正文和参考文献的完整长名称".repeat(4) + ".pdf");
    const save = doc.getByRole("button", { name: "Save settings" });
    await save.scrollIntoViewIfNeeded();
    await expect(name).toBeFocused();
    await save.tap();
    await expect(doc.getByText("Settings saved.")).toBeVisible();

    // A touch-capable wide window can dock the drawer. Its resize grip
    // shares this edge with Delete, so test the outer edge of the target.
    await page.setViewportSize({ width: 1500, height: 850 });
    if (!(await doc.isVisible())) await page.getByTestId("bar-download").tap();
    const remove = doc.getByRole("button", { name: "Delete Cut 1" });
    await remove.scrollIntoViewIfNeeded();
    const edge = await remove.evaluate((button) => {
      const bounds = button.getBoundingClientRect();
      const x = bounds.right - 1, y = bounds.top + bounds.height / 2;
      return { x, y, belongs: button.contains(document.elementFromPoint(x, y)) };
    });
    expect(edge.belongs).toBe(true);
    await page.touchscreen.tap(edge.x, edge.y);
    await expect(remove).toHaveCount(0);
  } finally {
    await phone.close();
  }
});

test("the whole project downloads from inside it, while typing and building", async ({
  tab, app, project,
}) => {
  await expect(tab.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  // Typing, so the shared document is being flushed to disk every 120 ms
  // under the walk; and a rebuild, so `build/` is being written.
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+End");
  await tab.keyboard.type("\nA line typed while the copy is taken.\n");
  await tab.getByRole("button", { name: "Rebuild", exact: true }).click();

  const download = await downloadFromInside(tab);
  expect(download.suggestedFilename()).toMatch(/\.zip$/);
  const names = namesIn(await zipOf(download));
  expect(names).toContain("main.tex");
  expect(names).toContain("references.bib");
  expect(names.some((name) => name.startsWith("build/"))).toBe(false);
  expect(names.some((name) => name.includes(".nexttex"))).toBe(false);

  // And again at once, while the build from above may still be going.
  const second = await downloadFromInside(tab);
  expect(namesIn(await zipOf(second))).toContain("main.tex");
  void app;
  void project;
});

test("the whole project downloads from the project list", async ({ app, project, page }) => {
  // The shape the report contrasts with: the list, with the project not
  // open in this window.
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  const row = page.getByTestId("project-row").first();
  void project;
  await row.hover();
  const waiting = page.waitForEvent("download");
  await row.getByTestId("row-more").click();
  await page.getByRole("menuitem", { name: "Download as a zip" }).click();
  const download = await waiting;
  expect(namesIn(await zipOf(download))).toContain("main.tex");
});

test("a document's source is what it uses with its .bbl, comments stripped on request", async ({ tab }) => {
  await expect(tab.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  await tab.getByTestId("bar-download").click();
  const row = tab.locator('[data-testid="download-row"][data-document="main.tex"]');
  await expect(row).toHaveAttribute("data-built", "true", { timeout: 60_000 });
  const strip = tab.getByTestId("download-strip-comments");
  await strip.check();
  const waiting = tab.waitForEvent("download");
  await row.getByTestId("download-source").click();
  const download = await waiting;
  expect(download.suggestedFilename()).toBe("main-source.zip");
  const names = namesIn(await zipOf(download));
  expect(names).toContain("main.tex");
  expect(names).toContain("references.bib");
  expect(names.some((name) => name.startsWith("build/"))).toBe(false);
  // The choice is kept on this computer.
  await tab.reload();
  await expect(tab.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  if (!(await tab.getByTestId("download-panel").isVisible())) await tab.getByTestId("bar-download").click();
  await expect(tab.getByTestId("download-strip-comments")).toBeChecked();
});

test("split actions share the ZIP button surface and only the keyboard target has a focus ring", async ({ tab }) => {
  if (!(await tab.getByTestId("download-panel").isVisible())) await tab.getByTestId("bar-download").click();
  const doc = tab.locator('[data-testid="download-row"][data-document="main.tex"]');
  const zip = tab.getByTestId("download-zip");
  const add = doc.getByRole("button", { name: "Add Page Cut" });
  await add.click();
  await doc.getByRole("spinbutton", { name: "After physical page for Cut 1" }).fill("1");
  const actions = doc.locator(".nx-split-add button, .nx-split-toolbar button");
  await expect(actions).toHaveCount(6);
  const buttons = doc.locator(".nx-split-fields button");
  const outlined = () => buttons.evaluateAll((nodes) => nodes.filter((button) => {
    const css = getComputedStyle(button);
    return css.outlineStyle !== "none" && parseFloat(css.outlineWidth) > 0;
  }).map((button) => button.getAttribute("aria-label") || button.textContent));

  // The inset hairline is the normal surface, including on a mouse click.
  // A keyboard outline is an additional decoration on just its target.
  const surface = (button: Element) => {
    const css = getComputedStyle(button);
    return [css.backgroundColor, css.color, css.borderRadius, css.boxShadow];
  };
  await tab.mouse.move(1, 1);
  const resting = await zip.evaluate(surface);
  expect(resting[3]).toMatch(/inset/);
  for (const action of await actions.all()) {
    await expect(action).toBeEnabled();
    await expect.poll(() => action.evaluate(surface)).toEqual(resting);
  }
  await zip.hover();
  await zip.evaluate(el => Promise.all(el.getAnimations().map(animation => animation.finished)));
  const hover = await zip.evaluate(surface);
  expect(hover).not.toEqual(resting);
  await add.hover();
  await expect.poll(() => add.evaluate(surface)).toEqual(hover);

  await doc.getByRole("textbox", { name: "Body check" }).click();
  expect(await outlined()).toEqual([]);
  const cut = doc.getByRole("checkbox", { name: "Split PDF at Cut 1" });
  await cut.uncheck();
  expect(await outlined()).toEqual([]);
  await cut.check();

  let finish!: () => void;
  const waiting = new Promise<void>((resolve) => { finish = resolve; });
  await tab.route("**/pdf-split", async (route) => {
    await waiting;
    await route.fulfill({ status: 503, json: { detail: { message: "Test check interrupted" } } });
  });
  try {
    await doc.getByRole("button", { name: "Check current PDF" }).click();
    await expect(add).toBeDisabled();
    const busy = await actions.evaluateAll(nodes => nodes.map(node => ({
      disabled: node.matches(":disabled"), shadow: getComputedStyle(node).boxShadow,
    })));
    expect(busy).toEqual(Array(6).fill({ disabled: true, shadow: "none" }));
    expect(await outlined()).toEqual([]);
  } finally {
    finish();
  }
  await expect(doc.getByText("Test check interrupted")).toBeVisible();
  await expect(add).toBeEnabled();
  expect(await outlined()).toEqual([]);

  await add.focus();
  await tab.keyboard.press("Tab");
  await expect(doc.getByRole("button", { name: "Add Source Marker" })).toBeFocused();
  expect(await outlined()).toEqual(["Add Source Marker"]);
});
