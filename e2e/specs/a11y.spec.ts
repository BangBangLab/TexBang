import { openWorkspace } from "../session";
import AxeBuilder from "@axe-core/playwright";
import { shareProject, waitShared } from "../collab";
import { test, expect, openFolders } from "../fixtures";
import type { Page } from "@playwright/test";

// A NextTex of its own: this spec audits the projects screen and its
// guide, and a shared server's list holds every other test's projects.
test.use({ ownServer: true });

/** Whether the app can be used by somebody who is not using a mouse, or
 *  whose eyes are not mine.
 *
 *  The allowlist below is the artefact worth reading: an accessibility test
 *  with no allowlist is a test that gets deleted the first time it is
 *  inconvenient, so anything consciously rejected is written down with its
 *  reason rather than quietly excluded.
 */

/** Rules deliberately not enforced, and why. */
const ALLOWED: string[] = [
  // .cm-scroller.  The rule wants a scrollable region to be focusable
  // itself; CodeMirror's scroller wraps .cm-content, which is a focusable
  // editable region and *is* how a keyboard reaches and scrolls the
  // document.  Satisfying the rule literally would add a second tab stop
  // that goes nowhere, which is worse for the person it exists for.
  "scrollable-region-focusable",
];

/** Contrast is measured on settled pixels.
 *
 *  Panels arrive with `.nx-arrive`, a 120ms fade from `opacity: 0`, and the
 *  update footer replays it every time its phase changes.  Sampling during
 *  one measures half-transparent text against the ground behind it and
 *  reports a contrast failure that no one can ever see -- which is what the
 *  sweep had been doing about one run in twenty, more often under the load
 *  of the full suite, and it cost two investigations before the cause was
 *  the ruler rather than the thing being measured.
 *
 *  Reduced motion rather than a wait: the app already answers it by turning
 *  animations off outright, so there is no transient to race, and an
 *  accessibility sweep is the right place to be asking for it anyway.  The
 *  colours it checks are the same either way.
 */
async function settle(page: Page) {
  await page.emulateMedia({ reducedMotion: "reduce" });
}

/** The theme under audit.  It is the writer's stored choice, kept under
 *  `nexttex.theme` and dark until one is made, not the system's scheme:
 *  emulating `prefers-color-scheme` alone left every "light" test here
 *  auditing the dark theme.  Stored before any page of the origin loads,
 *  and a page already open is reloaded so it reads it; the root's
 *  `data-theme` is asserted, so a test cannot silently audit the other. */
async function useTheme(page: Page, theme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: theme });
  await page.addInitScript((chosen) => {
    try { localStorage.setItem("nexttex.theme", chosen); } catch { /* a private window */ }
  }, theme);
  if (page.url().startsWith("http")) {
    // Already open: chosen the way the writer chooses it, as the
    // contrast sweep does, since a reload would leave the project.
    await page.getByTestId("appearance").first().click();
    await page.getByTestId("settings-group-look").click();
    await page.getByTestId(`theme-${theme}`).click();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "Settings" })).toHaveCount(0);
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
  }
}

async function violations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  return results.violations.filter(
    (violation) =>
      !ALLOWED.includes(violation.id) &&
      ["serious", "critical"].includes(violation.impact ?? ""),
  );
}

function describeAll(found: Awaited<ReturnType<typeof violations>>) {
  return found
    .map(
      (v) =>
        `${v.id} (${v.impact}): ${v.help}\n` +
        v.nodes.map((node) => `    ${node.target.join(" ")}`).join("\n"),
    )
    .join("\n");
}

for (const theme of ["light", "dark"] as const) {
  test(`the project list is usable in the ${theme} theme`, async ({ app, page }) => {
    await useTheme(page, theme);
    await settle(page);
    await openWorkspace(page, app);
    await page.getByTestId("project-views").waitFor();
    const found = await violations(page);
    expect(describeAll(found)).toBe("");
  });

  test(`the editor is usable in the ${theme} theme`, async ({ page, tab }) => {
    await useTheme(tab, theme);
    await settle(tab);
    await expect(tab.locator(".cm-editor")).toBeVisible();
    const found = await violations(tab);
    expect(describeAll(found)).toBe("");
  });

  test(`the settings sheet is usable in the ${theme} theme, in every group`, async ({ page, tab }) => {
    await useTheme(tab, theme);
    await settle(tab);
    await tab.getByTestId("appearance").click();
    const sheet = tab.getByRole("dialog", { name: "Settings" });
    await expect(sheet).toBeVisible();
    for (const group of ["look", "write", "project", "install"]) {
      await sheet.getByTestId(`settings-group-${group}`).click();
      await expect(sheet.getByTestId(`settings-group-${group}`)).toHaveAttribute("aria-selected", "true");
      const found = await violations(tab);
      expect(describeAll(found), group).toBe("");
    }
  });
}

