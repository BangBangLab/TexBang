import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import type { Locator, Page } from "@playwright/test";
import { expect, test, openProject } from "../fixtures";
import { openWorkspace } from "../session";

const source = String.raw`\documentclass{article}
\begin{document}
Repeated words and precision testing.

\begin{table}[ht]
\centering
\caption{Ablation results}\label{tab:ablation}
\begin{tabular}{lrr}
Method & Acc & F1 \\
Baseline & 91.2 & 91.2 \\
Ours & 92.4 & 91.2 \\
\end{tabular}
\end{table}
\end{document}
`;

async function dragWord(page: Page, line: Locator, word: string) {
  const bounds = await line.boundingBox();
  const box = await line.evaluate((el, word) => {
    const r = el.ownerDocument.createRange();
    const at = el.firstChild!.textContent!.indexOf(word);
    r.setStart(el.firstChild!, at); r.setEnd(el.firstChild!, at + word.length);
    const b = r.getBoundingClientRect(), base = el.getBoundingClientRect();
    return { x: b.left - base.left, y: b.top - base.top, w: b.width, h: b.height };
  }, word);
  const x = bounds!.x + box.x, y = bounds!.y + box.y;
  await page.mouse.move(x + 1, y + 1);
  await page.mouse.down();
  await page.mouse.move(x + box.w - 1, y + box.h - 1, { steps: 5 });
  await page.mouse.up();
}

test("one gesture undoes a snapped box, and PDF and HTML share its comment", async ({ page, app, project }) => {
  let layouts = 0;
  page.on("request", request => { if (request.url().endsWith("/highlights/layout")) layouts++; });
  await writeFile(join(project.root, "main.tex"), source);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const tool = page.getByTestId("highlight-tool"), box = page.getByTestId("highlight-box");
  const comment = page.getByTestId("highlight-comment");
  const line = page.locator(".nx-page .nx-text-layer span").filter({ hasText: "precision" }).first();
  await expect(line).toBeVisible({ timeout: 30000 });
  await expect(tool).toBeEnabled();
  await tool.hover();
  await expect.poll(() => layouts).toBe(1);
  // A slow follow-up listing must not block the committed rectangle or
  // its comment. Exercise the real POST and hold only the extra reads.
  let release!: () => void;
  const hold = new Promise<void>(resolve => { release = resolve; });
  const listing = /\/highlights\?document=/;
  await page.route(listing, async route => { await hold; await route.continue(); });
  try {
    await tool.click();
    await dragWord(page, line, "precision");
    await expect(comment).toBeFocused();
    expect(layouts).toBe(1);
  } finally {
    release();
    await page.unrouteAll({ behavior: "wait" });
  }
  await expect(tool).toHaveAttribute("aria-pressed", "false");
  await expect(box).toHaveCount(1);
  await page.keyboard.press("Control+z");
  await expect(box).toHaveCount(0);
  await line.click();
  await page.keyboard.down("h");
  await expect(tool).toHaveAttribute("aria-pressed", "true");
  await dragWord(page, line, "precision");
  await page.keyboard.up("h");
  await expect(comment).toBeFocused();
  await comment.fill("Please clarify this term");
  await comment.blur();
  const format = page.getByRole("group", { name: "Preview format" });
  await format.getByRole("button", { name: "HTML" }).click();
  const paper = page.frameLocator('[data-testid="html-document"]');
  await expect(paper.locator("p").first()).toContainText("precision", { timeout: 30000 });
  await expect(box).toHaveCount(1);
  const appearance = page.getByRole("group", { name: "HTML appearance" });
  await appearance.getByRole("button", { name: "Dark" }).click();
  await expect(page.getByTestId("highlight-layer")).toHaveAttribute("data-dark", "true");
  const target = await box.boundingBox();
  await page.mouse.move(target!.x + target!.width/2, target!.y + target!.height/2);
  await expect(comment).toHaveValue("Please clarify this term");
  await page.mouse.click(target!.x + target!.width/2, target!.y + target!.height/2, { button: "right" });
  await page.getByRole("menuitem", { name: "Delete highlight" }).click();
  await expect(box).toHaveCount(0);
  await page.keyboard.press("Control+z");
  await expect(box).toHaveCount(1);
  await appearance.getByRole("button", { name: "Light" }).click();
  await expect(page.getByTestId("highlight-layer")).not.toHaveAttribute("data-dark", "true");
  await tool.dblclick();
  await expect(tool).toHaveAttribute("data-locked", "true");
  await dragWord(page, paper.locator("td").filter({hasText: "91.2"}).nth(1), "91.2");
  await expect(box).toHaveCount(2);
  await tool.click();
  await expect(comment).toBeFocused();
  await expect(page.getByTestId("highlight-card")).toContainText("F1");
  await format.getByRole("button", { name: "PDF" }).click();
  await expect(box).toHaveCount(2);
});

