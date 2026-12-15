import { openWorkspace } from "../session";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Locator, Page } from "@playwright/test";
import { test, expect, openFolders, openProject } from "../fixtures";
import { measure, tooFaint } from "../contrast";
import { png } from "../png";

/** Every menu, popup and floating panel, read.
 *
 *  The writer asked for an audit of text visibility in every menu, after
 *  typing into the editor's find box and seeing nothing.  An audit that
 *  is done once is a report; this one is a spec, so the next surface
 *  that draws ink the colour of its ground fails a check rather than
 *  waiting to be noticed.
 *
 *  Each surface is opened the way a person opens it and measured with
 *  `e2e/contrast.ts`, which composites the colour actually painted behind
 *  each run of text.  The floor is 4.5:1, WCAG's for ordinary text, and
 *  the app's own tightest pair (`--ink-3` on `--surface-3`) clears it at
 *  4.55.  Three pairings, because the app has two palettes that can be
 *  mixed: the shell's theme and the editor page's, and a surface that
 *  lives inside the editor host takes the page's palette while one that
 *  floats over it takes the shell's.  The find box failed in exactly one
 *  of them.  There were four while a light shell could hold a dark page;
 *  that ground went with the overhaul.
 *
 *  A surface that cannot be reached in a run is reported rather than
 *  skipped: a missing menu is a broken recipe, and a recipe that has
 *  silently stopped opening anything measures nothing and passes.
 */

const FLOOR = 4.5;

type Pairing = {
  name: string;
  shell: "light" | "dark";
  /** The editor page's own palette, or `match` for the shell's. */
  page: "match" | "white";
};

const PAIRINGS: Pairing[] = [
  { name: "dark shell", shell: "dark", page: "match" },
  { name: "light shell", shell: "light", page: "match" },
  { name: "dark shell, white page", shell: "dark", page: "white" },
];

type Surface = {
  name: string;
  /** Open it and hand back what to measure. */
  open: (tab: Page) => Promise<Locator>;
  /** Put it away.  Escape, unless the surface needs something else. */
  close?: (tab: Page) => Promise<void>;
};

const esc = async (tab: Page) => {
  await tab.keyboard.press("Escape");
};

/** Open a row's `⋯` menu and pick an item from it. */
/** The Files drawer, whatever the drawer was showing: a second press on
 *  its icon would fold it, so the press is only made when it is not
 *  showing already. */
async function filesDrawer(tab: Page) {
  const drawer = tab.getByTestId("drawer");
  const showing =
    (await drawer.count()) > 0 && (await drawer.getAttribute("data-drawer")) === "files";
  if (!showing) await tab.getByTestId("bar-files").click();
  await tab.locator('[role="tree"]').waitFor();
}

/** A drawer on the bar, opened whatever the drawer was showing, for the
 *  same reason as `filesDrawer`. */
async function drawer(tab: Page, id: string) {
  const shown = tab.getByTestId("drawer");
  const showing = (await shown.count()) > 0 && (await shown.getAttribute("data-drawer")) === id;
  if (!showing) await tab.getByTestId(`bar-${id}`).click();
  await expect(shown).toHaveAttribute("data-drawer", id);
}

async function rowMenu(tab: Page, path: string, item?: string): Promise<Locator> {
  await filesDrawer(tab);
  const menu = tab.getByTestId("file-menu");
  // A menu left open by the surface before, on this row or another, would
  // be toggled shut by the click that means to open this one.
  if (await menu.isVisible()) {
    await tab.keyboard.press("Escape");
    await expect(menu).toHaveCount(0);
  }
  const row = tab.locator(`[role="tree"] [data-path="${path}"]`);
  await row.hover();
  await row.getByLabel(`Actions for ${path.split("/").pop()}`).click();
  await menu.waitFor();
  if (item) await menu.getByRole("button", { name: item, exact: true }).click();
  return menu;
}