test("a permission card is announced, not just drawn", async ({ tab }) => {
  await tab.locator("textarea").fill("#script:permission\nRun the command.");
  await tab.getByRole("button", { name: "Send" }).click();
  await expect(tab.getByTestId("allow")).toBeVisible({ timeout: 20_000 });

  // The three answers are real buttons with real names, not icons: this is
  // the one control in the app where a mistaken click runs a command.
  for (const handle of ["allow", "always", "deny"]) {
    const button = tab.getByTestId(handle);
    await expect(button).toHaveRole("button");
    expect((await button.textContent())?.trim().length).toBeGreaterThan(2);
  }
  const found = await violations(tab);
  expect(describeAll(found)).toBe("");
});

test("Escape closes what it opens", async ({ tab }) => {
  await tab.getByLabel("Actions for main.tex").click();
  await expect(tab.getByRole("button", { name: "Rename" })).toBeVisible();
  await tab.keyboard.press("Escape");
  await expect(tab.getByRole("button", { name: "Rename" })).toHaveCount(0);
});

test("the composer can be reached by keyboard from the editor", async ({ tab }) => {
  await tab.locator(".cm-content").click();
  // Escape first, because Tab inside CodeMirror indents rather than moving
  // focus -- which is right for a code editor and has to have a way out.
  await tab.keyboard.press("Escape");
  for (let press = 0; press < 40; press += 1) {
    await tab.keyboard.press("Tab");
    if (await tab.locator("textarea:focus").count()) return;
  }
  throw new Error("the composer is not reachable by tabbing");
});

const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);

test("the upload chooser is announced, including its conflicts", async ({
  app, project, tab,
}) => {
  await tab.evaluate(
    async ({ base, token, id }) => {
      await fetch(`${base}/api/projects/${id}/file`, {
        method: "PUT",
        headers: { "content-type": "application/json", "x-nexttex-token": token },
        body: JSON.stringify({
          path: "figures/plot.png", text: "x\n", compile: false, create: true,
        }),
      });
    },
    { base: app.base, token: app.token, id: project.id },
  );
  await openFolders(tab, "figures/plot.png");
  await expect(
    tab.getByRole("treeitem", { name: /plot\.png/ }).first(),
  ).toBeVisible({ timeout: 15_000 });

  await tab.getByTestId("upload").click();
  await tab
    .locator("#nx-upload")
    .setInputFiles({ name: "plot.png", mimeType: "image/png", buffer: PNG });
  const chooser = tab.getByTestId("upload-staging");
  await expect(chooser).toBeVisible({ timeout: 10_000 });
  await chooser.getByRole("button", { name: /Into/ }).click();
  await chooser.getByRole("option", { name: "figures" }).click();
  await expect(chooser.getByText("1 file is already there.")).toBeVisible();

  const found = await violations(tab);
  expect(describeAll(found)).toBe("");
});

test("the folder list can be worked without a mouse", async ({ tab }) => {
  await tab.getByTestId("upload").click();
  await tab
    .locator("#nx-upload")
    .setInputFiles({ name: "plot.png", mimeType: "image/png", buffer: PNG });
  const chooser = tab.getByTestId("upload-staging");
  await expect(chooser).toBeVisible({ timeout: 10_000 });

  // Focus lands on the destination, because "where" is the first question.
  await expect(chooser.getByRole("button", { name: /Into/ })).toBeFocused();
  await tab.keyboard.press("Enter");
  await expect(chooser.getByRole("listbox")).toBeVisible();

  // Selection follows focus, which is allowed for a single-select list and
  // is one keystroke to reverse.
  await chooser.getByRole("listbox").focus();
  await tab.keyboard.press("ArrowDown");
  await expect(
    chooser.getByRole("option", { name: "figures" }),
  ).toHaveAttribute("aria-selected", "true");
  await tab.keyboard.press("Enter");
  await expect(chooser.getByRole("listbox")).toHaveCount(0);
  await expect(chooser.getByRole("button", { name: /Into/ })).toContainText(
    "figures",
  );
});

