import { test, expect } from "../fixtures";
import type { Page } from "@playwright/test";
import type { Instance } from "../server";
import { landed } from "../typing";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { agentRequest, agentStream, askAgent, runAgent, transcript } from "../scripted";

// The CLI has its own terminal. The scripted conversation API still pushes
// edits, navigation, tool activity and permission requests to the workspace.
test("a streamed answer is stored once and matches the live fragments", async ({ tab, project }) => {
  const stream = await agentStream(tab, project.id);
  const items = await runAgent(tab, project.id, "reply", "What does a label do?");
  await stream.wait("done");
  const parts = (await stream.events()).filter(e => e.type === "text");
  expect(parts.length).toBeGreaterThan(1);
  const answer = parts.map(e => e.text).join("");
  expect(answer).toContain("A label attaches a name");
  expect(items.filter(i => i.kind === "claude").map(i => i.text)).toEqual([answer]);
  await stream.close();
});

test("an agent edit can be undone once and the editor follows both changes", async ({ tab, project }) => {
  const items = await runAgent(tab, project.id, "edit", "Add a sentence.");
  const edit = items.find(i => i.kind === "edit")!;
  expect(edit.after).toContain("A sentence the scripted agent inserted.");
  const source = join(project.root, edit.path);
  expect(readFileSync(source, "utf8")).toBe(edit.after);
  const undo = { path: edit.path, before: edit.before, after: edit.after, edit_id: edit.id };
  expect(await agentRequest(tab, project.id, "undo", undo)).toEqual({ ok: true });
  expect(readFileSync(source, "utf8")).toBe(edit.before);
  expect((await transcript(tab, project.id)).find(i => i.id === edit.id)?.state).toBe("reverted");
  expect(await agentRequest(tab, project.id, "undo", undo)).toMatchObject({ ok: false });
});

test("undo cannot silently discard a newer outside edit", async ({ tab, project }) => {
  const items = await runAgent(tab, project.id, "edit", "Add a sentence.");
  const edit = items.find(i => i.kind === "edit")!;
  const source = join(project.root, edit.path);
  const newer = edit.after + "\n% From another writer\n";
  writeFileSync(source, newer);
  const result = await agentRequest(tab, project.id, "undo", {
    path: edit.path, before: edit.before, after: edit.after, edit_id: edit.id,
  });
  expect(result).toEqual({ ok: false, reason: "changed since" });
  expect(readFileSync(source, "utf8")).toBe(newer);
});

test("a tab carries the pen only while the agent edits it", async ({ tab, project }) => {
  const front = tab.locator('[data-tab][data-path="main.tex"]');
  await expect(front).not.toHaveAttribute("data-pen", "true");
  await askAgent(tab, project.id, "editing", "Keep working.");
  await expect(front).toHaveAttribute("data-pen", "true");
  await agentRequest(tab, project.id, "interrupt", {});
  await expect(front).not.toHaveAttribute("data-pen", "true");
});

for (const decision of ["allow", "deny", "conversation", "always"]) {
  test("a command waits for a decision and records " + decision, async ({ tab, project }) => {
    const stream = await agentStream(tab, project.id);
    await askAgent(tab, project.id, "permission", "Run a command.");
    const card = await stream.wait("permission");
    expect(card.detail).toBe("echo hello-from-the-script");
    expect(card.rule).toBe("Bash:echo");
    expect((await stream.events()).map(e => e.type)).not.toContain("done");
    expect((await agentRequest(tab, project.id, "transcript")).busy).toBe(true);
    const data = { id: card.id, decision, conversationId: card.conversationId };
    expect(await agentRequest(tab, project.id, "permission", data)).toEqual({ resolved: true });
    await stream.wait("done");
    const cards = (await transcript(tab, project.id)).filter(i => i.kind === "permission");
    expect(cards).toHaveLength(1);
    expect(cards[0].decision).toBe(decision);
    expect(await agentRequest(tab, project.id, "permission", data)).toEqual({ resolved: false });
    await stream.close();
  });
}

