import { openWorkspace } from "../session";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import type { Locator, Page } from "@playwright/test";
import { expect, openProject, test } from "../fixtures";
import { landed } from "../typing";

test.use({ ownServer: true });

async function addRule(page: Page, rule: {
  name: string; prefix: string; suffix?: string; command?: string; shortcut?: string; ownLine?: boolean; preview?: boolean;
}) {
  await page.getByTestId("appearance").first().click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByTestId("settings-group-quick-input").click();
  await settings.getByRole("button", { name: "Add rule" }).click();
  await settings.getByRole("textbox", { name: "Name" }).fill(rule.name);
  await settings.getByRole("textbox", { name: "Prefix" }).fill(rule.prefix);
  if (rule.ownLine) await settings.getByRole("switch", { name: "Prefix on its own line" }).click();
  if (rule.suffix !== undefined) {
    await settings.getByRole("switch", { name: "Enable Suffix" }).click();
    await settings.getByRole("textbox", { name: "Suffix" }).fill(rule.suffix);
  }
  if (rule.command) await settings.getByRole("textbox", { name: "Command" }).fill(rule.command);
  if (rule.shortcut) {
    await settings.getByRole("button", { name: "Record shortcut" }).click();
    await page.keyboard.press(rule.shortcut);
  }
  if (rule.preview) await settings.getByRole("switch", { name: "Show in preview context menu" }).click();
  await settings.getByRole("button", { name: "Save", exact: true }).click();
  await expect(settings.getByTestId("quick-input-form")).toHaveCount(0);
  await settings.getByRole("button", { name: "Done" }).click();
}

const content = (page: Page) => page.locator(".cm-content:visible");
const previewFormat = (page: Page, format: "PDF" | "HTML") =>
  page.getByRole("group", { name: "Preview format" }).getByRole("button", { name: format, exact: true });

async function openSource(page: Page, app: { base: string; token: string }, root: string, text: string) {
  await writeFile(join(root, "main.tex"), text);
  await openWorkspace(page, app);
  await openProject(page, root);
  await expect(content(page)).toContainText("documentclass", { timeout: 30_000 });
}

async function undoPreviewEdit(page: Page) {
  // The preview edit updates the source before the next frame can give
  // it the keyboard. Check that focus arrives without a click before undo.
  await expect(content(page)).toBeFocused();
  await page.keyboard.press("Control+z");
}

async function wordPoints(locator: Locator, word: string) {
  await locator.scrollIntoViewIfNeeded();
  const points = await locator.evaluate((element, word) => {
    const doc = element.ownerDocument;
    const tree = doc.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = tree.nextNode(); node; node = tree.nextNode()) {
      const start = (node.textContent ?? "").indexOf(word);
      if (start < 0) continue;
      const at = element.getBoundingClientRect();
      const char = (index: number, weight: number) => {
        const range = doc.createRange();
        range.setStart(node, index);
        range.setEnd(node, index + 1);
        const box = range.getBoundingClientRect();
        return { x: box.left + box.width * weight - at.left, y: (box.top + box.bottom) / 2 - at.top };
      };
      return { start: char(start, 0.15), end: char(start + word.length - 1, 0.85) };
    }
    return null;
  }, word);
  const box = await locator.boundingBox();
  if (!points || !box) throw new Error(`Could not locate the visible word ${word}`);
  const viewport = (point: { x: number; y: number }) => ({ x: box.x + point.x, y: box.y + point.y });
  return { start: viewport(points.start), end: viewport(points.end) };
}

async function dragWord(page: Page, locator: Locator, word: string, inFrame = false) {
  const { start, end } = await wordPoints(locator, word);
  if (inFrame) {
    // Drive Chromium's text selection directly. Playwright's drag-and-drop
    // interception can wait indefinitely for an event from the iframe.
    const cdp = await page.context().newCDPSession(page);
    try {
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", ...start });
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", ...start, button: "left", buttons: 1, clickCount: 1 });
      for (let step = 1; step <= 10; step++) {
        const x = start.x + (end.x - start.x) * step / 10;
        const y = start.y + (end.y - start.y) * step / 10;
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y, button: "left", buttons: 1 });
      }
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", ...end, button: "left", buttons: 0, clickCount: 1 });
    } finally { await cdp.detach(); }
  } else {
    await page.mouse.move(start.x, start.y);
    await page.mouse.down();
    await page.mouse.move(end.x, end.y, { steps: 10 });
    await page.mouse.up();
  }
  await expect.poll(() => locator.evaluate((element) => element.ownerDocument.getSelection()?.toString())).toBe(word);
  await page.mouse.click((start.x + end.x) / 2, start.y, { button: "right" });
}

