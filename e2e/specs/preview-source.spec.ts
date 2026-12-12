import { openWorkspace } from "../session";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import { test, expect, openProject } from "../fixtures";

const paper = (page: Page) => page.frameLocator('[data-testid="html-document"]');
const activeFile = (page: Page, path: string) =>
  page.locator(`[data-tab][data-path="${path}"] button[aria-current="true"]`);

test("preview synchronization stays visibly enabled and Default follows the interface in both readers", async ({
  tab, context,
}) => {
  const format = tab.getByRole("group", { name: "Preview format" }).getByRole("button", { name: "HTML" });
  await format.click();
  const sync = tab.getByRole("button", { name: "Sync with source" });
  const palette = (element: Element) => {
    const css = getComputedStyle(element);
    return [css.color, css.backgroundColor, css.fontWeight];
  };
  await format.evaluate(el => Promise.all(el.getAnimations().map(animation => animation.finished)));
  const current = await format.evaluate(palette);
  await expect(sync).toHaveAttribute("aria-pressed", "true");
  await sync.hover();
  await expect.poll(() => sync.evaluate(palette)).toEqual(current);
  await format.focus();
  await tab.keyboard.press("Tab");
  await expect(sync).toBeFocused();
  await expect(sync).toHaveCSS("outline-style", "solid");
  await expect.poll(() => sync.evaluate(palette)).toEqual(current);
  await sync.press("Space");
  await expect(sync).toHaveAttribute("aria-pressed", "false");

  const appearance = (page: Page) => page.getByRole("group", { name: "HTML appearance" });
  const paperTheme = (page: Page) => page.frameLocator('[data-testid="html-document"]').locator("html");
  const shell = await tab.locator("html").getAttribute("data-theme");
  expect(["light", "dark"]).toContain(shell);
  const fixed = shell === "light" ? "Dark" : "Light";
  await expect(appearance(tab).getByRole("button", { name: "Default", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(paperTheme(tab)).toHaveAttribute("data-theme", shell!, { timeout: 60_000 });

  const opening = context.waitForEvent("page");
  await tab.getByRole("link", { name: "Open HTML in a new tab" }).click();
  const reader = await opening;
  await reader.setViewportSize({ width: 320, height: 720 });
  const link = reader.getByRole("navigation", { name: "Preview format" }).getByRole("link", { name: "HTML" });
  await expect(link).toHaveAttribute("aria-current", "page");
  const follow = reader.getByRole("button", { name: "Follow editor" });
  await expect(follow).toHaveAttribute("aria-pressed", "false");
  await appearance(reader).getByRole("button", { name: fixed }).click();
  await expect(paperTheme(tab)).toHaveAttribute("data-theme", fixed.toLowerCase());
  await reader.reload();
  await expect(appearance(reader).getByRole("button", { name: fixed })).toHaveAttribute("aria-pressed", "true");
  await appearance(reader).getByRole("button", { name: "Default", exact: true }).click();
  await expect(paperTheme(tab)).toHaveAttribute("data-theme", shell!);
  await expect(paperTheme(reader)).toHaveAttribute("data-theme", shell!);

  // A chosen Follow setting remains on while the reader waits for its editor.
  await follow.press("Enter");
  await expect(follow).toHaveAttribute("aria-pressed", "true");
  await tab.close();
  await expect(reader.getByText("Waiting for the source editor", { exact: false })).toBeVisible({ timeout: 15_000 });
  await follow.hover();
  await expect.poll(() => follow.evaluate(palette)).toEqual(await link.evaluate(palette));
  expect(await reader.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
});

test("HTML source navigation distinguishes like-named chapters and respects each reader's switch", async ({
  app, project, page, context,
}) => {
  test.setTimeout(150_000);
  const chapters = [
    { path: "left/结果.tex", title: "Alpine", word: "AlpineObservatory" },
    { path: "right/结果.tex", title: "River", word: "RiverObservatory" },
  ];
  for (const { path, title, word } of chapters) {
    await mkdir(join(project.root, path.split("/")[0]), { recursive: true });
    await writeFile(join(project.root, path), [
      `\\section{${title} findings}`, "", `甲😀乙 ${word} records the same reading phrase.`, "",
    ].join("\n"));
  }
  await writeFile(join(project.root, "main.tex"), [
    "% !TeX program = xelatex", "\\documentclass{article}", "\\begin{document}",
    "\\input{left/结果}", "\\newpage", "\\input{right/结果}", "\\end{document}", "",
  ].join("\n"));
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await page.getByRole("group", { name: "Preview format" }).getByRole("button", { name: "HTML" }).click();
  await expect(paper(page).locator("p").filter({ hasText: chapters[1].word })).toBeVisible({ timeout: 60_000 });
  const sync = page.getByRole("button", { name: "Sync with source" });
  await expect(sync).toHaveAttribute("aria-pressed", "true");

  const opening = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open HTML in a new tab" }).click();
  const reader = await opening;
  await expect(paper(reader).locator("article")).toContainText(chapters[0].word);
  const follow = reader.getByRole("button", { name: "Follow editor" });
  await expect(follow).toHaveAttribute("aria-pressed", "false");
  let releaseMap!: () => void;
  const held = new Promise<void>(resolve => { releaseMap = resolve; });
  await reader.route("**/web-source-map/**", async route => {
    await held;
    await route.continue();
  });
  const mapRequest = reader.waitForRequest(request => request.url().includes("/web-source-map/"));
  await follow.click();
  await mapRequest;
  await sync.click();
  await expect(sync).toHaveAttribute("aria-pressed", "false");

  // Both chapters have the same basename and the same phrase. The editor
  // must open the source owned by this rendered block of this build, even
  // when its source pane was folded while the standalone window was read.
  const sourcePane = page.getByTestId("editor-pane");
  await activeFile(page, "main.tex").click();
  await expect(sourcePane).toBeHidden();
  // The user can read and right-click the paper while this build's private
  // map is still in flight. The chosen source action is applied on arrival.
  try {
    await paper(reader).locator("p").filter({ hasText: chapters[1].word }).click({ button: "right" });
    await reader.getByRole("menuitem", { name: "Show this in the source" }).click();
    await expect(activeFile(page, "main.tex")).toBeAttached();
  } finally {
    releaseMap();
  }
  await expect(activeFile(page, chapters[1].path)).toBeVisible({ timeout: 15_000 });
  await expect(sourcePane).toBeVisible();
  await expect(page.locator(".cm-content:visible .cm-activeLine")).toContainText(chapters[1].word);

  // The source still drives its paired window when synchronization in
  // the editor's own HTML pane is switched off.
  await page.locator(".cm-content:visible .cm-activeLine").click();
  await page.keyboard.press("Control+Enter");
  await expect(paper(reader).locator("[data-omnitex-source-hit]")).toBeVisible();
  await expect(paper(page).locator("[data-omnitex-source-hit]")).toHaveCount(0);
  await sync.click();
  await paper(page).locator("p").filter({ hasText: chapters[0].word }).dblclick();
  await expect(activeFile(page, chapters[0].path)).toBeVisible();
  await expect(page.locator(".cm-content:visible .cm-activeLine")).toContainText(chapters[0].word);
});

test("a reader who scrolls after typing keeps their new place when the edited HTML arrives", async ({
  app, project, page,
}) => {
  test.setTimeout(120_000);
  const paragraphs = Array.from({ length: 24 }, (_, i) =>
    `Paper excerpt ${i + 1}. ${"Each lake has a separate survey of its water quality. ".repeat(5)}`);
  await writeFile(join(project.root, "main.tex"), [
    "\\documentclass{article}", "\\begin{document}", ...paragraphs,
    "LocalReadingPosition.", "\\end{document}", "",
  ].join("\n\n"));
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await page.getByRole("group", { name: "Preview format" }).getByRole("button", { name: "HTML" }).click();
  const frame = page.getByTestId("html-document");
  await expect(paper(page).locator("p").last()).toContainText("LocalReadingPosition", { timeout: 60_000 });
  const code = page.locator(".cm-content:visible").first();
  await code.focus();
  await page.keyboard.press("Control+End");
  const line = code.locator(".cm-line").filter({ hasText: "LocalReadingPosition" });
  await line.click();
  await page.keyboard.press("Control+Enter");
  await expect(paper(page).locator("[data-omnitex-source-hit]")).toBeVisible();
  const top = () => frame.evaluate(el => (el as HTMLIFrameElement).contentWindow!.scrollY);
  expect(await top()).toBeGreaterThan(500);

  // Hold only the replacement frame request. TeX, the source map and publication
  // still run normally. The wheel gesture belongs to the outgoing document.
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route(/\/web-builds\/[a-f0-9]{64}\/index\.html(?:\?|$)/, async route => {
    await held;
    await route.continue();
  });
  const nextMap = page.waitForResponse(response =>
    response.url().includes("/web-source-map/") && response.ok(), { timeout: 45_000 });
  try {
    await page.keyboard.press("End");
    await page.keyboard.insertText(" RecordedChange.");
    const box = await frame.boundingBox();
    expect(box).toBeTruthy();
    await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2);
    await page.mouse.wheel(0, -15_000);
    await expect.poll(top).toBeLessThan(5);
  } finally {
    release();
  }
  await expect.poll(() => page.evaluate(() => document.querySelector<HTMLIFrameElement>(
    '[data-testid="html-document"]')?.contentDocument?.body.textContent?.includes("RecordedChange") ?? false),
  { timeout: 45_000 }).toBe(true);
  // Wait until the published frame's finite source map request has settled
  // before checking that a late gentle reveal did not take the reader away.
  await (await nextMap).finished();
  await frame.evaluate(async el => {
    await (el as HTMLIFrameElement).contentDocument!.fonts.ready;
    await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
  });
  expect(await top()).toBeLessThan(5);
  await expect(paper(page).locator("[data-omnitex-source-hit]")).toHaveCount(0);
});