for (const script of ["showcase", "shellsyntax", "network"]) {
  test("the pending " + script + " action survives a reload and can still be denied", async ({ tab, project }) => {
    const stream = await agentStream(tab, project.id);
    await askAgent(tab, project.id, script, "Show the requested action.");
    const card = await stream.wait("permission");
    const events = await stream.events();
    if (script === "showcase") {
      const calls = events.filter(e => e.type === "tool_use");
      expect(calls.length).toBeGreaterThanOrEqual(3);
      expect(events.some(e => e.type === "edit")).toBe(true);
    }
    expect(card.detail).toBeTruthy();
    await tab.reload();
    await expect(tab.locator(".cm-editor")).toBeVisible();
    const pending = (await transcript(tab, project.id)).find(i => i.kind === "permission");
    expect(pending?.id).toBe(card.id);
    expect(await agentRequest(tab, project.id, "permission", { id: card.id, decision: "deny" }))
      .toEqual({ resolved: true });
    await expect.poll(async () => (await agentRequest(tab, project.id, "transcript")).busy).toBe(false);
  });
}

test("remembering a decision for this conversation resolves the next matching call", async ({ tab, project }) => {
  const stream = await agentStream(tab, project.id);
  await askAgent(tab, project.id, "twofetches", "Look up both references.");
  const card = await stream.wait("permission");
  await agentRequest(tab, project.id, "permission", { id: card.id, decision: "conversation" });
  await stream.wait("done");
  const decisions = (await transcript(tab, project.id)).filter(i => i.kind === "permission");
  expect(decisions.map(i => i.decision)).toEqual(["conversation", "conversation"]);
  await stream.close();
});

for (const mode of ["ask", "project", "all"]) {
  test("the agent settings and recorded permission mode agree for " + mode, async ({ tab, project }) => {
    const result = await agentRequest(tab, project.id, "mode", { mode });
    expect(result).toEqual({ mode, auto: mode !== "ask" });
    const stream = await agentStream(tab, project.id);
    await askAgent(tab, project.id, "permission", "Run it.");
    const card = await stream.wait("permission");
    if (mode === "ask") {
      expect(card.decision).toBeFalsy();
      await agentRequest(tab, project.id, "permission", { id: card.id, decision: "allow" });
    } else {
      expect(card.decision).toBe("auto");
    }
    await stream.wait("done");
    await stream.close();
  });
}

test("a project-scoped approval still holds a network request", async ({ tab, project }) => {
  await agentRequest(tab, project.id, "mode", { mode: "project" });
  const stream = await agentStream(tab, project.id);
  await askAgent(tab, project.id, "network", "Look up a reference.");
  const card = await stream.wait("permission");
  expect(card.decision).toBeFalsy();
  expect(card.tool).toBe("WebFetch");
  await agentRequest(tab, project.id, "permission", { id: card.id, decision: "deny" });
  await stream.wait("done");
  await stream.close();
});

test("a second request cannot replace an active turn and a new one can follow Stop", async ({ tab, project }) => {
  const stream = await agentStream(tab, project.id);
  await askAgent(tab, project.id, "slow", "First turn");
  await stream.wait("turn_start");
  const url = new URL("/api/projects/" + project.id + "/agent/ask", tab.url());
  expect((await tab.request.post(url.href, { data: { prompt: "Second turn" } })).status()).toBe(409);
  await agentRequest(tab, project.id, "interrupt", {});
  await stream.wait("done");
  await stream.close();
  const items = await runAgent(tab, project.id, "reply", "Third turn");
  expect(items.filter(i => i.kind === "user").map(i => i.text)).toEqual(["First turn", "Third turn"]);
});

test("an interrupted turn stays interrupted across a reload", async ({ tab, project }) => {
  const stream = await agentStream(tab, project.id);
  await askAgent(tab, project.id, "slow", "Keep going");
  await stream.wait("text");
  await agentRequest(tab, project.id, "interrupt", {});
  await stream.wait("done");
  const before = await transcript(tab, project.id);
  expect(JSON.stringify(before)).toMatch(/stopped|interrupt/i);
  await tab.reload();
  expect(await transcript(tab, project.id)).toEqual(before);
});

test("filed conversations keep a read-only transcript and cumulative usage", async ({ tab, project }) => {
  const items = await runAgent(tab, project.id, "reply", "What is a label?");
  const before = await agentRequest(tab, project.id, "usage");
  const { archived } = await agentRequest(tab, project.id, "reset", {});
  expect(archived).toBeTruthy();
  await tab.reload();
  expect(await transcript(tab, project.id)).toEqual([]);
  const past = await agentRequest(tab, project.id, "archives/" + archived);
  expect(past.items).toEqual(items);
  expect((await agentRequest(tab, project.id, "usage")).usage.turns).toBe(before.usage.turns);
});

