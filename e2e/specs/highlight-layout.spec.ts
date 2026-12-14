import { highlightClient } from "../highlight-client";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { expect, test, openProject } from "../fixtures";
import { openWorkspace } from "../session";

type Bounds = { x: number; y: number; width: number; height: number };
type Range = { selectedText: string; startLine: number; endLine: number; element: { type: string; appearance?: string } };

test("real XDV drags retain their edges and resolve the complete Chinese source in both readers", async ({
  page, app, project,
}) => {
  test.setTimeout(150_000);
  const source = await readFile(join(import.meta.dirname, "../papers/highlights.tex"), "utf8");
  const paragraph = source.split("\n")[15];
  const mixed = source.split("\n")[25];
  const phrase = source.split("\n")[34].split("，")[0];
  const example = String.raw`\clist{\footnote{}}`;
  await writeFile(join(project.root, "main.tex"), source);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  const ranges = async (): Promise<Range[]> => (await call("list_highlights")).highlights.flatMap(
    (mark: { ranges: Range[] }) => mark.ranges);
  const box = page.getByTestId("highlight-box");
  const comment = page.getByTestId("highlight-comment");
  const sheets = page.locator(".nx-page");
  const format = page.getByRole("group", { name: "Preview format" });
  const html = page.frameLocator('[data-testid="html-document"]');
  const draw = async (b: Bounds) => {
    await page.getByTestId("highlight-tool").click();
    await page.mouse.move(b.x, b.y);
    await page.mouse.down();
    await page.mouse.move(b.x+b.width, b.y+b.height, { steps: 10 });
    const draft = (await page.locator(".nx-highlight-box[data-draft]").boundingBox())!;
    await page.mouse.up();
    await expect(comment).toBeFocused({ timeout: 20_000 });
    await expect(box).toHaveCount(1);
    const drawn = (await box.boundingBox())!;
    for (const key of ["x", "y", "width", "height"] as const)
      expect(Math.abs(drawn[key]-draft[key]), key).toBeLessThan(1);
  };
  const undo = async () => {
    await page.keyboard.press("Control+z");
    await expect(box).toHaveCount(0);
    await expect.poll(ranges).toEqual([]);
  };
  // Choose by physical page and printed points. Using highlight hits or
  // server-reported source lines to choose the input would hide a bad map.
  const pdf = async (n: number, x: number, y: number, w: number, h: number) => {
    const sheet = sheets.nth(n-1);
    await sheet.evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }));
    await expect(sheet.locator("canvas").first()).toBeVisible();
    const b = (await sheet.boundingBox())!;
    const scale = b.width / 595.28;
    return { x: b.x+x*scale, y: b.y+y*scale, width: w*scale, height: h*scale };
  };
  await expect(sheets).toHaveCount(3, { timeout: 45_000 });
  await draw(await pdf(1, 180, 158, 119, 24));
  expect(await ranges()).toMatchObject([{ startLine: 7, selectedText: "文字定位实验" }]);
  await undo();
  await draw(await pdf(2, 130, 149, 116, 12));
  expect(await ranges()).toMatchObject([{ startLine: 15, element: { type: "heading", appearance: "contents" } }]);
  await undo();
  // Poppler emits x% together with the Chinese punctuation. Superscripts
  // and the second copy of this phrase used to steal the first one's hits.
  await draw(await pdf(3, 147, 321, 70, 11));
  expect(await ranges()).toMatchObject([{ startLine: 30, selectedText: String.raw`效果提升了 $x\%$` }]);
  await undo();
  await draw(await pdf(3, 201, 286, 14, 9));
  expect(await ranges()).toMatchObject([{ startLine: 26, selectedText: String.raw`$x\%$`, element: { type: "equation" } }]);
  await undo();
  // The literal backslash and braces are printed. Check both sides of
  // the comma's centre and a drag over just the code on the same row.
  for (const [x, width, selectedText] of [
    [147, 179, phrase], [147, 186, phrase+"，"], [202, 58, example],
  ] as const) {
    await draw(await pdf(3, x, 344.5, width, 11));
    expect(await ranges()).toMatchObject([{ startLine: 35, selectedText }]);
    await undo();
  }
  // Font changes split a printed command into multiple Poppler words.
  // An emphasis command prints only its argument. Verify the actual
  // source decorations in addition to the two independent MCP ranges.
  const background = [37, 39].map(startLine => ({ startLine, selectedText: source.split("\n")[startLine-1] }));
  await draw(await pdf(3, 140, 368, 155, 26));
  expect(await ranges()).toMatchObject(background);
  const selectedLines = page.locator(".cm-content .cm-line:has([data-highlight])");
  await expect.poll(() => selectedLines.evaluateAll(lines => lines.map(line =>
    [...line.querySelectorAll("[data-highlight]")].map(span => span.textContent).join("")
  ))).toEqual(background.map(range => range.selectedText));
  await undo();
  await draw(await pdf(3, 170, 369, 21, 10));
  expect(await ranges()).toMatchObject([{ startLine: 37, selectedText: String.raw`\LaTeX` }]);
  await undo();
  const full = await pdf(3, 130, 284.5, 216, 23.5);
  await draw(full);
  expect(await ranges()).toMatchObject([{ startLine: 26, selectedText: mixed }]);
  const [user] = (await call("list_highlights")).highlights;
  const revised = mixed.replace("重复实验后", "重新测量后").replace("y^2", "z^3");
  await call("edit_file", { path: "main.tex", old_text: mixed, new_text: revised });
  await expect(sheets.nth(2).locator(".nx-text-layer")).toContainText("重新测量", { timeout: 45_000 });
  await expect.poll(ranges).toMatchObject([{ startLine: 26, selectedText: revised }]);
  await call("complete_highlight", { highlightId: user.id, expectedRevision: user.revision,
    replacements: [{ file: "main.tex", startLine: 26, endLine: 26, text: revised }] });
  await expect(box).toHaveAttribute("data-agent", "true");
  await expect(box).toHaveCount(1);
  const green = (await box.boundingBox())!;
  for (const k of ["x", "y", "width", "height"] as const)
    expect(Math.abs(green[k]-full[k]), k).toBeLessThan(7);
  await format.getByRole("button", { name: "HTML" }).click();
  const sentence = html.locator("p:has(math)").filter({ hasText: "重新测量" });
  await expect(sentence).toBeVisible({ timeout: 45_000 });
  await sentence.scrollIntoViewIfNeeded();
  await expect(box).toHaveAttribute("data-agent", "true");
  await expect(box).toHaveCount(1);
  const math = sentence.locator("math");
  await expect(math).toHaveCount(4);
  const area = (await box.boundingBox())!;
  for (const formula of await math.all()) {
    const rect = (await formula.boundingBox())!;
    expect(rect.x).toBeGreaterThanOrEqual(area.x-1);
    expect(rect.x+rect.width).toBeLessThanOrEqual(area.x+area.width+1);
    expect(rect.y).toBeGreaterThanOrEqual(area.y-1);
    expect(rect.y+rect.height).toBeLessThanOrEqual(area.y+area.height+1);
  }
  const next = (await html.locator("p").filter({ hasText: "对照段落" }).boundingBox())!;
  expect(area.y+area.height).toBeLessThan(next.y);
  await page.getByTestId("highlight-accept-all").click();
  await expect(box).toHaveCount(0);
  await draw((await sentence.boundingBox())!);
  expect(await ranges()).toMatchObject([{ startLine: 26, selectedText: revised }]);
  await undo();
  await draw((await math.nth(1).boundingBox())!);
  expect(await ranges()).toMatchObject([{ startLine: 26, selectedText: String.raw`$\alpha$`, element: { type: "equation" } }]);
  await undo();
  const commands = html.locator("p").filter({ hasText: "学习" });
  await commands.scrollIntoViewIfNeeded();
  await draw((await commands.boundingBox())!);
  expect(await ranges()).toMatchObject([background[0]]);
  await undo();
  await draw((await commands.locator("em").boundingBox())!);
  expect(await ranges()).toMatchObject([{ startLine: 37, selectedText: String.raw`\emph{lshort}` }]);
  await undo();
  const footnote = html.locator("p").filter({ hasText: "脚注可通过" });
  await footnote.scrollIntoViewIfNeeded();
  const code = footnote.locator(".ltx_font_typewriter");
  await draw((await code.boundingBox())!);
  expect(await ranges()).toMatchObject([{ startLine: 35, selectedText: example }]);
  await undo();
  await draw((await footnote.boundingBox())!);
  expect(await ranges()).toMatchObject([{ startLine: 35, selectedText: source.split("\n")[34] }]);
  await undo();
  await format.getByRole("button", { name: "PDF" }).click();
  await expect(sheets).toHaveCount(3);
  await draw(await pdf(3, 129, 148, 219, 42));
  expect(await ranges()).toMatchObject([{ startLine: 16, endLine: 16, selectedText: paragraph }]);
  await format.getByRole("button", { name: "HTML" }).click();
  const text = html.locator("p").filter({ hasText: paragraph }).first();
  await expect(text).toBeVisible({ timeout: 45_000 });
  await text.scrollIntoViewIfNeeded();
  await expect(box).toHaveCount(1);
  const line = (await text.boundingBox())!;
  const other = (await box.boundingBox())!;
  // An oversized projection can contain every selected line and also the
  // heading above it. Guard against expansion as well as missing lines.
  expect(Math.abs(other.y-line.y)).toBeLessThan(8);
  expect(Math.abs(other.y+other.height-line.y-line.height)).toBeLessThan(8);
  await page.getByTestId("highlight-layer").focus();
  await undo();
  const articleTitle = html.locator("h1.ltx_title_document");
  const entry = html.locator("nav.ltx_TOC .ltx_ref_title").first();
  for (const [target, expected] of [[articleTitle, { startLine: 7, selectedText: "文字定位实验" }],
    [entry, { startLine: 15, element: { type: "heading", appearance: "contents" } }]] as const) {
    await target.scrollIntoViewIfNeeded();
    await draw((await target.boundingBox())!);
    expect(await ranges()).toMatchObject([expected]);
    await undo();
  }
  await text.scrollIntoViewIfNeeded();
  await draw((await text.boundingBox())!);
  expect(await ranges()).toMatchObject([{ startLine: 16, selectedText: paragraph }]);
  await format.getByRole("button", { name: "PDF" }).click();
  await expect(sheets).toHaveCount(3);
  const before = await pdf(3, 129, 148, 219, 42);
  await expect(box).toHaveCount(1);
  const back = (await box.boundingBox())!;
  expect(Math.abs(back.y-before.y)).toBeLessThan(10);
  expect(Math.abs(back.y+back.height-before.y-before.height)).toBeLessThan(10);
  // Move the paragraph down, edit its first words and wait for the new
  // PDF text, not just an optimistic change to the collaboration buffer.
  const replacement = paragraph.replace("检查引用位置", "核验段落位置");
  await call("edit_file", { path: "main.tex", old_text: paragraph,
    new_text: "开头新增一段文字。\\par\n" + replacement });
  await expect(sheets.nth(2).locator(".nx-text-layer")).toContainText("核验", { timeout: 45_000 });
  await expect.poll(ranges).toMatchObject([{ startLine: 17, endLine: 17, selectedText: replacement }]);
  await expect(box).toHaveCount(1);
  await expect.poll(async () => (await box.boundingBox())?.y ?? 0).toBeGreaterThan(before.y+6);
});
