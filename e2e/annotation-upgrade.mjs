// Run with the previous release checkout (including its built frontend).
// Each pass starts a new real process. Only the temporary data home survives.
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { chromium, expect } from "@playwright/test";
import { chromePath } from "./browser.ts";
import { startServer, seedProject } from "./server.ts";
import { highlightClient, selectSource } from "./highlight-client.ts";
import { openWorkspace } from "./session.ts";

if (!process.argv[2]) throw new Error("Supply the built v1.4.0 checkout");
const previous = resolve(process.argv[2]);
assert(existsSync(join(previous, "frontend/dist/index.html")));
const home = mkdtempSync(join(tmpdir(), "texbang-annotation-upgrade-"));
const data = join(home, "data");
const projects = join(home, "projects");
const config = join(home, "config");
for (const folder of [data, config, projects]) mkdirSync(folder);
const env = { OMNITEX_ROOT: home, XDG_DATA_HOME: data, XDG_CONFIG_HOME: config };
const browser = await chromium.launch({ executablePath: chromePath() });
const name = "annotation-upgrade";
let project, oldThreads, oldMarks;

async function phase(checkout, run) {
  const app = await startServer(env, { checkout, existingAdmin: !checkout });
  const page = await browser.newPage({ viewport: { width: 1650, height: 980 } });
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  try {
    if (checkout) {
      project = await seedProject({ ...app, projects }, name);
      writeFileSync(join(project.root, "main.tex"), String.raw`\documentclass{article}
% 📝 旧版中文批注
\begin{document}
First measurement. Second observation.
Two approaches to precision.
\end{document}
`);
    }
    await openWorkspace(page, app);
    await page.getByText(name, { exact: false }).first().click();
    await expect(page.locator(".cm-content")).toContainText("First measurement");
    const path = app.base + "/api/projects/" + project.id + "/comments";
    const threads = async () => (await (await page.request.get(path)).json()).threads;
    const call = await highlightClient(page, project.id);
    const marks = async () => (await call("list_highlights")).highlights;
    await run(page, threads, marks, call, path);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(app.output().split("\n").slice(-12).join("\n"));
    throw error;
  } finally {
    await page.close();
    await app.stop();
  }
}

try {
  await phase(previous, async (page, threads, marks, call, path) => {
    for (const [text, body] of [["旧版中文批注", "Check the Chinese"], ["measurement", "Discuss units"]]) {
      await selectSource(page, text);
      await page.getByTestId("selection-comment").click();
      const composer = page.getByTestId("comment-composer");
      await composer.getByRole("textbox", { name: "Comment" }).fill(body);
      if (text === "measurement") {
        await composer.getByTestId("comment-suggest").click();
        await composer.getByTestId("comment-suggestion").fill("result");
      }
      await page.keyboard.press("Control+Enter");
      await expect(composer).toHaveCount(0);
    }
    const [first] = await threads();
    for (const [op, data] of [["reply", { body: "Keep the original." }], ["resolve", { resolved: true }]]) {
      expect((await page.request.post(path + "/" + first.id + "/" + op, { data })).ok()).toBe(true);
    }
    oldThreads = await threads();
    expect(oldThreads).toHaveLength(2);
    expect(oldThreads[0].resolved.at).toBeTruthy();
    expect(oldThreads[1].suggestion).toBe("result");
    for (const text of ["observation", "precision"]) {
      await page.getByTestId("highlight-tool").click();
      await selectSource(page, text);
      const note = page.getByTestId("highlight-comment");
      await expect(note).toBeFocused();
      await note.fill("Revise " + text);
      await page.keyboard.press("Escape");
      await expect.poll(async () => (await marks()).at(-1)?.comment).toBe("Revise " + text);
    }
    const second = (await marks())[1];
    await call("complete_highlight", { highlightId: second.id, expectedRevision: second.revision,
      replacements: [{ file: "main.tex", startLine: 5, endLine: 5 }], comment: "Rewritten." });
    oldMarks = await marks();
    expect(oldMarks).toHaveLength(2);
    console.log("Seeded the previous release with two Yjs threads and two SQLite highlights.");
  });

  await phase(undefined, async (page, threads, marks, call, path) => {
    const all = await threads();
    expect(all).toHaveLength(4);
    for (const old of oldThreads) {
      const imported = all.find(t => t.id === old.id);
      expect(imported).toMatchObject({ purpose: "discussion", quote: old.quote, detached: false,
        status: old.resolved.at ? "resolved" : "open", suggestion: old.suggestion });
      expect(imported.messages.map(m => [m.id, m.peer, m.name, m.body, m.at])).toEqual(
        old.messages.map(m => [m.id, m.peer, m.name, m.body, m.at]));
    }
    expect((await marks()).map(m => [m.id, m.revision, m.comment])).toEqual(
      oldMarks.map(m => [m.id, m.revision, m.comment]));
    expect((await call("list_highlights", { author: "user" })).highlights).toHaveLength(1);
    await expect(page.locator('.cm-content [data-purpose="discussion"]').first()).toBeVisible();
    await expect(page.getByTestId("highlight-accept-all")).toBeEnabled({ timeout: 30_000 });
    await page.getByTestId("highlight-accept-all").click();
    await expect.poll(marks).toHaveLength(1);
    expect((await page.request.delete(path + "/" + oldThreads[0].id)).ok()).toBe(true);
    await expect.poll(threads).toHaveLength(3);
    console.log("Verified Unicode anchors, message IDs, participants, suggestions, filters and archive.");
  });

  await phase(undefined, async (page, threads, marks) => {
    const current = await threads();
    expect(current).toHaveLength(3);
    expect(current.some(t => t.id === oldThreads[0].id)).toBe(false);
    expect(current.find(t => t.id === oldMarks[1].id)?.status).toBe("resolved");
    expect(await marks()).toHaveLength(1);
    await page.getByTestId("bar-comments").click();
    await page.locator('[data-thread="' + oldThreads[1].id + '"]').getByTestId("comment-row-open").click();
    await page.getByTestId("comment-accept").click();
    await expect(page.locator(".cm-content")).toContainText("First result.");
    await expect.poll(async () => (await threads()).filter(t => t.resolved.accepted)).toHaveLength(1);
    console.log("Restart preserved deletion and resolution. The imported suggestion applied to the original words.");
  });
} finally {
  await browser.close();
  rmSync(home, { recursive: true, force: true });
}