test("Escape closes the chooser and gives focus back", async ({ tab }) => {
  await tab.getByTestId("upload").click();
  await tab
    .locator("#nx-upload")
    .setInputFiles({ name: "plot.png", mimeType: "image/png", buffer: PNG });
  await expect(tab.getByTestId("upload-staging")).toBeVisible({ timeout: 10_000 });
  await tab.keyboard.press("Escape");
  await expect(tab.getByTestId("upload-staging")).toHaveCount(0);
  // Back where it started, rather than at the top of the document.
  await expect(tab.getByTestId("upload")).toBeFocused();
});

for (const theme of ["light", "dark"] as const) {
  test(`the tutorial is usable in the ${theme} theme`, async ({ page, tab }) => {
    await useTheme(tab, theme);
    await tab.getByTestId("appearance").click();
    await tab.getByTestId("tutorial-open").click();
    await expect(tab.getByTestId("tutorial")).toBeVisible();
    const found = await violations(tab);
    expect(describeAll(found)).toBe("");
  });

  test(`the projects guide is usable in the ${theme} theme`, async ({
    app,
    page,
  }) => {
    await useTheme(page, theme);
    await openWorkspace(page, app);
    // `/project/i`, as the test above it does: the screen's own words are
    // "Create project" and "A new project starts blank", never "Projects".
    await page.getByTestId("project-views").waitFor();
    await page.getByTestId("about-screen").click();
    await expect(page.getByTestId("screen-guide")).toBeVisible();
    const found = await violations(page);
    expect(describeAll(found)).toBe("");
  });
}

test("the tutorial writes every chord for both keyboards", async ({ tab }) => {
  // It wrote Mac glyphs whatever the machine, with one row in Ctrl; a
  // reader on Windows had to translate.  Every chord now carries both,
  // from the one helper the rest of the app reads.
  await tab.getByTestId("appearance").click();
  await tab.getByTestId("tutorial-open").click();
  const sheet = tab.getByTestId("tutorial");
  await expect(sheet).toBeVisible();
  for (const [mac, win] of [
    ["⌘S", "Ctrl-S"],
    ["⌘⌥A", "Ctrl-Alt-A"],
    ["⌘⌥⇧T", "Ctrl-Alt-Shift-T"],
    ["⌘⇧F", "Ctrl-Shift-F"],
    ["⌘⌥O", "Ctrl-Alt-O"],
    ["⌘↵", "Ctrl-↵"],
    ["⌘-click", "Ctrl-click"],
  ]) {
    await expect(sheet).toContainText(mac);
    await expect(sheet).toContainText(win);
  }
  // And the keyboard is the last section, after the narrative.
  await tab.getByTestId("tutorial-contents").click();
  const rows = tab.getByTestId("tutorial-contents-row");
  await expect(rows.last()).toContainText("Keyboard");
});

test("Escape closes the tutorial and gives focus back to the cog", async ({
  tab,
}) => {
  await tab.getByTestId("appearance").click();
  await tab.getByTestId("tutorial-open").click();
  await expect(tab.getByTestId("tutorial")).toBeVisible();
  await tab.keyboard.press("Escape");
  await expect(tab.getByTestId("tutorial")).toHaveCount(0);
  await expect(tab.getByTestId("appearance")).toBeFocused();
});

test("the tutorial stays open while you try what it describes", async ({
  tab,
}) => {
  // The property the whole shape rests on.  Every other card in this app
  // dismisses on an outside press; a tutorial that says "click a pane
  // header to fold it" and then vanishes when you do is worse than none.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await tab.getByTestId("appearance").click();
  await tab.getByTestId("tutorial-open").click();
  await expect(tab.getByTestId("tutorial")).toBeVisible();

  await tab.getByTestId("preview-header").click({ position: { x: 20, y: 16 } });
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible();
  await expect(tab.getByTestId("tutorial")).toBeVisible();
});

