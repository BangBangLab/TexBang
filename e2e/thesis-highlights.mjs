// Optional local acceptance test. The template stays outside this repository.
// Run from the repository root with the unmodified 49-page master's example.
import assert from "node:assert/strict";
import { cpSync, existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join, resolve } from "node:path";
import { expect, chromium } from "@playwright/test";
import { startServer } from "./server.ts";
import { highlightClient, selectSource } from "./highlight-client.ts";
import { chromePath } from "./browser.ts";
import { openWorkspace } from "./session.ts";

const src = resolve(process.argv[2] ?? "");
assert(existsSync(join(src, "XJTU-thesis.cls")), "Pass the XJTU thesis sample directory");
const output = mkdtempSync(join(tmpdir(), "texbang-thesis-check-"));
console.log("Screenshots and text selections in", output);
const c1 = "Main_Spine/c1.tex", c2 = "Main_Spine/c2.tex";
const c4 = "Main_Spine/c4.tex";
const line = (file, n) => readFileSync(join(src, file), "utf8").split(/\r?\n/)[n-1];
const argument = (file, n, i) => [...line(file, n).matchAll(/\{([^{}]*)\}/g)][i][1];
const heading = (n, language = 0) => [c4, n, argument(c4, n, language)];
const paragraph = [c4, 5, line(c4, 5)];
const title = ["main.tex", 35, argument("main.tex", 35, 0)];
const cell = (file, n) => [file, n, line(file, n).split("&")[0].trim()];
const abs = "Main_Miscellaneous/abstract_chs.tex", glossary = "Main_Miscellaneous/glossary.tex";
const english = "Main_Miscellaneous/abstract_eng.tex";
const c6 = "Main_Spine/c6.tex";
const toc = '.thesis-contents a[href="#Ch4"]';
const footnote = line(c1, 108).split("，")[0];
const example = '[id="Ch1.S3.SS3.p3.1"]';
const cases = [
  // Each expectation comes from the editable manuscript. Neither the PDF
  // input rectangle nor the HTML target depends on the highlight response.
  ["chapter", 37, [67, 108, 530, 218], ['[id="Ch4"]>h2', '[id="Ch4.S1"]>h3'],
    [heading(3), paragraph, heading(7)]],
  ["paragraph", 37, [69, 148, 529, 185], '[id="Ch4.p1.1"]', [paragraph]],
  ["middle", 37, [145, 149, 206, 165], '[id="Ch4.p1.1"]', [[c4, 5, paragraph[2].slice(4, 9)]]],
  ["cover", 1, [123, 337, 474, 368], '[id="p1.2"]', [title]],
  ["committee", 5, [123, 204, 474, 234], '[id="p6.1"]', [title]],
  ["toc", 11, [70, 718, 527, 776], [toc, '.thesis-contents a[href="#Ch4.S2"]'],
    [heading(3), heading(7), heading(36)]],
  ["tocen", 13, [70, 716, 527, 774], [toc, '.thesis-contents a[href="#Ch4.S2"]'],
    [heading(3, 1), heading(7, 1), heading(36, 1)]],
  ["glossary", 15, [168, 151, 300, 168], '[id="Chx5.T1.2.1.2"]', [[glossary, 15, argument(glossary, 15, 1)]]],
  ["abstract", 7, [68, 147, 528, 259], '[id="Chx1.p1.1"]', [[abs, 6, line(abs, 6)]]],
  ["conclusion", 41, [68, 176, 529, 229], '[id="Ch6.S1.p1.1"]', [[c6, 7, [line(c6, 7), line(c6, 8)].join("\n")]]],
  ["cell", 30, [97, 131, 239, 174], '[id="Ch2.T1.4.2.1"]', [cell("Main_Spine/c2.tex", 188)]],
  ["appendixcell", 45, [97, 205, 239, 249], '[id="A2.T1.4.2.1"]', [cell("Main_Miscellaneous/appendix_b.tex", 11)]],
  ["abstract-title", 7, [270, 113, 325, 135], '#Chx1>h2', [[abs, 3, line(abs, 3)]]],
  ["english-title", 9, [252, 113, 344, 135], '#Chx2>h2', [[english, 2, line(english, 2)]]],
  ["thanks-title", 42, [270, 113, 325, 135], '#Chx6>h2', [["main.tex", 157, line("main.tex", 157)]]],
  ["decision-title", 47, [221, 113, 374, 135], '#Ax2>h2', [["main.tex", 177, line("main.tex", 177)]]],
  ["mixed", 22, [120, 549, 470, 565], '[id="Ch1.Thmproposition1.p1.1.1"]',
    [[c1, 232, line(c1, 232).trim()]]],
  ["radical", 22, [425, 551, 441, 564], '[id="Ch1.Thmproposition1.p1.m1"]',
    [[c1, 232, line(c1, 232).match(/\$[^$]+\$/)[0]]]],
  ["list-math", 29, [93, 254, 495, 268], '[id="Ch2.S2.I1.i3.p1.1"]',
    [[c2, 165, line(c2, 165).split("\\item ")[1]]]],
  ["footnote", 19, [96, 346, 300, 360], example, [[c1, 108, footnote]]],
  ["footnote-comma", 19, [96, 346, 308, 360], example, [[c1, 108, footnote+"，"]]],
  ["footnote-code", 19, [162, 348, 222, 360], example+" span:first-of-type",
    [[c1, 108, String.raw`\clist{\footnote{}}`]]],
  ["footnote-second", 19, [360, 348, 441, 360], example+" span:last-of-type",
    [[c1, 108, String.raw`\clist{\footnotetext{}}`]]],
  ["code-grey", 17, [99, 328, 172, 339], '[id="Ch1.S2.p2.1.1"]',
    [[c1, 15, line(c1, 15).split("表示")[0]]]],
  ["code-blue", 17, [99, 347, 172, 357], '[id="Ch1.S2.p3.1.1"]',
    [[c1, 17, line(c1, 17).split("表示")[0]]]],
  ["code-listing", 19, [123, 126, 195, 138], '[id="Ch1.S3.SS2.p2.1.1"]',
    [[c1, 89, String.raw`\clist{\textbf{text}}`]]],
  ["code-number", 20, [321, 171, 392, 183], '[id="Ch1.S4.SS1.p2.1.1"]',
    [[c1, 125, String.raw`\clist{\num{3.45d-4}}`]]],
  ["background", 17, [69, 173, 528, 253], ['[id="Ch1.S1.p1.1"]', '[id="Ch1.S1.p2.1"]'],
    [[c1, 7, line(c1, 7)], [c1, 9, line(c1, 9)]]],
  ["logo", 17, [355, 177, 386, 194], '[id="Ch1.S1.p1.1"] .ltx_LaTeX_logo', [[c1, 7, String.raw`\LaTeX`]]],
  ["emphasis", 17, [73, 196, 115, 211], '[id="Ch1.S1.p1.1"] em', [[c1, 7, String.raw`\emph{lshort}`]]],
];

