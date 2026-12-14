import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { expect, test, openProject } from "../fixtures";
import { highlightClient, selectSource } from "../highlight-client";
import { openWorkspace } from "../session";

const source = String.raw`\documentclass{article}
% 📝 仅在源码中 \footnote{保留}  。
\begin{document}
A precision measurement matters.
An independent sentence.
\end{document}
`;

test("Ctrl+Alt+M keeps literal unprinted source and leaves ordinary editing undo alone", async ({ page, app, project }) => {
  await writeFile(join(project.root, "main.tex"), source);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  const list = async () => (await call("list_highlights")).highlights;
  const editor = page.locator(".cm-content");
  const mark = editor.locator("[data-highlight]");
  const comment = page.getByTestId("highlight-comment");
  const text = String.raw`仅在源码中 \footnote{保留}  `;
  await selectSource(page, text);
  await page.keyboard.press("Control+Alt+m");
  await expect(comment).toBeFocused();
  await expect.poll(list).toMatchObject([{ ranges: [{ selectedText: text, startLine: 2, startColumn: 5 }] }]);
  await expect(mark.first()).toBeVisible();
  await page.keyboard.press("Control+z");
  await expect(mark).toHaveCount(0);
  await expect.poll(list).toEqual([]);
  await selectSource(page, text);
  await page.keyboard.press("Control+Alt+m");
  await expect(comment).toBeFocused();
  await comment.fill("请保留注释");
  await page.keyboard.press("Escape");
  await expect.poll(list).toMatchObject([{ comment: "请保留注释" }]);
  await expect(page.getByTestId("highlight-tool")).toBeEnabled({ timeout: 30_000 });
  await expect(page.getByTestId("highlight-box")).toHaveCount(0);
  await expect(page.getByText("Rebind", { exact: false })).toHaveCount(0);
  await page.keyboard.press("Control+Home");
  await page.keyboard.insertText("% inserted\n");
  await expect.poll(list).toMatchObject([{ ranges: [{ selectedText: text, startLine: 3 }] }]);
  await page.keyboard.press("Control+z");
  await expect(editor).not.toContainText("inserted");
  await expect.poll(list).toMatchObject([{ ranges: [{ selectedText: text, startLine: 2 }] }]);
  await mark.first().hover();
  await expect(comment).toHaveValue("请保留注释");
  await mark.first().click({ button: "right" });
  await page.getByRole("menuitem", { name: "Delete highlight" }).click();
  await expect.poll(list).toEqual([]);
  await page.keyboard.press("Control+z");
  await expect.poll(list).toMatchObject([{ comment: "请保留注释" }]);
});

test("undo during a slow source save only removes that gesture, even without a build", async ({
  page, app, project,
}) => {
  await writeFile(join(project.root, "notes.tex"), "% keep the first\n% second request\n");
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await page.getByRole("tree").locator('[data-path="notes.tex"]').click();
  await expect(page.getByTestId("editor-host")).toHaveAttribute("data-shown", "notes.tex");
  const call = await highlightClient(page, project.id);
  const list = async () => (await call("list_highlights")).highlights;
  await selectSource(page, "first");
  await page.keyboard.press("Control+Alt+m");
  await expect(page.getByTestId("highlight-comment")).toBeFocused();
  await page.keyboard.press("Escape");
  const first = await list();
  expect(first).toMatchObject([{ ranges: [{ file: "notes.tex", selectedText: "first" }] }]);

  for (const stale of [false, true]) {
    let release!: () => void;
    const hold = new Promise<void>(resolve => { release = resolve; });
    const endpoint = "**/highlights";
    const saving = page.waitForRequest(req => req.url().endsWith("/highlights") && req.postDataJSON()?.op === "source");
    const writes: string[] = [];
    await page.route(endpoint, async route => {
      const body = route.request().postDataJSON();
      writes.push(body.op);
      if (body.op !== "source") return route.continue();
      await hold;
      if (stale) body.selections[0].text = "text that has changed";
      await route.continue({ postData: JSON.stringify(body) });
    });
    try {
      await selectSource(page, "second");
      await page.keyboard.press("Control+Alt+m");
      await saving;
      await page.keyboard.press("Control+z");
      release();
      if (stale) await expect(page.getByTestId("source-highlight-layer").getByRole("status")).toBeVisible();
      else await expect.poll(() => writes).toEqual(["source", "undo"]);
      await expect.poll(list).toEqual(first);
      expect(writes).toEqual(stale ? ["source"] : ["source", "undo"]);
      await page.keyboard.press("ArrowLeft");
    } finally {
      release();
      await page.unroute(endpoint);
    }
  }
});