test("the tutorial contents are one tab stop, walked with the arrows", async ({
  tab,
}) => {
  await tab.getByTestId("appearance").click();
  await tab.getByTestId("tutorial-open").click();

  // The index is one row until it is asked for: eleven entries above the
  // fold is a third of the sheet spent on a list of places nobody has been
  // yet.  The row that opens it is what takes focus.
  const open = tab.getByTestId("tutorial-contents");
  await expect(open).toBeFocused();
  await expect(open).toHaveAttribute("aria-expanded", "false");
  await expect(tab.getByTestId("tutorial-contents-row")).toHaveCount(0);

  await tab.keyboard.press("Enter");
  const rows = tab.getByTestId("tutorial-contents-row");
  // Focus lands on the section you are in, so the first arrow moves from
  // where you are rather than from the top.
  await expect(rows.first()).toBeFocused();
  await expect(rows.nth(1)).toHaveAttribute("tabindex", "-1");
  await tab.keyboard.press("ArrowDown");
  await expect(rows.nth(1)).toBeFocused();

  // Choosing takes you there and gives the sheet back.
  await tab.keyboard.press("Enter");
  await expect(open).toHaveAttribute("aria-expanded", "false");
  await expect(open).toBeFocused();
});

// R-028 and R-010. `nested-interactive`, impact serious, on five surfaces
// with one mechanism between them: an element carrying `role="button"`
// with a real `<button>` inside it. Assistive technology is told the outer
// element is one button, and the inner control is either unreachable or
// folded into its name. None of these surfaces had ever been swept,
// because opening each one takes a step the earlier sweeps did not take.

test("the diagnostics drawer is usable", async ({ tab }) => {
  // An error first, because the drawer opens from the status control and
  // that control is disabled in the states where it opens nothing:
  // clicking it on a clean build waits for a button that will never be
  // enabled, which is R-003 working. So the sweep has to earn its error.
  //
  // The same keystrokes and the same wait as `layout.spec.ts` uses to
  // open this drawer, rather than a variation of my own: the state to
  // wait for is `errors`, not `failed`, and an undefined control sequence
  // typed at the end of the document does not always reach the build
  // before the strip settles.
  const editor = tab.locator(".cm-content");
  await editor.click();
  await tab.keyboard.press("End");
  await tab.keyboard.type("\n\\badcommand{x}\n");
  const status = tab.getByTestId("status");
  await expect(status).toHaveAttribute("data-state", /error|warn/, {
    timeout: 30_000,
  });
  await settle(tab);
  await status.click();
  await expect(tab.getByTestId("diagnostics")).toBeVisible({ timeout: 20_000 });
  expect(describeAll(await violations(tab))).toBe("");
});

test("a file row's menu is usable", async ({ tab }) => {
  await settle(tab);
  const row = tab.getByRole("treeitem", { name: /main\.tex/ }).first();
  await row.hover();
  await tab
    .locator('[data-path="main.tex"] [aria-label^="Actions for"]')
    .first()
    .click();
  await expect(tab.getByTestId("file-menu")).toBeVisible();
  expect(describeAll(await violations(tab))).toBe("");
});

test("the history panel is usable", async ({ tab }) => {
  // A version first: a project that has never been typed in has no
  // history, and an empty panel is not the surface this is about.
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+End");
  await tab.keyboard.type("\nA sentence worth keeping.");
  await tab.waitForTimeout(2500);

  await settle(tab);
  await tab.locator('[data-path="main.tex"] [aria-label^="Actions for"]').first()
    .click();
  await tab.getByRole("button", { name: /History/i }).first().click();
  await expect(tab.getByTestId("version").first()).toBeVisible({ timeout: 20_000 });
  expect(describeAll(await violations(tab))).toBe("");
});

test("the agent panel mid-turn is usable", async ({ tab }) => {
  await settle(tab);
  const composer = tab.locator("textarea");
  await composer.click();
  await composer.fill("#script:working\nRead the theory chapter.");
  await tab.getByRole("button", { name: "Send" }).click();
  await expect(tab.getByTestId("working")).toBeVisible({ timeout: 20_000 });
  expect(describeAll(await violations(tab))).toBe("");
});

test("the People drawer is usable, shared and not", async ({ app, project, tab }) => {
  await settle(tab);
  await tab.getByTestId("bar-people").click();
  await expect(tab.getByTestId("share-panel")).toHaveAttribute("data-state", "private", { timeout: 10_000 });
  expect(describeAll(await violations(tab))).toBe("");
  await shareProject(tab.request, app, project.id);
  await waitShared(tab);
  expect(describeAll(await violations(tab))).toBe("");
});