const fixture = (body: string) => ["\\documentclass{article}", "\\begin{document}", "", body, "", "\\end{document}", ""].join("\n");

for (const format of ["PDF", "HTML"] as const) {
  test(`${format} maps a second insertion from the same unchanged preview`, async ({ app, project, page }) => {
    test.setTimeout(150_000);
    const line = "Precision token wraps reliably.";
    await openSource(page, app, project.root, fixture(line));
    await addRule(page, { name: "Mark substring", prefix: "[begin]", suffix: "[end]", preview: true });

    let rendered: Locator;
    if (format === "PDF") {
      rendered = page.locator(".nx-page .nx-text-layer span", { hasText: line }).first();
      await expect(rendered).toBeVisible({ timeout: 45_000 });
      await page.getByTestId("appearance").first().click();
      const sheet = page.getByRole("dialog", { name: "Settings" });
      await sheet.getByTestId("settings-group-project").click();
      const auto = sheet.getByRole("switch", { name: "Compile as you type" });
      await expect(auto).toHaveAttribute("aria-checked", "true");
      await auto.click();
      await expect(auto).toHaveAttribute("aria-checked", "false");
      await sheet.getByRole("button", { name: "Done" }).click();
    } else {
      await previewFormat(page, "HTML").click();
      rendered = page.frameLocator('[data-testid="html-document"]').locator("p", { hasText: line });
      await expect(rendered).toBeVisible({ timeout: 60_000 });
    }

    const mark = async () => {
      await dragWord(page, rendered, "oke", format === "HTML");
      await page.getByRole("menuitem", { name: "Mark substring" }).click();
    };
    await mark();
    await expect(content(page)).toContainText("Precision t[begin]oke[end]n wraps reliably.");
    await content(page).press("Control+Home");
    await page.keyboard.type("% Shift the source down.\n");
    await mark();
    await expect(content(page)).toContainText("Precision t[begin][begin]oke[end][end]n wraps reliably.");
    await undoPreviewEdit(page);
    await expect(content(page)).toContainText("Precision t[begin]oke[end]n wraps reliably.");
    await expect(content(page)).toContainText("% Shift the source down.");
  });
}

test("the source expands a shortcut and both kinds of completion in one undo step", async ({ app, project, page }) => {
  await openSource(page, app, project.root, fixture("Alpha target continues here."));
  await addRule(page, { name: "Fix line", prefix: "% @FIX: ", ownLine: true, command: "\\cf", shortcut: "Control+Alt+Shift+Y" });
  await addRule(page, { name: "Exact note", prefix: "% NOTE: ", suffix: "", ownLine: true, command: "%fix" });

  const line = content(page).locator(".cm-line", { hasText: "Alpha target" });
  await line.click();
  await page.keyboard.press("Control+Alt+Shift+Y");
  await expect(content(page)).toContainText("% @FIX: ");
  await expect(content(page).locator(".cm-activeLine")).toHaveText("% @FIX: ");
  await landed(app, project, "% @FIX: \nAlpha target");
  await page.keyboard.press("Control+z");
  await expect(content(page)).not.toContainText("% @FIX:");

  await line.click();
  await page.keyboard.press("End");
  await page.keyboard.type(" \\c");
  await expect(page.getByRole("option").filter({ hasText: "Fix line" })).toBeVisible();
  await expect(page.getByRole("option").filter({ hasText: /\\cite/ }).first()).toBeVisible();
  await page.getByRole("option").filter({ hasText: "Fix line" }).click();
  await expect(content(page)).toContainText("% @FIX:");
  await expect(line).toHaveText("Alpha target continues here.");
  await page.keyboard.press("Control+z");
  await expect(content(page)).not.toContainText("% @FIX:");
  await expect(content(page)).toContainText("here. \\c");

  await line.click();
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.type("%fi");
  await page.getByRole("option").filter({ hasText: "Exact note" }).click();
  await expect(content(page).locator(".cm-activeLine")).toHaveText("% NOTE: ");
  await expect(content(page).locator(".cm-line", { hasText: "lpha target continues" })).toBeVisible();
});