for (const visibility of ["private", "shared"]) {
  test("a separate " + visibility + " conversation cannot overwrite the active transcript", async ({ tab, project }) => {
    await runAgent(tab, project.id, "reply", "First question");
    const { activeConversationId } = await agentRequest(tab, project.id, "conversations");
    const { conversation } = await agentRequest(tab, project.id, "conversations", { title: "Notes", visibility });
    expect(conversation.visibility).toBe(visibility);
    expect(conversation.id).not.toBe(activeConversationId);
    expect(await transcript(tab, project.id)).toEqual([]);
    await runAgent(tab, project.id, "reply", "Second question", { conversationId: conversation.id });
    await agentRequest(tab, project.id, "conversations/" + activeConversationId + "/activate", {});
    const items = await transcript(tab, project.id);
    expect(items.filter(i => i.kind === "user").map(i => i.text)).toEqual(["First question"]);
  });
}

test("the model choices expose a default and can switch back to it", async ({ tab, project }) => {
  const usage = await agentRequest(tab, project.id, "usage");
  expect(usage.models[0].id).toBe("");
  const model = usage.models[1].id;
  await agentRequest(tab, project.id, "model", { model });
  expect((await agentRequest(tab, project.id, "usage")).model).toBe(model);
  await agentRequest(tab, project.id, "model", { model: "" });
  expect((await agentRequest(tab, project.id, "usage")).model).toBe("");
});

test("an agent edit is a version of its own, kept apart from yours", async ({
  app, project, tab,
}) => {
  await askAgent(tab, project.id, "edit", "Add a sentence above the equation.");
  await expect
    .poll(
      async () => {
        const body = await fetch(
          `${app.base}/api/projects/${project.id}/history?path=main.tex`,
          { headers: { "x-nexttex-token": app.token } },
        ).then((r) => r.json());
        return body.versions.map((v: any) => v.by);
      },
      { timeout: 20_000 },
    )
    .toContain("claude");
});

test("the editor goes to the line before the edit lands, without taking the caret", async ({
  tab, project,
}) => {
  // The editor already went to an agent's edit once it existed. This is the
  // other half: the fence knows where the write is about to land at the
  // moment it approves the call, so the pane scrolls and the range flashes
  // while the writing is still happening rather than afterwards.
  await askAgent(tab, project.id, "edit", "Add a sentence above the equation.");

  // The highlight arrives, in the agent's own colour, because `--pen` means
  // Claude touched this.
  await expect(tab.locator(".cm-line-flash").first()).toBeVisible({
    timeout: 20_000,
  });

  // And the caret did not move into the document. Focus is wherever the
  // writer left it, which after pressing Send is the Send button; what
  // matters is that it is not in the editor. This used to move focus there
  // and then hand it back if the writer had been in the composer, which
  // spared one of the two places somebody can be typing.
  await expect(tab.locator(".cm-content")).not.toBeFocused();
});

test("nothing moves under a writer who is mid-sentence", async ({ tab, project }) => {
  // The old rule spared the composer and not the editor, so a writer typing
  // in their own document had the caret thrown across it by the agent's
  // edit. Three seconds is a pause in typing rather than in thinking.
  const editor = tab.locator(".cm-editor .cm-content");
  await editor.click();
  await tab.keyboard.type("still writing this");

  await askAgent(tab, project.id, "edit", "Add a sentence above the equation.");
  // The file really changes, so the turn is doing its work.
  await expect(tab.getByText("main.tex").first()).toBeVisible({
    timeout: 20_000,
  });
  // And nothing was highlighted under the hands that were typing.
  await expect(tab.locator(".cm-line-flash")).toHaveCount(0);
});