test("one-shot and locked brushes use native editor ranges and share Agent actions with the readers", async ({
  page, app, project,
}) => {
  test.setTimeout(90_000);
  await writeFile(join(project.root, "main.tex"), source);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  const tool = page.getByTestId("highlight-tool");
  const comment = page.getByTestId("highlight-comment");
  const box = page.getByTestId("highlight-box");
  await expect(tool).toBeEnabled({ timeout: 30_000 });
  // Starting inside an old selection must never drag text to a new location.
  await selectSource(page, "precision");
  await tool.hover();
  await expect(tool.getByRole("tooltip")).toContainText("Ctrl+Alt+M");
  await expect(tool.getByRole("tooltip")).toBeInViewport({ ratio: 1 });
  await tool.click();
  await expect(page.locator(".cm-content")).toHaveCSS("cursor", /url\(/);
  await selectSource(page, "precision");
  await expect(comment).toBeFocused();
  await expect(tool).toHaveAttribute("aria-pressed", "false");
  await expect(page.locator(".cm-content")).toContainText("A precision measurement matters.");
  await expect(box).toHaveCount(1);
  await comment.fill("Use the revised term");
  await comment.blur();
  const format = page.getByRole("group", { name: "Preview format" });
  await format.getByRole("button", { name: "HTML" }).click();
  await expect(page.frameLocator('[data-testid="html-document"]').locator("p").first()).toContainText("precision", { timeout: 45_000 });
  await expect(box).toHaveCount(1, { timeout: 30_000 });
  const [first] = (await call("list_highlights")).highlights;
  expect(first).toMatchObject({ comment: "Use the revised term", ranges: [{ selectedText: "precision" }] });
  await call("complete_highlight", { highlightId: first.id, expectedRevision: first.revision,
    replacements: [{ file: "main.tex", startLine: 4, endLine: 4 }], comment: "Revised" });
  const green = page.locator('.cm-content [data-highlight][data-author="agent"]').first();
  await expect(green).toBeVisible();
  await expect(box).toHaveAttribute("data-agent", "true");
  await green.click({ button: "right" });
  await page.getByRole("menuitem", { name: "Add comment" }).click();
  await expect(comment).toBeFocused();
  await expect(green).toHaveCount(0);
  await page.keyboard.press("Control+z");
  await expect(green).toBeVisible();
  await page.getByTestId("highlight-accept-all").click();
  await expect(green).toHaveCount(0);
  await tool.dblclick();
  await selectSource(page, "precision");
  await expect(box).toHaveCount(1);
  await expect(tool).toHaveAttribute("data-locked", "true");
  await selectSource(page, "independent");
  await expect(box).toHaveCount(2);
  await tool.click();
  await expect(comment).toBeFocused();
  await comment.fill("Only the last selection");
  await comment.blur();
  await expect.poll(async () => (await call("list_highlights")).highlights).toMatchObject([
    { comment: null, ranges: [{ selectedText: "precision" }] },
    { comment: "Only the last selection", ranges: [{ selectedText: "independent" }] },
  ]);
});

test.describe("personal highlight presets", () => {
  test.use({ ownServer: true });

  test("Enter and blur save reusable instructions, including when the card itself closes", async ({
    page, app, project,
  }) => {
    test.setTimeout(90_000);
    await writeFile(join(project.root, "main.tex"), source);
    await openWorkspace(page, app);
    await openProject(page, project.root);
    const tool = page.getByTestId("highlight-tool");
    const comment = page.getByTestId("highlight-comment");
    const add = page.getByTestId("highlight-preset-add");
    const field = page.getByTestId("highlight-preset-input");
    const items = page.getByTestId("highlight-preset");
    const saved = async () => (await (await page.request.get(
      app.base + "/api/auth/preferences?key=highlight_presets",
    )).json()).value;
    await expect(tool).toBeEnabled({ timeout: 30_000 });
    await selectSource(page, "precision");
    await page.keyboard.press("Control+Alt+m");
    await expect(comment).toBeFocused();
    const long = "把这段改为更加严谨的表述";
    await add.click();
    await expect(field).toBeFocused();
    await field.fill(long);
    await field.press("Enter");
    await expect(items).toHaveText(["把这段改为更加…"]);
    await add.click();
    await field.fill("字".repeat(101));
    await expect(field).toHaveValue("字".repeat(100));
    await comment.click();
    await expect(items).toHaveCount(2);
    await comment.fill("BeforeAfter");
    await comment.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(6, 6));
    await items.first().click();
    await expect(comment).toBeFocused();
    await expect(comment).toHaveValue("Before" + long + "After");
    await page.keyboard.press("Control+z");
    await expect(comment).toHaveValue("BeforeAfter");
    await add.click();
    await field.fill("检查公式");
    await page.getByRole("group", { name: "Preview format" }).getByRole("button", { name: "PDF" }).click();
    await expect.poll(saved).toEqual([long, "字".repeat(100), "检查公式"]);
    await expect(page.getByTestId("highlight-card")).toHaveCount(0);
    const box = page.getByTestId("highlight-box");
    await expect(box).toHaveCount(1);
    const rect = (await box.boundingBox())!;
    await page.mouse.move(rect.x + rect.width/2, rect.y + rect.height/2);
    await expect(items).toHaveCount(3);
    await items.last().click();
    await expect(comment).toHaveValue("BeforeAfter检查公式");
    for (let i = 3; i < 20; i++) {
      await add.click();
      await field.fill(long + i);
      await field.press("Enter");
      await expect(items).toHaveCount(i+1);
    }
    await expect(add).toBeDisabled();
    const rows = await items.evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().top));
    expect(new Set(rows).size).toBeGreaterThan(1);
    expect(await page.getByTestId("highlight-card").evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.getByRole("button", { name: /^Delete preset/ }).last().click();
    await expect(add).toBeEnabled();
    await expect.poll(saved).toHaveLength(19);
    await page.reload();
    const mark = page.locator(".cm-content [data-highlight]").first();
    await expect(mark).toBeVisible({ timeout: 30_000 });
    await mark.hover();
    await expect(items).toHaveCount(19);
    await expect(comment).toHaveValue("BeforeAfter检查公式");
  });
});