test("PDF inserts at the typed page caret or drag selection and rejects a superseded request", async ({ app, project, page }) => {
  test.setTimeout(150_000);
  const line = "Precision token wraps reliably.";
  await openSource(page, app, project.root, fixture(line));
  await addRule(page, { name: "Wrap selection", prefix: "[", suffix: "]", preview: true });
  await addRule(page, { name: "Point mark", prefix: "@", suffix: "", preview: true });
  const span = page.locator(".nx-page .nx-text-layer span", { hasText: "Precision token" }).first();
  await expect(span).toBeVisible({ timeout: 45_000 });
  const point = (await wordPoints(span, "token")).start;
  await page.mouse.click(point.x, point.y, { button: "right" });
  await page.getByRole("menuitem", { name: "Point mark" }).click();
  await expect(content(page)).toContainText("Precision @token wraps reliably.");
  await undoPreviewEdit(page);
  await expect(content(page)).toContainText(line);

  await dragWord(page, span, "token");
  await expect(page.getByRole("menuitem", { name: "Copy", exact: true })).toBeVisible();
  await page.getByRole("menuitem", { name: "Wrap selection" }).click();
  await expect(content(page)).toContainText("Precision [token] wraps reliably.");
  await undoPreviewEdit(page);
  await expect(content(page)).toContainText(line);

  let release!: () => void;
  const hold = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/synctex/inverse?*", async (route) => {
    if (new URL(route.request().url()).searchParams.has("pdf_etag")) await hold;
    await route.continue();
  });
  try {
    const at = (await wordPoints(span, "token")).start;
    await page.mouse.click(at.x, at.y, { button: "right" });
    const inverse = page.waitForRequest((request) => new URL(request.url()).searchParams.has("pdf_etag"));
    await page.getByRole("menuitem", { name: "Point mark" }).click();
    await inverse;
    await previewFormat(page, "HTML").click();
  } finally { release(); }
  await expect(page.frameLocator('[data-testid="html-document"]').locator("p", { hasText: line })).toBeVisible({ timeout: 60_000 });
  await expect(content(page)).toContainText(line);
});

test("HTML right-click uses the displayed chapter with Sync with source off", async ({ app, project, page }) => {
  test.setTimeout(150_000);
  const chapters = { left: "Alpine token remains intact.", right: "River token wraps reliably." };
  for (const [dir, text] of Object.entries(chapters)) {
    await mkdir(join(project.root, dir), { recursive: true });
    await writeFile(join(project.root, dir, "results.tex"), `${text}\n`);
  }
  await openSource(page, app, project.root, fixture("\\input{left/results}\n\n\\input{right/results}"));
  await addRule(page, { name: "Wrap excerpt", prefix: "<", suffix: ">", preview: true });
  await addRule(page, { name: "HTML point", prefix: "% @FIX: ", suffix: "", ownLine: true, preview: true });
  await previewFormat(page, "HTML").click();
  const sync = page.getByRole("button", { name: "Sync with source" });
  await sync.click();
  await expect(sync).toHaveAttribute("aria-pressed", "false");
  const paragraph = page.frameLocator('[data-testid="html-document"]').locator("p", { hasText: chapters.right });
  await expect(paragraph).toBeVisible({ timeout: 60_000 });

  await dragWord(page, paragraph, "token", true);
  await expect(page.getByRole("menuitem", { name: "Copy", exact: true })).toBeVisible();
  await page.getByRole("menuitem", { name: "Wrap excerpt" }).click();
  await expect(page.locator('[data-tab][data-path="right/results.tex"] button[aria-current="true"]')).toBeVisible();
  await expect(content(page)).toContainText("River <token> wraps reliably.");
  await undoPreviewEdit(page);
  await expect(content(page)).toContainText(chapters.right);

  const point = (await wordPoints(paragraph, "token")).start;
  await page.mouse.click(point.x, point.y, { button: "right" });
  await page.getByRole("menuitem", { name: "HTML point" }).click();
  await expect(content(page).locator(".cm-activeLine")).toHaveText("% @FIX: ");
  await expect(content(page).locator(".cm-line", { hasText: "token wraps reliably." })).toBeVisible();
});