const app = await startServer();
let browser;
try {
  const root = join(app.projects, "thesis-check");
  const exclude = new Set([".git", ".omnitex", ".nexttex", "build", "doc", "tests", "Main_Beamer", "main_beamer.tex"]);
  cpSync(src, root, { recursive: true, filter: name => !exclude.has(basename(name)) });
  browser = await chromium.launch({ executablePath: chromePath() });
  const page = await browser.newPage({ viewport: { width: 2440, height: 1280 } });
  await openWorkspace(page, app);
  const project = await page.request.post(app.base + "/api/projects", { data: { path: root } });
  assert(project.ok(), await project.text());
  const { id } = await project.json();
  await page.reload();
  await page.getByText("thesis-check", { exact: false }).first().click();
  const sheets = page.locator(".nx-page");
  const frame = page.frameLocator('[data-testid="html-document"]');
  const layer = page.getByTestId("highlight-layer");
  const boxes = page.getByTestId("highlight-box");
  const comment = page.getByTestId("highlight-comment");
  const save = (key, data) => writeFileSync(join(output, key + ".json"), JSON.stringify(data, null, 2));
  const format = async name => {
    console.log("Switching to", name);
    await page.getByRole("group", { name: "Preview format" }).getByRole("button", { name, exact: true }).click();
    const target = name === "PDF" ? sheets.nth(48) : frame.locator('[id="Ch4.p1.1"]');
    await target.waitFor({ state: "attached", timeout: 100_000 });
    if (name === "HTML")
      await expect.poll(() => target.evaluate(el => el.ownerDocument.fonts.status)).toBe("loaded");
  };
  await expect(sheets).toHaveCount(49, { timeout: 100_000 });
  const call = await highlightClient(page, id);
  const marks = async () => (await call("list_highlights")).highlights;
  const scroll = async el => {
    await el.evaluate(e => e.scrollIntoView({ block: "center", behavior: "instant" }));
    await expect(el).toBeInViewport();
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  };
  const position = async (mode, [key, n, [left, top, right, bottom], selectors]) => {
    if (mode === "PDF") {
      const sheet = sheets.nth(n-1);
      await scroll(sheet);
      await expect(sheet.locator("canvas").first()).toBeVisible();
      const b = await sheet.boundingBox(), x = b.width/595.28, y = b.height/841.89;
      return { x: b.x+left*x, y: b.y+top*y, width: (right-left)*x, height: (bottom-top)*y };
    }
    const elements = [selectors].flat().map(q => frame.locator(q).nth(key === "tocen" ? 1 : 0));
    await scroll(elements[0]);
    if (key === "middle" || key === "footnote" || key === "footnote-comma") {
      const el = elements[0], b = await el.boundingBox();
      const r = await el.evaluate((e, key) => {
        const range = e.ownerDocument.createRange();
        if (key === "middle") {
          range.setStart(e.firstChild, 4);
          range.setEnd(e.firstChild, 9);
        } else {
          const after = e.children[0].nextSibling;
          range.setStart(e.firstChild, 0);
          range.setEnd(after, after.textContent.indexOf("，") + Number(key.endsWith("comma")));
        }
        const rect = range.getBoundingClientRect(), base = e.getBoundingClientRect();
        return { dx: rect.x-base.x, dy: rect.y-base.y, width: rect.width, height: rect.height };
      }, key);
      // Overlap the leading quarter of the comma just as the PDF drag does.
      return { x: b.x+r.dx+1, y: b.y+r.dy+1, width: r.width+(key === "footnote" ? 3 : -2), height: r.height-2 };
    }
    const first = await elements[0].boundingBox(), last = await elements.at(-1).boundingBox();
    const inset = key.endsWith("cell") || key === "glossary" ? 3 : 0;
    return { x: first.x+inset, y: first.y+inset, width: Math.max(first.width, last.width)-2*inset,
      height: last.y+last.height-first.y-2*inset };
  };
  const shot = async (name, b) => {
    const area = await layer.boundingBox();
    const y = Math.max(area.y, b.y-55);
    await page.screenshot({ path: join(output, name + ".png"), animations: "disabled",
      clip: { x: area.x, width: area.width, y, height: Math.min(area.y+area.height, b.y+b.height+55)-y } });
  };
  const undo = async () => {
    await layer.focus();
    await page.keyboard.press("Control+z");
    await expect(boxes).toHaveCount(0);
    await expect.poll(marks).toEqual([]);
  };
  // Record the browser's own clock, excluding Playwright polling time.
  await page.evaluate(() => {
    document.addEventListener("pointerup", event => {
      if (event.target.closest?.('[data-testid="highlight-layer"]')) window.releasedAt = performance.now();
    }, true);
    document.addEventListener("focusin", event => {
      if (event.target.matches?.('[data-testid="highlight-comment"]'))
        window.commentDelay = Math.round(performance.now()-window.releasedAt);
    }, true);
  });
  const draw = async (mode, sample, suffix = "") => {
    const [key, , , , expected] = sample;
    const name = mode.toLowerCase() + "-" + key + suffix;
    const b = await position(mode, sample);
    await page.getByTestId("highlight-tool").click();
    await page.mouse.move(b.x, b.y);
    await page.mouse.down();
    await page.mouse.move(b.x+b.width, b.y+b.height, { steps: 16 });
    const draft = await page.locator(".nx-highlight-box[data-draft]").boundingBox();
    await shot(name + "-drag", b);
    await page.mouse.up();
    await expect(comment).toBeFocused({ timeout: 15_000 });
    await page.keyboard.press("Escape");
    await page.mouse.move(350, 65);
    await expect(boxes).toHaveCount(1);
    const drawn = await boxes.boundingBox();
    const selection = await marks();
    const commentMs = await page.evaluate(() => window.commentDelay);
    save(name, { draft, drawn, selection, commentMs });
    await shot(name + "-after", b);
    assert.equal(selection.length, 1);
    const ranges = selection[0].ranges;
    assert.deepEqual(ranges.map(r => [r.file, r.startLine, r.selectedText]), expected, name);
    if (key === "radical") assert.equal(ranges[0].element.type, "equation");
    if (key.endsWith("cell")) assert.equal(ranges[0].element.type, "table_cell");
    if (key === "cover" || key === "committee") assert.equal(ranges[0].element.appearance, key);
    for (const edge of ["x", "y", "width", "height"])
      assert(Math.abs(drawn[edge]-draft[edge]) < 1, name + " " + edge);
    console.log(name, "ok", commentMs, "ms to comment");
  };
  const cross = async (mode, target, sample) => {
    await draw(mode, sample);
    await format(target);
    const key = mode.toLowerCase() + "-to-" + target.toLowerCase() + "-" + sample[0];
    const b = await position(target, sample);
    await expect(boxes).toHaveCount(1);
    const box = await boxes.boundingBox();
    save(key, { expected: b, actual: box });
    await shot(key, b);
    // A box containing the right paragraph can also include an unrelated
    // heading above it. Check both edges in each direction. A centred
    // title may occupy less than the width of its HTML paragraph.
    assert(Math.abs(box.y-b.y) < 16, key + " top");
    assert(Math.abs(box.y+box.height-b.y-b.height) < 16, key + " bottom");
    const overlap = Math.min(box.x+box.width, b.x+b.width) - Math.max(box.x, b.x);
    assert(overlap > Math.max(box.width, b.width)*.55, key + " horizontal extent");
    if (/^(footnote|code-|logo)/.test(sample[0])) {
      assert(Math.abs(box.x-b.x) < 8, key + " left");
      assert(Math.abs(box.x+box.width-b.x-b.width) < 8, key + " right");
    }
    console.log(key, "ok");
    await undo();
  };
  // Start from the included source file and check both projections against
  // the physical page and DOM locations used by the reverse gestures.
  const tree = page.getByRole("tree");
  const folder = tree.locator('[data-path="Main_Spine"]');
  if (await folder.getAttribute("aria-expanded") !== "true") await folder.click();
  await tree.locator('[data-path="Main_Spine/c1.tex"]').click();
  await expect(page.getByTestId("editor-host")).toHaveAttribute("data-shown", c1);
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+f");
  await page.locator(".cm-search input[name=search]").fill("脚注可通过");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await page.keyboard.press("ArrowLeft");
  await scroll(page.locator(".cm-line").filter({ hasText: footnote }));
  await selectSource(page, footnote);
  await expect.poll(() => page.evaluate(() => window.getSelection().toString())).toBe(footnote);
  await page.keyboard.press("Control+Alt+m");
  await expect(comment).toBeFocused();
  const [literal] = await marks();
  assert.equal(literal.document, "main.tex");
  assert.deepEqual(literal.ranges.map(r => [r.file, r.startLine, r.selectedText]), [[c1, 108, footnote]]);
  save("source-footnote", literal);
  await page.getByTestId("editor-host").screenshot({ path: join(output, "source-footnote.png") });
  await page.keyboard.press("Escape");
  const footnoteCase = cases.find(c => c[0] === "footnote");
  for (const mode of ["PDF", "HTML"]) {
    if (mode === "HTML") await format(mode);
    const b = await position(mode, footnoteCase);
    await expect(boxes).toHaveCount(1, { timeout: 15_000 });
    const actual = await boxes.boundingBox();
    const key = "source-to-" + mode.toLowerCase();
    save(key, { expected: b, actual });
    await shot(key, b);
    assert(Math.abs(actual.x-b.x) < 8 && Math.abs(actual.x+actual.width-b.x-b.width) < 8);
    assert(Math.abs(actual.y-b.y) < 8 && Math.abs(actual.y+actual.height-b.y-b.height) < 8);
    console.log("source to", mode, "ok");
  }
  await undo();
  // Restore the main file before the edit checks. With a chapter active
  // the fast build can intentionally render only that chapter.
  await tree.locator('[data-path="main.tex"]').click();
  await expect(page.getByTestId("editor-host")).toHaveAttribute("data-shown", "main.tex");
  await format("PDF");
  for (const sample of cases) {
    await cross("PDF", "HTML", sample);
    await cross("HTML", "PDF", sample);
  }

  // The same Chinese title also prints on the cover. A change to it must
  // keep this mark on the committee page through a rebuild and Agent handoff.
  await draw("PDF", cases[4], "-edit");
  const revised = "新" + title[2].slice(1);
  await call("edit_file", { path: "main.tex", old_text: title[2], new_text: revised });
  await expect(sheets.nth(4).locator(".nx-text-layer")).toContainText(revised.slice(0, 5), { timeout: 90_000 });
  const [user] = await marks();
  assert.equal(user.ranges[0].selectedText, revised);
  await call("complete_highlight", { highlightId: user.id, expectedRevision: user.revision,
    replacements: [{ file: "main.tex", startLine: 35, endLine: 35, text: revised }] });
  await expect(boxes).toHaveAttribute("data-agent", "true");
  const b = await position("PDF", cases[4]);
  const green = await boxes.boundingBox();
  assert(Math.abs(green.y-b.y) < 20);
  await expect(sheets.nth(4).locator(".nx-page-layer")).toHaveCount(1);
  await shot("committee-agent", b);
  await position("PDF", cases[3]);
  await expect(boxes).toHaveCount(0);
  await format("HTML");
  // HTML may intentionally keep the last build visible until requested.
  const committee = frame.locator('[id="p6.1"]');
  if (!(await committee.textContent())?.includes(revised))
    await page.getByTestId("html-rebuild").click({ timeout: 100_000 });
  await expect(committee).toContainText(revised, { timeout: 100_000 });
  const rebuilt = await position("HTML", cases[4]);
  await expect(boxes).toHaveAttribute("data-agent", "true");
  const htmlGreen = await boxes.boundingBox();
  assert(Math.abs(htmlGreen.y-rebuilt.y) < 20);
  await shot("committee-agent-html", rebuilt);
  await page.getByTestId("highlight-accept-all").click();
  await expect.poll(marks).toEqual([]);

  // The revision gains a character. Compare the Agent outline with the
  // new PDF text layer, independent of the drag and the highlight map.
  await format("PDF");
  const sample = cases.find(c => c[0] === "footnote");
  await draw("PDF", sample, "-edit");
  const updated = footnote.replace("自动编号生成", "给脚注自动编号");
  await call("edit_file", { path: c1, old_text: footnote, new_text: updated });
  const printed = sheets.nth(18).locator(".nx-text-layer");
  await expect(printed).toContainText("给脚注自动编号", { timeout: 90_000 });
  const [edited] = await marks();
  assert.deepEqual(edited.ranges.map(r => r.selectedText), [updated]);
  await call("complete_highlight", { highlightId: edited.id, expectedRevision: edited.revision,
    replacements: [{ file: c1, startLine: 108, endLine: 108, text: updated }] });
  const row = await position("PDF", sample);
  await expect(boxes).toHaveAttribute("data-agent", "true");
  await expect(boxes).toHaveCount(1);
  const expected = await printed.evaluate(el => {
    const words = [...el.querySelectorAll("span")];
    const first = words.find(w => w.textContent === "脚注可通过");
    const last = words.find(w => w.textContent.startsWith("给脚注自动编号，"));
    const range = document.createRange();
    range.setStart(first.firstChild, 0);
    range.setEnd(last.firstChild, last.textContent.indexOf("，"));
    return range.getBoundingClientRect().toJSON();
  });
  const actual = await boxes.evaluate(el => el.getBoundingClientRect().toJSON());
  save("footnote-agent", { actual, expected });
  await shot("footnote-agent", row);
  for (const edge of ["left", "right", "top", "bottom"])
    assert(Math.abs(actual[edge]-expected[edge]) < 6, "revised footnote " + edge);
  await page.getByTestId("highlight-accept-all").click();
  await expect.poll(marks).toEqual([]);
  console.log(cases.length*2, "selections and format switches, edited title, inline code and Agent acceptance passed");
} finally {
  await browser?.close();
  await app.stop();
}