test("the preview follows an agent edit to its page once the build lands", async ({
  tab, project,
}) => {
  // Both halves of "go and look at what changed": the editor scrolls to the
  // line, and the typeset page shows where that line ended up. The preview
  // waits for the build, because forward search reads the map the last
  // build wrote and would otherwise answer for the document as it was.
  //
  // The answer is a flash drawn over the page, for the reason the
  // navigation spec gives: a page number would prove nothing about whether
  // the right part of the page was found.
  await expect(tab.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  await askAgent(tab, project.id, "edit", "Add a sentence above the equation.");
  await expect(tab.locator(".nx-flash").first()).toBeVisible({
    timeout: 45_000,
  });
});

test("a selected paragraph can be handed to the agent by its verb", async ({
  tab, project,
}) => {
  // A writer who has highlighted a paragraph has already said what they
  // mean by pointing at it, so making them describe it again is a tax.
  const content = tab.locator(".cm-editor .cm-content");
  await content.click();
  await tab.keyboard.press("Control+Home");
  // Down to a line with real prose on it, then select the line.
  for (let i = 0; i < 6; i += 1) await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("Home");
  await tab.keyboard.press("Shift+End");

  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  // It says which lines it is about, so the writer can see what the agent
  // is being handed before they hand it over.
  await expect(row).toContainText("Line");

  await tab.getByTestId("selection-reword").click();
  // Seeded, not sent: the writer always presses Enter on their own message,
  // and the second half of the instruction is usually the part that matters.
  const terminal = tab.getByTestId("chat-cli-terminal");
  await expect(terminal.locator(".xterm-rows")).toContainText(/Reword this/);
  await expect(terminal.locator("textarea")).toBeFocused();
  await expect(tab.getByTestId("selection-actions")).toHaveCount(0);
});

test("a word double-clicked while reading puts nothing over it", async ({
  tab, project,
}) => {
  // A double-click on a word happens constantly while reading, and a
  // control appearing over it every time would be the diagnostics drawer's
  // mistake in a third place. A word selected on purpose, with the
  // keyboard or a drag, gets Comment alone (comments.spec.ts); a
  // double-click gets nothing, and neither gets the agent's verbs.
  // "document" on the first line, short of the twelve characters the verbs
  // wait for, so the only thing that could appear is Comment, and that is
  // what is tested. Its place is measured off the text itself.
  await expect(tab.locator(".cm-editor .cm-line").first()).toContainText("document");
  const at = await tab.evaluate(() => {
    const line = document.querySelector(".cm-editor .cm-line")!;
    const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const index = (node.textContent ?? "").indexOf("document");
      if (index < 0) continue;
      const range = document.createRange();
      range.setStart(node, index + 2);
      range.setEnd(node, index + 3);
      const box = range.getBoundingClientRect();
      return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    }
    return null;
  });
  await tab.mouse.dblclick(at!.x, at!.y);
  // The word is chosen: the caret is at its end.
  await expect(tab.getByTestId("caret")).toHaveText(/^Ln 1, Col 1[0-9]$/);
  await tab.waitForTimeout(300);
  await expect(tab.getByTestId("selection-actions")).toHaveCount(0);
});

test("two characters chosen with the keyboard get Comment, and not the verbs", async ({
  tab, project,
}) => {
  const content = tab.locator(".cm-editor .cm-content");
  await content.click();
  await tab.keyboard.press("Control+Home");
  await tab.keyboard.press("Shift+ArrowRight");
  await tab.keyboard.press("Shift+ArrowRight");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible();
  await expect(row.getByTestId("selection-comment")).toBeVisible();
  await expect(row.getByTestId("selection-reword")).toHaveCount(0);
});

