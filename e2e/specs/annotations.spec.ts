import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { expect, test, openProject } from "../fixtures";
import { highlightClient, selectSource } from "../highlight-client";
import { openWorkspace } from "../session";

const paper = String.raw`\documentclass{article}
% 仅源码中的文字
\begin{document}
A precision measurement matters.
An independent sentence.
\end{document}
`;

test("one annotation survives discussion, revision, a new round, acceptance and reopening", async ({
  page, app, project,
}) => {
  await writeFile(join(project.root, "main.tex"), paper);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  const pending = async () => (await call("list_highlights", { author: "user" })).highlights;
  const threads = async () => (await call("list_comments")).threads;
  const card = page.getByTestId("highlight-card");
  const box = page.getByTestId("highlight-box");
  const source = page.locator(".cm-content [data-highlight]").first();
  await selectSource(page, "precision");
  // Dispatch into the editor to test the browser shortcut without navigating away.
  expect(await page.locator(".cm-content").evaluate(el => el.dispatchEvent(
    new KeyboardEvent("keydown", { key: "h", code: "KeyH", ctrlKey: true, bubbles: true, cancelable: true }),
  ))).toBe(true);
  await expect(source).toHaveCount(0);
  await page.getByTestId("selection-comment").click();
  const note = page.getByTestId("highlight-comment");
  await expect(note).toBeFocused();
  await note.fill("Check the precision");
  await card.getByTestId("comment-more").click();
  const only = page.getByRole("menuitemcheckbox", { name: "Discussion only" });
  await expect(only).toHaveAttribute("aria-checked", "false");
  await only.click();
  await expect(source).toHaveAttribute("data-purpose", "discussion");
  await expect(box).toHaveAttribute("data-purpose", "discussion", { timeout: 30_000 });
  await expect.poll(pending).toEqual([]);
  const [original] = await threads();
  expect(original.messages).toMatchObject([{ body: "Check the precision" }]);
  await card.getByTestId("comment-more").click();
  await expect(only).toHaveAttribute("aria-checked", "true");
  await only.click();
  await expect.poll(pending).toMatchObject([{ id: original.id, comment: "Check the precision" }]);
  await page.keyboard.press("Escape");

  const complete = async (comment: string) => {
    const [mark] = await pending();
    const done = await call("complete_highlight", { highlightId: mark.id, expectedRevision: mark.revision,
      replacements: [{ file: "main.tex", startLine: 4, endLine: 4 }], comment });
    expect(done.id).toBe(original.id);
    await expect(box).toHaveAttribute("data-agent", "true");
    await expect(source).toHaveAttribute("data-author", "agent");
    expect(await pending()).toEqual([]);
  };
  await complete("Checked");
  await source.click({ button: "right" });
  await page.getByRole("menuitem", { name: "Add comment" }).click();
  await expect(note).toBeFocused();
  await expect(card).toContainText("Check the precision");
  await expect(card).toContainText("Checked");
  await note.fill("Check once more");
  await page.keyboard.press("Control+Enter");
  await expect.poll(pending).toMatchObject([{ id: original.id, round: 2, comment: "Check once more" }]);
  await complete("Final answer");
  await page.getByTestId("highlight-accept-all").click();
  await expect(box).toHaveCount(0);
  await page.keyboard.press("Control+z");
  await expect(box).toHaveAttribute("data-agent", "true");
  await page.getByTestId("highlight-accept-all").click();
  await expect(box).toHaveCount(0);
  await page.getByTestId("bar-comments").click();
  await page.getByTestId("comments-resolved").click();
  const row = page.getByTestId("comment-row");
  await row.getByTestId("comment-row-open").click();
  await expect(row.getByTestId("comment-message")).toHaveCount(4);
  await expect(row).toContainText("Final answer");
  await row.getByTestId("comment-row-reopen").click();
  await expect.poll(pending).toMatchObject([{ id: original.id, round: 3, status: "open" }]);
  await page.getByTestId("comment-filters").getByText("Discussion").click();
  await expect(row).toHaveCount(0);
  await page.getByTestId("comment-filters").getByText("Pending").click();
  await expect(row).toHaveCount(1);
  await row.getByTestId("comment-row-delete").click();
  await expect(page.getByTestId("comments-empty")).toBeVisible();
  await page.keyboard.press("Control+z");
  await expect(row).toHaveCount(1);
  expect((await threads())[0].messages.map((m: { body: string }) => m.body)).toEqual(
    ["Check the precision", "Checked", "Check once more", "Final answer"],
  );
});