const SURFACES: Surface[] = [
  {
    name: "the app at rest",
    open: async (tab) => tab.locator("body"),
    close: async () => undefined,
  },
  {
    name: "the 16-theme gallery popover",
    open: async (tab) => {
      await tab.getByTestId("theme-switcher").click();
      const panel = tab.getByTestId("theme-popover");
      await panel.waitFor();
      return panel;
    },
    close: esc,
  },
  {
    // A drawer peeked at over the docked one: the drawer's own surface on
    // the float shadow, over the source, with no scrim.
    name: "the History drawer peeked at over the panes",
    open: async (tab) => {
      await tab.mouse.move(700, 450);
      await tab.getByTestId("bar-history").hover();
      const peek = tab.getByTestId("drawer-peek");
      await expect(peek).toHaveAttribute("data-drawer", "history");
      await tab.waitForTimeout(300);
      return peek;
    },
    close: async (tab) => {
      await tab.keyboard.press("Escape");
      await tab.mouse.move(700, 450);
      await expect(tab.getByTestId("drawer-peek")).toHaveCount(0);
    },
  },
  {
    name: "the source tab menu",
    open: async (tab) => {
      // From the tree, since the strip overflows and the tab may be in
      // the hidden list; the tab in front is always drawn.
      await tab.locator('[role="tree"] [data-path="main.tex"]').click();
      const front = tab.locator('[data-tab][data-path="main.tex"]');
      await expect(front).toBeVisible();
      await front.click({ button: "right" });
      return tab.getByTestId("tab-menu");
    },
  },
  {
    name: "the preview tab menu",
    open: async (tab) => {
      await tab.getByTestId("preview-tab-main.tex").click({ button: "right" });
      return tab.getByTestId("preview-tab-menu");
    },
  },
  {
    name: "the hidden tabs menu",
    open: async (tab) => {
      const hidden = tab.getByTestId("tabs-hidden");
      await expect(hidden).toBeVisible({ timeout: 10_000 });
      await hidden.click();
      return tab.getByTestId("tabs-hidden-menu");
    },
  },
  {
    name: "the preview strip's + menu",
    open: async (tab) => {
      await tab.getByTestId("add-preview").click();
      return tab.getByTestId("preview-menu");
    },
  },
  {
    name: "the file row menu",
    open: async (tab) => rowMenu(tab, "main.tex"),
  },
  {
    name: "the typeset page's menu",
    open: async (tab) => {
      const canvas = tab.locator(".nx-page canvas:visible").first();
      await canvas.waitFor({ timeout: 45_000 });
      // The first page drawn is not always on screen: the pane follows
      // the caret, and a sweep that had scrolled it right-clicked at
      // y = -469, above the window, where nothing opens. Twice in thirty
      // runs on 8 November 2026, with the trace read.
      await canvas.scrollIntoViewIfNeeded();
      const box = (await canvas.boundingBox())!;
      await tab.mouse.click(box.x + box.width / 2, box.y + box.height * 0.35, { button: "right" });
      return tab.getByTestId("pdf-context-menu");
    },
  },
  {
    name: "the tree's root menu",
    open: async (tab) => {
      await filesDrawer(tab);
      // Its foot, under the last row, which is the empty space.
      const tree = tab.locator('[role="tree"]');
      const box = (await tree.boundingBox())!;
      await tree.click({ button: "right", position: { x: 40, y: box.height - 8 } });
      return tab.getByTestId("tree-root-menu");
    },
  },
  {
    name: "the file row menu, asking about deleting history",
    open: async (tab) => {
      await rowMenu(tab, "main.tex", "Delete version history…");
      await tab.getByTestId("purge-confirm").waitFor();
      return tab.getByTestId("file-menu");
    },
  },
  {
    name: "Move to…",
    open: async (tab) => {
      await rowMenu(tab, "main.tex", "Move to…");
      return tab.getByTestId("move-to");
    },
  },
  {
    name: "the card beside an image's row",
    open: async (tab) => {
      await filesDrawer(tab);
      await openFolders(tab, "figures/plot.png");
      await tab.locator('[role="tree"] [data-path="figures/plot.png"]').hover();
      const card = tab.getByTestId("file-card");
      await expect(card).toBeVisible({ timeout: 5_000 });
      await expect(card.locator("img")).toBeVisible();
      return card;
    },
    close: async (tab) => {
      await tab.locator('[role="tree"] [data-path="main.tex"]').hover();
      await expect(tab.getByTestId("file-card")).toHaveCount(0);
    },
  },
  {
    name: "the card over a cross-reference",
    open: async (tab) => {
      // The editor's hover card, placed by `hover-card.ts` inside the
      // editor rather than by CodeMirror's tooltip layer, so it has to
      // be listed here to be measured and swept.
      const point = await tab.evaluate(async () => {
        const find = () => [...document.querySelectorAll(".cm-line")].find((el) => el.textContent?.includes("sec:results}."));
        // CodeMirror draws only the lines near the screen, and a surface
        // before this one may have scrolled the editor away from line 41,
        // where `prepare` left it: under load the line was not drawn and
        // the card could not be opened, twice in 160 runs. So the editor
        // is walked from the top until the line is drawn.
        const scroller = document.querySelector(".cm-scroller") as HTMLElement;
        const frame = () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        let line = find();
        for (let top = 0; !line && top <= scroller.scrollHeight; top += scroller.clientHeight / 2) {
          scroller.scrollTop = top;
          await frame();
          line = find();
        }
        if (!line) return null;
        // Rendered is not the same as on screen.
        line.scrollIntoView({ block: "center" });
        await frame();
        const at = line.textContent!.indexOf("sec:results") + 5;
        const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
        let seen = 0;
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          const length = node.textContent!.length;
          if (seen + length > at) {
            const range = document.createRange();
            range.setStart(node, at - seen);
            range.setEnd(node, at - seen + 1);
            const box = range.getBoundingClientRect();
            return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
          }
          seen += length;
        }
        return null;
      });
      expect(point).not.toBeNull();
      await tab.mouse.move(point!.x, point!.y);
      await tab.mouse.move(point!.x + 1, point!.y);
      const card = tab.locator(".nx-hover-card");
      await expect(card).toBeVisible({ timeout: 5_000 });
      await expect(card.getByTestId("link-references")).toBeVisible();
      return card;
    },
    close: async (tab) => {
      await tab.mouse.move(5, 5);
      await expect(tab.locator(".nx-hover-card")).toHaveCount(0);
    },
  },
  {
    name: "the papers chooser",
    open: async (tab) => {
      await rowMenu(tab, "references.bib", "Add papers from a folder…");
      return tab.getByTestId("papers-chooser");
    },
  },
  {
    name: "the upload card with a name already taken",
    open: async (tab) => {
      await rowMenu(tab, "figures/plot.png", "Upload here");
      await tab.locator("#nx-upload").setInputFiles({
        name: "plot.png", mimeType: "image/png", buffer: png(40, 30),
      });
      const card = tab.getByTestId("upload-staging");
      await expect(card).toContainText("already there", { timeout: 10_000 });
      return card;
    },
  },
  {
    name: "the History panel",
    open: async (tab) => {
      await rowMenu(tab, "main.tex", "History");
      const panel = tab.getByTestId("history-panel");
      await expect(tab.getByTestId("version").first()).toBeVisible({ timeout: 15_000 });
      return panel;
    },
    close: async (tab) => {
      await tab.getByLabel("Close the history").click();
      await filesDrawer(tab);
    },
  },
  {
    name: "a version row's menu",
    open: async (tab) => {
      await rowMenu(tab, "main.tex", "History");
      const row = tab.getByTestId("version").first();
      await expect(row).toBeVisible({ timeout: 15_000 });
      await row.click({ button: "right", position: { x: 40, y: 10 } });
      return tab.getByTestId("version-row-menu");
    },
    close: async (tab) => {
      await tab.keyboard.press("Escape");
      await tab.getByLabel("Close the history").click();
      await filesDrawer(tab);
    },
  },
  {
    name: "the rename box",
    open: async (tab) => {
      await rowMenu(tab, "main.tex", "Rename");
      const box = tab.locator('[role="tree"] input');
      await box.waitFor();
      return tab.locator('[role="tree"]');
    },
  },
  {
    name: "the new file box",
    open: async (tab) => {
      await filesDrawer(tab);
      await tab.getByTestId("new-file").click();
      await tab.keyboard.type("draft");
      return tab.locator('[role="tree"]');
    },
  },
  {
    name: "the file search",
    open: async (tab) => {
      await filesDrawer(tab);
      await tab.getByTestId("file-search-open").click();
      await tab.getByTestId("file-search").fill("main");
      return tab.locator('[role="tree"]').locator("xpath=..");
    },
    close: async (tab) => {
      await tab.getByTestId("file-search").fill("");
      await esc(tab);
    },
  },
  {
    name: "the project search",
    open: async (tab) => {
      const field = tab.getByTestId("project-search");
      if (!(await field.isVisible())) await tab.getByTestId("bar-search").click();
      await field.fill("Introduction");
      await expect(tab.getByTestId("search-hit").first()).toBeVisible({ timeout: 10_000 });
      return tab.getByTestId("search-panel");
    },
    close: async (tab) => {
      await tab.getByTestId("project-search").fill("");
      await filesDrawer(tab);
    },
  },
  {
    name: "the editor's find and replace",
    open: async (tab) => {
      await tab.locator(".cm-content").click();
      await tab.keyboard.press("Control+f");
      const panel = tab.locator(".cm-panel.cm-search");
      await panel.waitFor();
      await tab.keyboard.type("Introduction");
      // The second field comes with Replace.
      await panel.getByRole("button", { name: "Replace", exact: true }).first().click();
      await tab.locator(".cm-panel.cm-search input[name=replace]").fill("Overture");
      return panel;
    },
  },
  {
    name: "the completion list",
    open: async (tab) => {
      await tab.locator(".cm-content").click();
      await tab.keyboard.press("Control+End");
      await tab.keyboard.type("\n\\secti");
      const list = tab.locator(".cm-tooltip-autocomplete");
      await expect(list).toBeVisible({ timeout: 10_000 });
      return list;
    },
    close: async (tab) => {
      await esc(tab);
      // Take the half-typed command back out, so the document is as it was
      // for the surfaces after this one.
      for (let i = 0; i < 7; i += 1) await tab.keyboard.press("Backspace");
    },
  },
  {
    name: "the selection verbs",
    open: async (tab) => {
      await tab.locator(".cm-content").click();
      await tab.keyboard.press("Control+Home");
      for (let i = 0; i < 6; i += 1) await tab.keyboard.press("ArrowDown");
      await tab.keyboard.press("Home");
      await tab.keyboard.press("Shift+End");
      const row = tab.getByTestId("selection-actions");
      await expect(row).toBeVisible({ timeout: 10_000 });
      return row;
    },
  },
  {
    name: "the spelling menu",
    open: async (tab) => {
      const word = tab.locator(".nx-misspelled").first();
      await expect(word).toBeVisible({ timeout: 20_000 });
      await word.click({ button: "right" });
      return tab.getByTestId("spelling-menu");
    },
  },
  {
    name: "the page's find bar",
    open: async (tab) => {
      await tab.locator(".nx-page").first().click();
      await tab.keyboard.press("Control+f");
      const bar = tab.getByTestId("pdf-find-bar");
      await bar.waitFor();
      await tab.keyboard.type("Intro");
      return bar;
    },
  },
  {
    name: "the status strip under the source",
    open: async (tab) => tab.getByTestId("status-strip"),
  },
  {
    name: "the page's footer, with the page number being typed",
    open: async (tab) => {
      const number = tab.getByTestId("page-number");
      await number.click();
      await number.fill("1");
      return tab.getByTestId("preview-footer");
    },
  },
  {
    name: "the theme picker",
    open: async (tab) => {
      await tab.getByTestId("theme-switcher").first().click();
      return tab.getByTestId("theme-popover");
    },
  },
  {
    name: "the project commands",
    open: async (tab) => {
      await tab.getByTestId("context-open").click();
      return tab.getByTestId("prompts-list");
    },
    close: async (tab) => { await tab.getByTestId("reads-back").click(); },
  },
  {
    name: "the settings sheet",
    open: async (tab) => {
      await tab.getByTestId("appearance").first().click();
      return tab.getByRole("dialog", { name: "Settings" });
    },
  },
  {
    name: "the Markdown preview",
    open: async (tab) => {
      await filesDrawer(tab);
      await tab.locator('[role="tree"] [data-path="notes.md"]').click();
      const view = tab.getByTestId("markdown-view");
      await expect(view.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 10_000 });
      return view;
    },
    close: async (tab) => {
      await filesDrawer(tab);
      await tab.locator('[role="tree"] [data-path="main.tex"]').click();
    },
  },
  {
    name: "the submission panel",
    open: async (tab) => {
      const panel = tab.getByTestId("submit-panel");
      await tab.getByTestId("bar-submit").click();
      await panel.getByTestId("submit-check").click();
      // Either the report's headline or the "build first" line: both are
      // text this panel draws, and which one arrives depends on whether
      // the open's build has finished.
      await expect(
        panel.getByTestId("submit-headline").or(panel.getByTestId("submit-said")),
      ).toBeVisible({ timeout: 30_000 });
      return panel.getByTestId("submit-body");
    },
    close: async (tab) => {
      await tab.getByTestId("bar-submit").click();
    },
  },
  {
    name: "the References drawer with a result's card",
    open: async (tab) => {
      // The publisher stubbed, as papers.spec.ts stubs it: this reaches
      // nothing outside the machine.
      await tab.route("**/library/search?*", (route) => route.fulfill({
        status: 200, contentType: "application/json",
        body: JSON.stringify({ source: "crossref", results: [{
          doi: "10.1038/nature14539", title: "Deep learning", first: "LeCun", authors: 3,
          year: "2015", journal: "Nature", names: ["Yann LeCun", "Yoshua Bengio", "Geoffrey Hinton"],
          abstract: "Deep learning allows computational models that are composed of multiple processing layers to learn representations of data.",
        }] }),
      }));
      await tab.getByTestId("bar-papers").click();
      const panel = tab.getByTestId("papers-panel");
      await panel.getByTestId("papers-search").fill("deep learning");
      await panel.getByTestId("papers-search").press("Enter");
      await panel.getByTestId("papers-result").first().hover();
      await expect(tab.getByTestId("papers-card")).toBeVisible({ timeout: 5_000 });
      return panel;
    },
    close: async (tab) => {
      await tab.unroute("**/library/search?*");
      await tab.getByTestId("bar-papers").click();
    },
  },
  {
    name: "the command palette",
    open: async (tab) => {
      // Somewhere inert for the focus: the strip's own padding.  The top
      // left corner is the project switcher since the title bar went.
      await tab.getByTestId("status-strip").click({ position: { x: 3, y: 14 } });
      await tab.keyboard.press("Control+k");
      const palette = tab.getByTestId("palette");
      await expect(palette).toBeVisible({ timeout: 10_000 });
      // Typed, so a setting row with its "current" mark and a file row
      // are on screen beside the actions.
      await tab.keyboard.type("e");
      await expect(palette.getByTestId("palette-row").first()).toBeVisible();
      return palette;
    },
  },
  {
    // Each of these two needs something made first, a comment and a
    // deleted file, which `prepare` makes; until it did, neither drawer's
    // menu was measured.
    name: "a comment row's menu",
    open: async (tab) => {
      await drawer(tab, "comments");
      const row = tab.getByTestId("comment-row").first();
      await expect(row).toBeVisible({ timeout: 10_000 });
      await row.click({ button: "right", position: { x: 40, y: 10 } });
      return tab.getByTestId("comment-row-menu");
    },
    close: async (tab) => {
      await tab.keyboard.press("Escape");
      await filesDrawer(tab);
    },
  },
  {
    name: "a deleted file's menu",
    open: async (tab) => {
      await drawer(tab, "trash");
      const row = tab.getByTestId("trash-entry").first();
      await expect(row).toBeVisible({ timeout: 10_000 });
      await row.click({ button: "right", position: { x: 40, y: 10 } });
      return tab.getByTestId("trash-row-menu");
    },
    close: async (tab) => {
      await tab.keyboard.press("Escape");
      await filesDrawer(tab);
    },
  },
  {
    name: "the People drawer",
    open: async (tab) => {
      await tab.getByTestId("bar-people").click();
      const panel = tab.getByTestId("lab-people-panel");
      await expect(panel.getByTestId("lab-member-row").first()).toBeVisible();
      return panel;
    },
    close: async (tab) => {
      await tab.getByTestId("bar-people").click();
    },
  },
  {
    name: "the agent sheet",
    open: async (tab) => {
      // Through the settings sheet's row: the column is an overlay at
      // this width, so its own door is not on screen.
      await tab.getByTestId("appearance").first().click();
      await tab.getByTestId("settings-group-install").click();
      await tab.getByTestId("change-agent").click();
      return tab.getByTestId("agent-sheet");
    },
    close: async (tab) => {
      await tab.getByTestId("agent-cancel").click();
    },
  },
  {
    name: "an agent tab's context menu",
    open: async (tab) => {
      const add = tab.getByTestId("agent-add");
      if (!(await add.isVisible().catch(() => false))) {
        const btn = tab.locator('[data-testid^="agent-button-"]').first();
        if (await btn.isVisible().catch(() => false)) {
          await btn.click();
        }
      }
      await expect(add).toBeVisible({ timeout: 10_000 });
      await add.click();
      const sheet = tab.getByTestId("agent-sheet");
      await expect(sheet).toBeVisible();
      await sheet.getByTestId("agent-claude").click();
      await sheet.getByTestId("agent-confirm").click();
      await expect(sheet).toHaveCount(0);
      await expect(tab.getByTestId("agent-tab-1")).toBeVisible();
      await tab.getByTestId("agent-tab-0").click({ button: "right" });
      return tab.getByTestId("agent-tab-menu");
    },
    close: async (tab) => {
      await tab.keyboard.press("Escape");
      const second = tab.getByTestId("agent-tab-1");
      if (await second.isVisible().catch(() => false)) {
        await second.click({ button: "right" });
        const closeItem = tab.getByTestId("agent-tab-close");
        if (await closeItem.isVisible().catch(() => false)) {
          await closeItem.click();
          await expect(second).toHaveCount(0);
        }
      }
      const header = tab.getByTestId("chat-header");
      if (await header.isVisible().catch(() => false)) {
        const fold = header.getByRole("button", { name: /收起此面板|Fold this panel away/ }).first();
        if (await fold.isVisible().catch(() => false)) {
          await fold.click();
        }
      }
    },
  },
];