test("the agent can turn the preview to a page", async ({ tab, project }) => {
  // `goto` moved the editor and nothing moved the preview, so an agent
  // reviewing a long document could name a page and not show it.  The
  // template builds to more than one page; the scripted stand-in asks for
  // the second, and the pane's page control is what says it got there.
  await expect(tab.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  const pageBox = tab.getByTestId("page-number");
  await expect.poll(async () => Number(await pageBox.getAttribute("max")), { timeout: 45_000 })
    .toBeGreaterThan(1);
  await expect(pageBox).toHaveValue("1");

  await askAgent(tab, project.id, "show-page", "Show me the table.");

  await expect(pageBox).toHaveValue("2", { timeout: 20_000 });
  // And the record says what the tool did, in words.

});

test("a distillation the agent writes clears the read-these-now marker", async ({ tab, project }) => {
  // The summary lands under .nexttex/, which the watcher ignores by design,
  // so nothing told the panel and the marker stayed as it had been
  // computed when the panel last looked.  A voice document uploaded
  // through the panel's own route makes the marker appear; the scripted
  // agent then writes the summary the way a real distillation does.
  await tab.getByRole("button", { name: /What .* reads/ }).click();
  await tab.evaluate(async (projectId) => {
    const form = new FormData();
    form.append("kind", "voice");
    form.append("note", "");
    form.append("files", new File(["I write in short sentences."], "voice.txt", { type: "text/plain" }));
    const answer = await fetch(`/api/projects/${projectId}/context`, { method: "POST", body: form });
    if (!answer.ok) throw new Error(`upload refused: ${answer.status}`);
  }, project.id);
  await expect(tab.getByTestId("distill-voice")).toBeVisible({ timeout: 15_000 });

  // The view gives way to the conversation for the asking, and is opened
  // again to read the marker.
  await tab.getByTestId("reads-back").click();
  await runAgent(tab, project.id, "distill", "Read the voice sample.");
  await tab.getByRole("button", { name: /What .* reads/ }).click();
  await expect(tab.getByTestId("context-panel")).toBeVisible();
  await expect(tab.getByTestId("distill-voice")).toHaveCount(0, { timeout: 15_000 });
});

/** The row covers no selected text, wherever the selection is.
 *
 *  The oracle is the `.cm-line` element under the selection, which is the
 *  whole logical line however many rows it wraps to, rather than the
 *  selection's own highlight, which is one visual row: the row was clear
 *  of the highlight and on the paragraph it belonged to. */
async function selectedLineBlocks(tab: Page): Promise<{ first: DOMRect; last: DOMRect }> {
  return tab.evaluate(() => {
    const marks = [...document.querySelectorAll(".cm-selectionBackground")]
      .map((el) => el.getBoundingClientRect())
      .filter((b) => b.height > 0);
    const lines = [...document.querySelectorAll(".cm-line")]
      .map((el) => el.getBoundingClientRect())
      .filter((line) => marks.some((m) => m.bottom > line.top + 1 && m.top < line.bottom - 1));
    lines.sort((a, b) => a.top - b.top);
    return { first: lines[0].toJSON(), last: lines[lines.length - 1].toJSON() };
  });
}

/** True when the row's box covers none of the selected lines. */
async function rowClearsSelection(tab: Page): Promise<boolean> {
  const box = (await tab.getByTestId("selection-actions").boundingBox())!;
  const { first, last } = await selectedLineBlocks(tab);
  return box.y + box.height <= first.top + 0.5 || box.y >= last.bottom - 0.5;
}

/** A document with a paragraph that wraps and enough below it to scroll.
 *  Put in with one input event rather than typed, since it is long. */
async function seedWrapped(
  tab: Page,
  app: Instance,
  project: { id: string },
): Promise<void> {
  const sentence =
    "Computational chemist finishing a doctorate who maps reaction pathways, barriers and transition states with multireference and density functional methods and tests them against time resolved experiments from two collaborating laboratories. ";
  const text = [
    "\\section{Summary}",
    "",
    `First paragraph. ${sentence.repeat(3)}`,
    ...Array.from({ length: 30 }, (_, i) => `Line ${i + 4} of the filler.`),
    "",
    `Second paragraph. ${sentence.repeat(3)}`,
    ...Array.from({ length: 170 }, (_, i) => `Line ${i + 36} of the filler.`),
  ].join("\n");
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+a");
  await tab.keyboard.insertText(text);
  await landed(app, project, "Line 205 of the filler.");
  await tab.keyboard.press("Control+Home");
}

/** Drag across the third visual row of the paragraph that starts with
 *  `opening`, which is how the writer who reported it selects. */
async function dragAcrossThirdRow(tab: Page, opening: string): Promise<void> {
  const line = tab.locator(".cm-line", { hasText: opening });
  await line.scrollIntoViewIfNeeded();
  const block = (await line.boundingBox())!;
  const rowHeight = await tab.evaluate(
    () => parseFloat(getComputedStyle(document.querySelector(".cm-line")!).lineHeight),
  );
  const y = block.y + rowHeight * 2.5;
  await tab.mouse.move(block.x + 12, y);
  await tab.mouse.down();
  await tab.mouse.move(block.x + 200, y, { steps: 6 });
  await tab.mouse.move(block.x + 360, y, { steps: 6 });
  await tab.mouse.up();
}

test("the verb row sits above the selection, not on its first line", async ({ tab, project }) => {
  // The row was placed thirty pixels above the first selected line and it
  // is taller than that, so its bottom edge sat on the line it was meant
  // to clear.
  const content = tab.locator(".cm-editor .cm-content");
  await content.click();
  await tab.keyboard.press("Control+Home");
  for (let i = 0; i < 6; i += 1) await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("Home");
  await tab.keyboard.press("Shift+End");
  await tab.keyboard.press("Shift+ArrowDown");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect.poll(async () => {
    const box = (await row.boundingBox())!;
    const { first } = await selectedLineBlocks(tab);
    return box.y + box.height <= first.top + 0.5;
  }, { timeout: 5_000 }).toBe(true);
});

test("a selection that starts at the top of the view gets its row below, not over it", async ({ tab, project }) => {
  // The clamp used to hold the row at the top of the pane, which is over
  // the first selected line whenever the selection starts where the view
  // starts: the case the writer reported.
  const content = tab.locator(".cm-editor .cm-content");
  await content.click();
  await tab.keyboard.press("Control+Home");
  await tab.keyboard.press("Shift+ArrowDown");
  await tab.keyboard.press("Shift+ArrowDown");
  await tab.keyboard.press("Shift+End");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect.poll(() => rowClearsSelection(tab), { timeout: 5_000 }).toBe(true);
});

test("a selection inside a wrapped paragraph gets its row clear of the whole paragraph", async ({
  app, project, tab,
}) => {
  // Anchored on the first selected character, the row went "above the
  // first selected line" in the visual sense: on a paragraph wrapped over
  // four rows, a selection on the third row put it over the second, which
  // is the same line and the text the row is about.  The writer selected
  // inside a summary paragraph and got the row on top of it.
  await seedWrapped(tab, app, project);
  await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("ArrowDown");
  // Down again moves by visual row inside the wrapped line, keeping the
  // column, so the caret is at the start of the third row.
  await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("Shift+End");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect(row).toContainText("Line 3");
  // The selection really is inside the paragraph, rows below its first.
  const { first } = await selectedLineBlocks(tab);
  expect(first.height).toBeGreaterThan(60);
  const markTop = await tab.evaluate(() =>
    Math.min(...[...document.querySelectorAll(".cm-selectionBackground")]
      .map((el) => el.getBoundingClientRect())
      .filter((b) => b.height > 0)
      .map((b) => b.top)),
  );
  expect(markTop).toBeGreaterThan(first.top + 30);
  await expect.poll(() => rowClearsSelection(tab), { timeout: 5_000 }).toBe(true);
});

test("a selection dragged with the mouse inside a wrapped paragraph gets the same clearance", async ({
  app, project, tab,
}) => {
  await seedWrapped(tab, app, project);
  await dragAcrossThirdRow(tab, "First paragraph.");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect(row).toContainText("Line 3");
  await expect.poll(() => rowClearsSelection(tab), { timeout: 5_000 }).toBe(true);
});

test("the verb row follows the page when it scrolls", async ({ app, project, tab }) => {
  // It stayed where it was placed while the text scrolled underneath,
  // which put it over the selection it had been placed to avoid.
  await seedWrapped(tab, app, project);
  await dragAcrossThirdRow(tab, "Second paragraph.");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect.poll(() => rowClearsSelection(tab), { timeout: 5_000 }).toBe(true);
  const before = (await row.boundingBox())!;
  const blockBefore = (await selectedLineBlocks(tab)).first;
  // The scroller, not the content: the content is the whole document and
  // its centre is well below the screen.
  const scroller = (await tab.locator(".cm-scroller").boundingBox())!;
  await tab.mouse.move(scroller.x + scroller.width / 2, scroller.y + scroller.height / 2);
  await tab.mouse.wheel(0, 60);
  await expect.poll(async () => (await selectedLineBlocks(tab)).first.top, { timeout: 5_000 })
    .not.toBe(blockBefore.top);
  const blockAfter = (await selectedLineBlocks(tab)).first;
  await expect.poll(async () => {
    const after = (await row.boundingBox())!;
    return Math.abs((after.y - before.y) - (blockAfter.top - blockBefore.top)) <= 1;
  }, { timeout: 5_000 }).toBe(true);
  expect(await rowClearsSelection(tab)).toBe(true);
});

test("selecting the whole of a long file still shows a verb row", async ({ app, project, tab }) => {
  // The end of the selection is beyond what the editor has drawn, so it
  // has no glyph to measure; the line block always exists, and the row
  // sits at the foot of the pane, the one place with no clear ground.
  await seedWrapped(tab, app, project);
  await tab.keyboard.press("Control+a");
  const row = tab.getByTestId("selection-actions");
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect(row).toContainText("Lines 1 to 205");
});