test("comments, resizing and the Agent revision loop stay in sync across readers", async ({ page, context, app, project }) => {
  test.setTimeout(100_000);
  await writeFile(join(project.root, "main.tex"), source);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const base = new URL("/api/projects/" + project.id, page.url()).href;
  const token = (await (await page.request.post(base + "/agent-tokens", {
    data: { agentName: "Highlights", scopes: ["read", "write"] },
  })).json()).token;
  const call = async (name: string, args = {}) => {
    const rpc = await page.request.post(new URL("/api/mcp/" + project.id, page.url()).href, {
      headers: { Authorization: "Bearer " + token },
      data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "texbang_" + name, arguments: args } },
    });
    const result = (await rpc.json()).result;
    expect(result.isError, JSON.stringify(result)).toBe(false);
    return JSON.parse(result.content[0].text);
  };
  const mark = async () => (await call("list_highlights")).highlights[0];
  const box = page.getByTestId("highlight-box");
  const comment = page.getByTestId("highlight-comment");
  const centre = async () => {
    const b = (await box.boundingBox())!;
    return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
  };
  const hover = async () => {
    const { x, y } = await centre();
    await page.mouse.move(x, y);
  };
  const rightClick = async () => {
    const { x, y } = await centre();
    await page.mouse.click(x, y, { button: "right" });
  };
  const line = page.locator(".nx-page .nx-text-layer span").filter({ hasText: "precision" }).first();
  await expect(line).toBeVisible({ timeout: 30000 });
  await page.getByTestId("highlight-tool").click();
  await dragWord(page, line, "precision");
  await expect(comment).toBeFocused();
  await comment.fill("Please rephrase");
  await page.getByTestId("highlight-clear").click();
  await expect.poll(async () => (await mark()).revision).toBe(3);
  expect((await mark()).comment).toBeNull();
  await page.keyboard.press("Control+z");
  await expect.poll(async () => (await mark()).comment).toBe("Please rephrase");
  await hover();
  const edge = (await box.locator('[data-edge="e"]').boundingBox())!;
  await page.mouse.move(edge.x + 4, edge.y + edge.height / 2);
  await page.mouse.down();
  await page.mouse.move(edge.x + 23, edge.y + edge.height / 2, { steps: 4 });
  await page.mouse.up();
  await expect.poll(async () => (await mark()).ranges[0].selectedText).toContain("testing");
  await page.keyboard.press("Control+z");
  await expect.poll(async () => (await mark()).ranges[0].selectedText).toBe("precision");
  const opening = context.waitForEvent("page");
  await page.locator('[data-preview-tab][data-path="main.tex"]').click({ button: "right" });
  await page.getByRole("menuitem", { name: "Open in its own window" }).click();
  const reader = await opening;
  await expect(reader.getByTestId("highlight-box")).toHaveCount(1, { timeout: 30000 });
  const first = await mark();
  await call("edit_file", { path: "main.tex", old_text: "precision", new_text: "accuracy" });
  await call("complete_highlight", {
    highlightId: first.id, expectedRevision: first.revision,
    replacements: [{ file: "main.tex", startLine: 3, endLine: 3, startColumn: 20, endColumn: 28, text: "accuracy" }],
    comment: "Updated the terminology",
  });
  await expect(page.locator(".nx-page .nx-text-layer span").filter({ hasText: "accuracy" }).first())
    .toBeVisible({ timeout: 30000 });
  await expect(box).toHaveAttribute("data-agent", "true");
  await expect(reader.getByTestId("highlight-accept-all")).toBeVisible();
  await reader.close();
  await hover();
  await expect(page.getByTestId("highlight-card")).toContainText("Updated the terminology");
  await rightClick();
  await page.getByRole("menuitem", { name: "Add comment" }).click();
  await expect(comment).toBeFocused();
  await comment.fill("Keep this change");
  await comment.blur();
  await expect.poll(async () => (await mark()).comment).toBe("Keep this change");
  const revised = await mark();
  await call("complete_highlight", { highlightId: revised.id, expectedRevision: revised.revision,
    replacements: [{ file: "main.tex", startLine: 3, endLine: 3 }] });
  await expect(box).toHaveAttribute("data-agent", "true");
  await rightClick();
  await page.getByRole("menuitem", { name: "Mark complete" }).click();
  await expect(box).toHaveCount(0);
  await page.keyboard.press("Control+z");
  await expect(box).toHaveAttribute("data-agent", "true");
  await page.getByTestId("highlight-accept-all").click();
  await expect(box).toHaveCount(0);
  await expect(page.getByTestId("highlight-accept-all")).toHaveCount(0);
  expect((await call("list_highlights")).highlights).toEqual([]);
});