/** Put the project in the state the surfaces expect: a figure to collide
 *  with, a second document for the `+` menu, a misspelling for the
 *  spelling menu, enough files to overflow the tab strip, a comment for
 *  the Comments drawer's row and a deleted file for the Deleted drawer's. */
async function prepare(app: any, project: any, page: Page, pairing: Pairing) {
  mkdirSync(join(project.root, "figures"), { recursive: true });
  writeFileSync(join(project.root, "figures", "plot.png"), png(40, 30));
  writeFileSync(
    join(project.root, "esi.tex"),
    "\\documentclass{article}\n\\begin{document}\nSupplementary.\n\\end{document}\n",
  );
  for (let i = 0; i < 8; i += 1) {
    writeFileSync(join(project.root, `part${i}.tex`), `Part ${i}, recieved.\n`);
  }
  writeFileSync(join(project.root, "old-draft.tex"), "An earlier draft.\n");
  writeFileSync(
    join(project.root, "notes.md"),
    "# Notes\n\nSome *prose*, a `command`, and **weight**.\n\n- one\n- two\n\n> quoted\n\n```tex\n\\section{x}\n```\n",
  );
  await page.emulateMedia({ colorScheme: pairing.shell, reducedMotion: "reduce" });
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  await openProject(page, project.root);
  await expect(page.locator(".cm-editor")).toBeVisible({ timeout: 30_000 });

  // The shell's theme and the page's palette, from the settings sheet, so
  // the pairing is the one a writer can make rather than one only a test
  // can.  Spelling on, for the menu that needs a misspelling.
  await page.getByTestId("appearance").first().click();
  await page.getByTestId("settings-group-look").click();
  await page.getByTestId(`theme-${pairing.shell}`).click();
  await page.getByTestId(`editor-theme-${pairing.page}`).click();
  await page.getByTestId("settings-group-write").click();
  await page.getByTestId("spelling-on").click();
  await page.keyboard.press("Escape");

  // A strip that overflows, with main.tex back in front at the end.
  for (let i = 0; i < 8; i += 1) {
    await page.locator(`[role="tree"] [data-path="part${i}.tex"]`).click();
    await expect(page.locator(`[data-tab][data-path="part${i}.tex"]`)).toBeVisible();
  }
  await page.locator('[role="tree"] [data-path="main.tex"]').click();
  await expect(page.locator('[data-tab][data-path="main.tex"] button[aria-current="true"]')).toBeVisible();
  // A misspelling in the file in front, typed rather than seeded so the
  // checker has seen it arrive, and after the section heading, where the
  // text is prose: nothing after \end{document} is checked.
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+Home");
  for (let i = 0; i < 40; i += 1) await page.keyboard.press("ArrowDown");
  await page.keyboard.press("End");
  await page.keyboard.type("\nThe results are recieved today.");
  await expect(page.locator(".nx-misspelled").first()).toBeVisible({ timeout: 20_000 });

  // A comment, made the way a writer makes one: its anchors are positions
  // in the shared document, which only the editor can write. On the last
  // word of a sentence of its own, so the misspelling stays as it is.
  await page.keyboard.press("Control+End");
  await page.keyboard.press("Enter");
  await page.keyboard.type("A sentence to comment on.");
  await page.keyboard.press("ArrowLeft");
  for (let i = 0; i < "on".length; i += 1) await page.keyboard.press("Shift+ArrowLeft");
  const actions = page.getByTestId("selection-actions");
  await expect(actions).toBeVisible({ timeout: 10_000 });
  await actions.getByTestId("selection-comment").click();
  const composer = page.getByTestId("comment-composer");
  await composer.getByRole("textbox", { name: "Comment" }).fill("Is this the right word?");
  await page.keyboard.press("Control+Enter");
  await expect(composer).toHaveCount(0);
  // Back to line 41, where the caret was: the editor draws only the lines
  // near the screen, and the cross-reference card's recipe looks for one
  // a little below it.
  await page.keyboard.press("Control+Home");
  for (let i = 0; i < 40; i += 1) await page.keyboard.press("ArrowDown");

  // A file in the trash, put there the way the tree's Delete puts it.
  const gone = await page.request.delete(
    `${app.base}/api/projects/${project.id}/file?path=old-draft.tex`,
  );
  expect(gone.ok(), "the draft would not go to the trash").toBeTruthy();
  await openFolders(page, "figures/plot.png");
  await page.locator(".nx-page").first().waitFor({ timeout: 60_000 });
}

for (const pairing of PAIRINGS) {
  test(`every menu and popup reads in the ${pairing.name}`, async ({ app, project, page }) => {
    test.setTimeout(180_000);
    await prepare(app, project, page, pairing);

    page.setDefaultTimeout(10_000);
    const problems: string[] = [];
    for (const surface of SURFACES) {
      let target: Locator;
      const started = Date.now();
      try {
        target = await surface.open(page);
        await target.first().waitFor({ state: "visible", timeout: 10_000 });
      } catch (error: any) {
        problems.push(`${surface.name}: could not be opened (${String(error.message).split("\n")[0]})`);
        await esc(page);
        continue;
      }
      const readings = await measure(target.first());
      if (!readings.length) problems.push(`${surface.name}: nothing to measure`);
      const faint = tooFaint(readings, FLOOR);
      if (faint) problems.push(`${surface.name}:\n${faint}`);
      await (surface.close ?? esc)(page);
      await page.waitForTimeout(80);
      // One line per surface on the way through, so a run that stalls
      // says where, and a run that passes says what it measured.
      console.log(`${pairing.name}: ${surface.name}, ${readings.length} runs of text, ${Date.now() - started} ms`);
    }
    expect(problems.join("\n\n")).toBe("");
  });
}
