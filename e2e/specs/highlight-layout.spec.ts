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
  await writeFile(join(project.root, "main.tex"), source);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const base = app.base + "/api/projects/" + project.id;
  const token = (await (await page.request.post(base + "/agent-tokens", {
    data: { agentName: "Layout test", scopes: ["read", "write"] },
  })).json()).token;
  const call = async (name: string, args = {}) => {
    const rpc = await page.request.post(app.base + "/api/mcp/" + project.id, {
      headers: { Authorization: "Bearer " + token },
      data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "texbang_" + name, arguments: args } },
    });
    const result = (await rpc.json()).result;
    expect(result.isError, JSON.stringify(result)).toBe(false);
    return JSON.parse(result.content[0].text);
  };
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
