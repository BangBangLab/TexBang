import { openWorkspace } from "../session";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { test, expect, openProject } from "../fixtures";

/** The typeset page in a window of its own, for a second monitor.
 *
 *  Opened from the preview tab's menu.  What only a browser can say is
 *  that the new window holds the page and nothing else, that it opens on
 *  the document that was asked for, and that a build in the first window
 *  reaches it: the two are on the same event stream, and the page count
 *  in the second changes when the first grows the document.
 */

// Start both windows on a known pair of pages. The starter paper needs
// extra fonts, scientific packages and Biber outside the smoke install.
test.beforeEach(async ({ project }) => {
  await writeFile(join(project.root, "main.tex"), [
    "\\documentclass{article}", "\\begin{document}", "Early scroll.",
    "\\clearpage", "Second sheet.", "\\end{document}",
  ].join("\n"));
});

test("the page opens in its own window and follows the build in the first", async ({
  project, tab, context,
}) => {
  await expect(tab.locator(".cm-editor")).toBeVisible({ timeout: 45_000 });
  // A built page first, so both windows have something to count.
  await expect(tab.getByTestId("page-number")).toBeVisible({ timeout: 60_000 });
  await expect(tab.locator("text=/of \\d+/").first()).toBeVisible();

  const opening = context.waitForEvent("page");
  await tab.locator('[data-preview-tab][data-path="main.tex"]').click({ button: "right" });
  await tab.getByRole("menuitem", { name: "Open in its own window" }).click();
  const page = await opening;
  await page.waitForLoadState();
  expect(new URL(page.url()).searchParams.get("page")).toBe(project.id);

  // The page, and nothing else: no editor, no rail, no agent.
  await expect(page.getByTestId("page-window")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("page-window-document")).toHaveText("main.tex");
  await expect(page.locator(".cm-editor")).toHaveCount(0);
  await expect(page.locator('[role="tree"]')).toHaveCount(0);
  await expect(page.getByTestId("page-number")).toBeVisible({ timeout: 60_000 });
  const count = page.locator("text=/of \\d+/").first();
  await expect(count).toHaveText("of 2");

  // Grow the document in the first window; the second redraws.
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+End");
  // Before \end{document}, where pages can still grow.
  await tab.locator(".cm-line", { hasText: "\\end{document}" }).last().click();
  await tab.keyboard.press("Home");
  await tab.keyboard.type("\\clearpage\nA page of its own.\n\\clearpage\nAnd another.\n");
  await expect(count).toHaveText("of 4", { timeout: 60_000 });
  await page.close();
});

test("a reader can leave a scrollable PDF before its first canvas finishes painting", async ({
  app, project, page,
}) => {
  await openWorkspace(page, app);
  // Leave at the first layout, while PDF.js is still painting. Waiting for
  // a text span or a finished canvas misses this part of a format switch.
  await page.addInitScript(() => {
    const observer = new MutationObserver(() => {
      const layer = document.querySelector('[data-testid="pdf-sheet"] .nx-page-layer[data-incoming]');
      const viewport = layer?.closest<HTMLElement>(".overflow-auto");
      const html = document.querySelector<HTMLAnchorElement>('nav a[href*="format=html"]');
      if (!viewport || !html || viewport.scrollHeight < viewport.clientHeight + 620) return;
      observer.disconnect();
      viewport.scrollTop = 620;
      html.click();
    });
    observer.observe(document, { childList: true, subtree: true });
  });
  await page.goto(`${app.base}/?page=${project.id}&document=main.tex`);
  await expect(page.getByRole("link", { name: "HTML", exact: true }))
    .toHaveAttribute("aria-current", "page", { timeout: 45_000 });
  await page.goBack();
  await expect(page.locator(".nx-text-layer").first()).toContainText("Early scroll.");
  await expect.poll(() => page.getByTestId("pdf-sheet").evaluate((sheet) =>
    sheet.closest<HTMLElement>(".overflow-auto")!.scrollTop,
  )).toBe(620);
});

test("a standalone reader switches format in place and keeps its chosen main document through history", async ({
  app, project, page, context,
}) => {
  test.setTimeout(120_000);
  const path = "chapters/研究 notes.tex";
  const marker = "ObservatoryEvidence";
  await mkdir(join(project.root, "chapters"), { recursive: true });
  await writeFile(join(project.root, path), [
    "\\documentclass{article}", "\\begin{document}", marker,
    "\\clearpage", "Second sheet.", "\\clearpage", "Last sheet.", "\\end{document}",
  ].join("\n"));
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await page.getByTestId("add-preview").click();
  await page.getByRole("menuitem", { name: path, exact: true }).click();
  await expect(page.locator(".nx-text-layer").first()).toContainText(marker, { timeout: 45_000 });
  const opening = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open PDF in a new tab" }).click();
  const reader = await opening;
  const pagesBefore = context.pages().length;
  const formats = reader.getByRole("navigation", { name: "Preview format" });
  const pdf = formats.getByRole("link", { name: "PDF", exact: true });
  const html = formats.getByRole("link", { name: "HTML", exact: true });
  await expect(pdf).toHaveAttribute("aria-current", "page");
  await expect(reader.getByTestId("page-window-document")).toHaveText(path);
  await expect(reader.locator(".nx-text-layer").first()).toContainText(marker, { timeout: 45_000 });

  await pdf.focus();
  await reader.keyboard.press("Tab");
  await expect(html).toBeFocused();
  await reader.keyboard.press("Enter");
  await expect(html).toHaveAttribute("aria-current", "page");
  const address = new URL(reader.url());
  expect(address.searchParams.get("page")).toBe(project.id);
  expect(address.searchParams.get("document")).toBe(path);
  expect(address.searchParams.get("format")).toBe("html");
  expect(context.pages()).toHaveLength(pagesBefore);
  await expect(reader.frameLocator('[data-testid="html-document"]').locator("article")).toContainText(marker, { timeout: 45_000 });
  await expect(page.getByRole("group", { name: "Preview format" }).getByRole("button", { name: "PDF" }))
    .toHaveAttribute("aria-pressed", "true");

  await reader.goBack();
  await expect(pdf).toHaveAttribute("aria-current", "page");
  expect(new URL(reader.url()).searchParams.has("format")).toBe(false);
  await expect(reader.locator(".nx-text-layer").first()).toContainText(marker, { timeout: 45_000 });
  // Leave in the same browser task as the scroll, before the PDF pane's
  // ordinary delayed save has written a page position.
  const sheet = reader.getByTestId("pdf-sheet");
  const leftAt = await sheet.evaluate((element) => {
    const viewport = element.closest<HTMLElement>(".overflow-auto")!;
    viewport.scrollTop = 620;
    const position = viewport.scrollTop;
    history.forward();
    return position;
  });
  expect(leftAt).toBeGreaterThan(500);
  await expect(html).toHaveAttribute("aria-current", "page");
  await reader.goBack();
  await expect(pdf).toHaveAttribute("aria-current", "page");
  await expect.poll(async () => Math.abs(
    await sheet.evaluate((element) => element.closest<HTMLElement>(".overflow-auto")!.scrollTop) - leftAt,
  )).toBeLessThanOrEqual(2);
  await reader.goForward();
  await expect(html).toHaveAttribute("aria-current", "page");
  await reader.reload();
  await expect(html).toHaveAttribute("aria-current", "page");
  await expect(reader.getByTestId("page-window-document")).toHaveText(path);
  await expect(reader.frameLocator('[data-testid="html-document"]').locator("article")).toContainText(marker);
});
