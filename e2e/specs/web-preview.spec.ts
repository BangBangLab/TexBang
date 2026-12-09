import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import { test, expect, openProject } from "../fixtures";

test("a PDF figure loads as an image and keeps its colors when printing a dark HTML paper", async ({
  app, context, project, tab,
}) => {
  test.setTimeout(120_000);
  const drawing = await context.newPage();
  await drawing.setContent('<svg width="100" height="50"><path d="M0 0H100V50H0Z" fill="red"/></svg>');
  await drawing.pdf({ path: join(project.root, "figure.pdf"), width: "2in", height: "1in", printBackground: true });
  await drawing.close();
  const document = "figure-probe.tex";
  await writeFile(join(project.root, document), [
    "\\documentclass{article}", "\\usepackage{graphicx}", "\\begin{document}",
    "\\includegraphics{figure.pdf}", "\\end{document}",
  ].join("\n"));
  const built = await context.request.post(`${app.base}/api/projects/${project.id}/web-build`, { data: { document } });
  expect(built.ok()).toBe(true);
  const url = new URL((await built.json()).preview, app.base);
  url.searchParams.set("theme", "dark");
  await tab.goto(url.href);
  const figure = tab.locator("img.ltx_graphics");
  await expect(figure).toBeVisible();
  await expect.poll(() => figure.evaluate(el => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  await expect(figure).toHaveCSS("filter", "none");
  await tab.emulateMedia({ media: "print", colorScheme: "dark" });
  await expect(figure).toHaveCSS("filter", "none");
});

test("HTML follows its pinned document after the editor changes format or closes", async ({
  tab, context, project, app,
}) => {
  test.setTimeout(150_000);
  const main = join(project.root, "main.tex");
  const paper = (text: string) => [
    "\\documentclass{article}", "\\begin{document}", text, "\\end{document}",
  ].join("\n");
  await writeFile(main, paper("The first HTML revision."));
  const format = tab.getByRole("group", { name: "Preview format" });
  await format.getByRole("button", { name: "HTML" }).click();
  // The frame navigates when a new immutable build is published. Read from
  // its authenticated parent so a pending assertion survives that navigation.
  const rendered = (page: typeof tab) => expect.poll(() => page.evaluate(() =>
    document.querySelector<HTMLIFrameElement>('[data-testid="html-document"]')?.contentDocument?.body?.textContent ?? "",
  ), { timeout: 60_000 });
  await rendered(tab).toContain("The first HTML revision.");

  const opening = context.waitForEvent("page");
  await tab.getByRole("link", { name: "Open HTML in a new tab" }).click();
  const reader = await opening;
  const address = new URL(reader.url());
  expect(address.searchParams.get("page")).toBe(project.id);
  expect(address.searchParams.get("document")).toBe("main.tex");
  expect(address.searchParams.get("format")).toBe("html");
  await rendered(reader).toContain("The first HTML revision.");
  await format.getByRole("button", { name: "PDF" }).click();
  await expect(tab.getByRole("link", { name: "Open PDF in a new tab" })).toBeVisible();
  await tab.close();

  const settings = (autocompile: boolean) => context.request.post(
    `${app.base}/api/projects/${project.id}/settings`, { data: { autocompile } },
  );
  expect((await settings(false)).ok()).toBe(true);
  await writeFile(main, paper("Manual revision."));
  await reader.getByRole("button", { name: "Build HTML" }).click();
  await rendered(reader).toContain("Manual revision.");
  await writeFile(main, paper("\\input{missing-preview-source}"));
  await reader.getByRole("button", { name: "Build HTML" }).click();
  await expect(reader.getByRole("alert")).toBeVisible({ timeout: 60_000 });
  await rendered(reader).toContain("Manual revision.");

  expect((await settings(true)).ok()).toBe(true);
  await writeFile(main, paper("The reader follows an outside edit."));
  await rendered(reader).toContain("The reader follows an outside edit.");
  await reader.close();
});

test("an edit keeps each HTML reader on its own passage when sections are renumbered", async ({
  app, context, project, page,
}) => {
  test.setTimeout(120_000);
  const paper = [
    "\\documentclass{article}", "\\begin{document}",
    ...Array.from({ length: 12 }, (_, index) => [
      `\\section{Area ${index + 1}}`,
      ...Array.from({ length: 4 }, (_, n) => `Passage ${index + 1}.${n + 1}. `
        + "The river survey records changes in the depth of the water throughout the year. ".repeat(3)),
    ].join("\n\n")), "\\end{document}",
  ].join("\n\n");
  await writeFile(join(project.root, "main.tex"), paper);
  await page.goto(`${app.base}/?token=${app.token}`);
  await openProject(page, project.root);
  const format = page.getByRole("group", { name: "Preview format" });
  await format.getByRole("button", { name: "HTML" }).click();

  const ready = (tab: Page, phrase: string) => expect.poll(() => tab.evaluate(text =>
    document.querySelector<HTMLIFrameElement>('[data-testid="html-document"]')
      ?.contentDocument?.body?.textContent?.includes(text) ?? false, phrase),
  { timeout: 45_000 }).toBe(true);
  async function passage(tab: Page, text: string, offset?: number) {
    return tab.evaluate(async ({ text, offset }) => {
      const frame = document.querySelector<HTMLIFrameElement>('[data-testid="html-document"]')!;
      const paper = frame.contentDocument!;
      await paper.fonts.ready;
      const line = [...paper.querySelectorAll("p")].find(el => el.textContent?.startsWith(text))!;
      const win = frame.contentWindow!;
      if (offset !== undefined) win.scrollBy(0, line.getBoundingClientRect().top - offset);
      return { id: line.closest("[id]")?.id, y: line.getBoundingClientRect().top, scroll: win.scrollY };
    }, { text, offset });
  }
  await ready(page, "Passage 12.4.");
  // Both readers keep their own places when the editor also opts out of
  // following its caret. The standalone reader starts with Follow off.
  const sourceSync = page.getByRole("button", { name: "Sync with source" });
  await expect(sourceSync).toHaveAttribute("aria-pressed", "true");
  await sourceSync.click();
  const opening = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open HTML in a new tab" }).click();
  const reader = await opening;
  await ready(reader, "Passage 12.4.");
  const editorPassage = "Passage 5.2.";
  const readerPassage = "Passage 8.3.";
  const editorBefore = await passage(page, editorPassage, 35);
  await passage(reader, "Passage 7.1.", 35);
  expect(editorBefore.scroll).toBeGreaterThan(500);

  // Insert a section at the start through the editor. Existing LaTeXML IDs
  // still exist, but now identify passages from the preceding section.
  const code = page.locator(".cm-content[contenteditable=true]").first();
  await code.click();
  await page.keyboard.press("Control+Home");
  for (let i = 0; i < 3; i++) await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Home");
  await page.keyboard.insertText("\\section{Earlier survey}\n\nNew material before the reading positions.\n\n");
  // The reader scrolls again while this change is being converted.
  const readerBefore = await passage(reader, readerPassage, 55);
  expect(readerBefore.scroll).toBeGreaterThan(500);
  await Promise.all([ready(page, "New material before"), ready(reader, "New material before")]);

  for (const [tab, marker, before] of [
    [page, editorPassage, editorBefore], [reader, readerPassage, readerBefore],
  ] as const) {
    // A sub-line font metric difference can settle as a new build's webfonts paint.
    await expect.poll(async () => Math.abs((await passage(tab, marker)).y - before.y)).toBeLessThan(12);
    const after = await passage(tab, marker);
    expect(after.id).toBeTruthy();
    expect(after.id).not.toBe(before.id);
  }
});