test("one character can be left empty and a non-LaTeX note stays discussion only", async ({
  page, app, project,
}) => {
  await writeFile(join(project.root, "main.tex"), paper);
  await writeFile(join(project.root, "notes.md"), "Notes for the reviewers.\n");
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  await selectSource(page, "仅");
  await page.getByTestId("selection-comment").click();
  await expect(page.getByTestId("highlight-comment")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator(".cm-content [data-highlight]")).toHaveText("仅");
  await page.getByRole("tree").locator('[data-path="notes.md"]').click();
  await selectSource(page, "reviewers");
  await page.keyboard.press("Control+Alt+m");
  const note = page.getByTestId("highlight-comment");
  await expect(note).toBeFocused();
  await note.fill("Discuss the response");
  await page.keyboard.press("Control+Enter");
  const list = async () => (await call("list_comments")).threads;
  await expect.poll(list).toMatchObject([
    { path: "main.tex", purpose: "revision", messages: [] },
    { path: "notes.md", purpose: "discussion", messages: [{ body: "Discuss the response" }] },
  ]);
  expect((await call("list_highlights")).highlights).toMatchObject([
    { comment: null, ranges: [{ selectedText: "仅" }] },
  ]);
  await page.getByRole("tree").locator('[data-path="main.tex"]').click();
  await expect(page.locator(".cm-content [data-highlight]")).toHaveText("仅");
  await expect(page.locator(".nx-comment-gutter .nx-comment-icon")).toHaveCount(1);
});

test("a lost selection can be rebound from the drawer and undone without changing the manuscript", async ({
  page, app, project,
}) => {
  await writeFile(join(project.root, "main.tex"), paper);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  const mark = async () => (await call("list_highlights")).highlights[0];
  await selectSource(page, "precision");
  await page.keyboard.press("Control+Alt+m");
  await page.getByTestId("highlight-comment").fill("Keep the term");
  await page.keyboard.press("Control+Enter");
  await expect.poll(mark).toMatchObject({ comment: "Keep the term" });
  const original = await mark();
  await page.getByTestId("bar-comments").click();
  await call("edit_file", { path: "main.tex", old_text: "A precision measurement matters.\n",
    new_text: "", compile: false });
  const row = page.getByTestId("comment-row");
  await expect(row).toContainText("Its text was deleted");
  await row.getByTestId("comment-row-open").click();
  await row.getByTestId("comment-rebind").click();
  await expect(page.locator(".cm-content")).toHaveCSS("cursor", /url\(/);
  await selectSource(page, "independent");
  await expect(page.getByTestId("highlight-comment")).toHaveValue("Keep the term");
  await expect.poll(mark).toMatchObject({ id: original.id, ranges: [{ selectedText: "independent" }] });
  await page.keyboard.press("Escape");
  await page.keyboard.press("Control+z");
  await expect.poll(mark).toMatchObject({ id: original.id, ranges: [{ location: "detached", selectedText: "precision" }] });
  await expect(page.locator(".cm-content")).not.toContainText("measurement");
});

test("opening the thread from prose leaves its trailing LaTeX formula visible", async ({ page, app, project }) => {
  const phrase = String.raw`method improves accuracy by $x\%$`;
  await writeFile(join(project.root, "main.tex"), paper.replace("precision measurement", phrase));
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await selectSource(page, phrase);
  await page.getByTestId("selection-comment").click();
  await page.getByTestId("highlight-comment").fill("Check the formula");
  await page.keyboard.press("Control+Enter");
  // The highlight already exists while the comment is saving.
  await expect(page.getByTestId("comment-composer")).toHaveCount(0);
  const spans = page.locator(".cm-content [data-highlight]");
  await expect.poll(() => spans.count()).toBeGreaterThan(1);
  await spans.first().hover();
  await expect(page.getByTestId("highlight-comment")).toHaveValue("Check the formula");
  await spans.first().click();
  const thread = page.getByTestId("comment-thread");
  await expect(thread).toBeVisible();
  await expect(thread).toContainText("Check the formula");
  await expect.poll(async () => {
    const card = (await page.getByTestId("highlight-card").boundingBox())!;
    return spans.evaluateAll((nodes, card) => nodes.every(node => {
      const b = node.getBoundingClientRect();
      return b.right <= card.x || b.left >= card.x + card.width ||
        b.bottom <= card.y || b.top >= card.y + card.height;
    }), card);
  }).toBe(true);
});

test("a bare line break keeps a focused card even with no printable glyph", async ({ page, app, project }) => {
  await writeFile(join(project.root, "main.tex"), paper);
  await openWorkspace(page, app);
  await openProject(page, project.root);
  const call = await highlightClient(page, project.id);
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+Home");
  await page.keyboard.press("End");
  await page.keyboard.press("Shift+ArrowRight");
  await page.keyboard.press("Control+Alt+m");
  await expect(page.getByTestId("highlight-comment")).toBeFocused();
  expect((await call("list_highlights")).highlights).toMatchObject([{ ranges: [{ selectedText: "\n" }] }]);
  await page.keyboard.press("Control+z");
  await expect.poll(async () => (await call("list_highlights")).highlights).toEqual([]);
});
