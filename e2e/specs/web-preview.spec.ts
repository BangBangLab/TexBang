import { openWorkspace } from "../session";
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

test("Control-wheel reflows HTML text around the pointer in both readers", async ({ app, context, page, project }) => {
  test.setTimeout(120_000);
  const source = join(project.root, "main.tex");
  const paper = [
    "\\documentclass{article}", "\\begin{document}",
    ...Array.from({ length: 18 }, (_, index) =>
      `Survey sample ${index + 1}. The field notes record a series of changes in the local waterways. `.repeat(2)),
    "\\end{document}",
  ].join("\n\n");
  await writeFile(source, paper);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await page.getByRole("group", { name: "Preview format" }).getByRole("button", { name: "HTML" }).click();

  const paperFrame = (tab: Page) => tab.getByTestId("html-document");
  const marker = (tab: Page) => paperFrame(tab).contentFrame().getByText("Survey sample 8.", { exact: false });
  const metrics = (tab: Page) => marker(tab).evaluate((paragraph) => {
    const doc = paragraph.ownerDocument;
    const view = doc.defaultView!;
    const root = doc.scrollingElement!;
    const range = doc.createRange();
    range.selectNodeContents(paragraph);
    return {
      fontSize: parseFloat(view.getComputedStyle(paragraph).fontSize),
      lines: new Set([...range.getClientRects()].filter((rect) => rect.width > 0).map((rect) => rect.top)).size,
      width: paragraph.getBoundingClientRect().width,
      horizontalOverflow: root.scrollWidth - root.clientWidth,
      top: root.scrollTop,
      shellScale: view.parent.devicePixelRatio,
    };
  });
  const position = (tab: Page, align = false) => marker(tab).evaluate((element, align) => {
    const doc = element.ownerDocument;
    const text = doc.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode()!;
    const range = doc.createRange();
    range.setStart(text, 3);
    range.setEnd(text, 4);
    if (align) doc.scrollingElement!.scrollBy(0, range.getBoundingClientRect().top - 80);
    const rect = range.getBoundingClientRect();
    return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2, height: rect.height };
  }, align);

  async function zoomAt(tab: Page, delta: number, point: { x: number; y: number }) {
    const frame = (await paperFrame(tab).boundingBox())!;
    await tab.mouse.move(frame.x + point.x, frame.y + point.y);
    await tab.keyboard.down("Control");
    try { await tab.mouse.wheel(0, delta); }
    finally { await tab.keyboard.up("Control"); }
  }

  async function reflowed(tab: Page, baseline: Awaited<ReturnType<typeof metrics>>) {
    await expect.poll(async () => (await metrics(tab)).fontSize).toBeGreaterThan(baseline.fontSize * 1.3);
    const zoomed = await metrics(tab);
    expect(zoomed.lines).toBeGreaterThan(baseline.lines);
    expect(zoomed.width).toBeLessThanOrEqual(baseline.width + 1);
    expect(zoomed.horizontalOverflow).toBeLessThanOrEqual(1);
    expect(zoomed.shellScale).toBe(baseline.shellScale);
    return zoomed;
  }

  await expect(marker(page)).toBeVisible({ timeout: 45_000 });
  await page.emulateMedia({ media: "print" });
  const printSize = (await metrics(page)).fontSize;
  await page.emulateMedia({ media: "screen" });
  const before = await position(page, true);
  const baseline = await metrics(page);
  await zoomAt(page, -220, before);
  const zoomed = await reflowed(page, baseline);
  await expect.poll(async () => Math.abs((await position(page)).y - before.y)).toBeLessThan(5);
  expect((await position(page)).height).toBeGreaterThan(before.height);

  await page.mouse.wheel(0, 180);
  await expect.poll(async () => (await metrics(page)).top).toBeGreaterThan(zoomed.top);
  expect((await metrics(page)).fontSize).toBe(zoomed.fontSize);

  await writeFile(source, paper.replace("Survey sample 18.", "Rebuilt survey."));
  await expect(paperFrame(page).contentFrame().getByText("Rebuilt survey.", { exact: false })).toBeVisible({ timeout: 45_000 });
  expect((await metrics(page)).fontSize).toBe(zoomed.fontSize);
  await page.emulateMedia({ media: "print" });
  expect((await metrics(page)).fontSize).toBe(printSize);
  await page.emulateMedia({ media: "screen" });

  const opening = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open HTML in a new tab" }).click();
  const reader = await opening;
  await expect(marker(reader)).toBeVisible({ timeout: 45_000 });
  const readerPoint = await position(reader, true);
  const readerBase = await metrics(reader);
  await zoomAt(reader, -220, readerPoint);
  await reflowed(reader, readerBase);
  await zoomAt(reader, 440, await position(reader));
  await expect.poll(async () => (await metrics(reader)).fontSize).toBeLessThan(readerBase.fontSize * 0.8);
  expect((await metrics(page)).fontSize).toBe(zoomed.fontSize);
  await reader.close();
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
  await openWorkspace(page, app);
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

test("the editor resumes the same HTML passage after a PDF round trip", async ({ tab, project }) => {
  test.setTimeout(120_000);
  await writeFile(join(project.root, "main.tex"), [
    "\\documentclass{article}", "\\begin{document}",
    ...Array.from({ length: 80 }, (_, index) =>
      `Observation ${index}. The survey records seasonal changes to the riverbed.`),
    "\\end{document}",
  ].join("\n\n"));
  const button = (name: string) => tab.getByTestId("preview-header").getByRole("button", { name, exact: true });
  const frame = tab.getByTestId("html-document");
  const marker = frame.contentFrame().getByText("Observation 40.", { exact: false });
  await button("HTML").click();
  await expect(marker).toBeVisible({ timeout: 45_000 });
  const before = await marker.evaluate(async el => {
    const doc = el.ownerDocument;
    await doc.fonts.ready;
    doc.scrollingElement!.scrollBy(0, el.getBoundingClientRect().top - 50);
    return { y: el.getBoundingClientRect().top, scroll: doc.scrollingElement!.scrollTop };
  });
  expect(before.scroll).toBeGreaterThan(500);
  await button("PDF").click();
  await expect(frame).toHaveCount(0);
  await button("HTML").click();
  await expect(marker).toBeVisible({ timeout: 45_000 });
  await expect.poll(async () => Math.abs(
    await marker.evaluate(el => el.getBoundingClientRect().top) - before.y,
  )).toBeLessThan(3);
});