test("the Build drawer is usable with nothing to fix", async ({ tab }) => {
  // The one with errors is swept above; this is the drawer a clean
  // project shows, with its sentence and its foot.
  await settle(tab);
  await tab.getByTestId("bar-build").click();
  await expect(tab.getByTestId("diagnostics")).toBeVisible();
  expect(describeAll(await violations(tab))).toBe("");
});

test("the Download drawer is usable", async ({ tab }) => {
  // The fifth surface on the record's list. The other four were reached by
  // the sweep and two of them were wrong; this one had never been opened
  // while axe was watching, so the strike would have been claiming a
  // surface nobody checked.
  await settle(tab);
  await tab.getByTestId("bar-download").click();
  await expect(tab.getByTestId("download-panel")).toBeVisible();
  expect(describeAll(await violations(tab))).toBe("");
});

/** A thread on the last word of main.tex, made the way a writer makes one. */
async function aThread(tab: Page) {
  await expect(tab.getByTestId("editor-host")).toHaveAttribute("data-shown", "main.tex", {
    timeout: 30_000,
  });
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+End");
  await tab.keyboard.press("Enter");
  await tab.keyboard.type("The fast component is 180 fs in hexane.");
  await tab.keyboard.press("ArrowLeft");
  for (let i = 0; i < "hexane".length; i += 1) await tab.keyboard.press("Shift+ArrowLeft");
  await tab.getByTestId("selection-actions").getByTestId("selection-comment").click();
  await tab.getByTestId("comment-composer").getByRole("textbox", { name: "Comment" })
    .fill("Which solvent is the slow one?");
  await tab.keyboard.press("Control+Enter");
  await expect(tab.locator(".cm-content .nx-comment")).toHaveText("hexane", { timeout: 10_000 });
  await tab.getByTestId("bar-comments").click();
  await expect(tab.getByTestId("comment-row")).toHaveCount(1, { timeout: 10_000 });
}

for (const theme of ["light", "dark"] as const) {
  test(`the Comments drawer is usable in the ${theme} theme`, async ({ page, tab }) => {
    // Q-050: its rows were a role="button" holding Resolve and Delete,
    // axe's nested-interactive, and no sweep opened the drawer.
    await useTheme(tab, theme);
    await settle(tab);
    await aThread(tab);
    const found = await violations(tab);
    expect(describeAll(found)).toBe("");
    const row = tab.getByTestId("comment-row");
    await expect(row).not.toHaveAttribute("role", "button");
    await expect(row.getByRole("button", { name: "Resolve" })).toHaveCount(1);
  });
}

test("a thread opened from the keyboard takes focus, and Escape gives it back", async ({ tab }) => {
  // Q-051: the card for an existing thread did not move focus and had no
  // role, so a keyboard user was not told it had appeared.
  await aThread(tab);
  const open = tab.getByTestId("comment-row-open");
  await open.focus();
  await tab.keyboard.press("Enter");
  const card = tab.getByRole("dialog", { name: /Comment thread on hexane/ });
  await expect(card).toBeFocused({ timeout: 10_000 });
  await tab.keyboard.press("Tab");
  await expect(card.getByRole("textbox", { name: "Reply" })).toBeFocused();
  await tab.keyboard.press("Escape");
  await expect(card).toHaveCount(0);
  await expect(open).toBeFocused();
});

test("a build's ending is said to a screen reader", async ({ tab }) => {
  // Q-052: the strip changed its words with no live region.
  const said = tab.getByTestId("status-said");
  await expect(said).toHaveAttribute("aria-live", "polite");
  await expect(said).toHaveText(/Built|error|warning/, { timeout: 60_000 });
});

test("a divider takes focus and moves with the arrow keys", async ({ tab }) => {
  // Q-053: the dividers moved only by dragging.
  await expect(tab.locator(".cm-editor")).toBeVisible({ timeout: 30_000 });
  const handle = tab.getByRole("separator", { name: "Resize the side drawer" });
  const drawer = tab.getByTestId("drawer");
  const before = (await drawer.boundingBox())!.width;
  await handle.focus();
  await tab.keyboard.press("ArrowRight");
  await expect.poll(async () => (await drawer.boundingBox())!.width).toBeGreaterThan(before + 10);
  const moved = (await drawer.boundingBox())!.width;
  await tab.keyboard.press("ArrowLeft");
  await expect.poll(async () => (await drawer.boundingBox())!.width).toBeLessThan(moved - 10);
  await expect(handle).toHaveAttribute("aria-valuenow", /\d+/);
});
