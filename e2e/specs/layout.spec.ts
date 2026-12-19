import { openWorkspace } from "../session";
import { test, expect, openProject } from "../fixtures";
import { seedProject } from "../server";

/** The three widths the layout actually changes at.
 *
 *  A dissertation is written on whatever screen is to hand -- a laptop on a
 *  train, half a monitor beside a PDF of the handbook -- and every one of
 *  these transitions moves a pane the writer was using.  The rules are in
 *  one comment in App.tsx and were, until now, in no test: below 1400 the
 *  chat stops being a docked column, below 1100 the file rail folds away,
 *  and below 900 the source and the preview take turns instead of splitting
 *  a space too small for either.
 */

const composer = (page: any) => page.locator("textarea");
/** The drawer is folded: the bar stays and nothing in the drawer shows. */
const railFolded = (page: any) => page.getByTestId("drawer");

/** The chat is slid off the edge rather than unmounted, so that reopening
 *  it is a transition and not a remount of the whole transcript.  What says
 *  it is away is `aria-hidden`, which is also what stops a screen reader
 *  from reading a panel nobody can see. */
const chatAway = (page: any) =>
  expect(page.getByTestId("chat-panel")).toHaveAttribute("aria-hidden", "true");
const chatThere = (page: any) =>
  expect(page.getByTestId("chat-panel")).not.toHaveAttribute(
    "aria-hidden",
    "true",
  );

/** Open the agent panel, and mean it.
 *
 *  `Control+Alt+A` goes to whatever has focus, and a press that lands
 *  while the app is still mounting its keymap, or just after a viewport
 *  resize, reaches nothing. It failed about one run in twenty, which is
 *  often enough to be noise in every full run and rare enough that nobody
 *  chased it. Pressing again is the honest fix: the shortcut is a toggle,
 *  so this checks the panel before each press rather than counting them.
 */
async function openTheAgentPanel(page: any) {
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const hidden = await page
      .getByTestId("chat-panel")
      .getAttribute("aria-hidden")
      .catch(() => "true");
    if (hidden !== "true") return;
    await page.keyboard.press("Control+Alt+KeyA");
    await page.waitForTimeout(400);
  }
  await chatThere(page);
}

test("a wide window shows everything at once", async ({ tab }) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await expect(composer(tab)).toBeVisible();
  await chatThere(tab);
  await expect(railFolded(tab)).toBeVisible();
  await expect(tab.getByTestId("view-toggle")).toHaveCount(0);
  await expect(tab.locator(".cm-editor")).toBeVisible();
});

test("the same agent panel resizes to 80% on desktop and as a narrow overlay", async ({ tab, project }) => {
  const panel = tab.getByTestId("chat-panel");
  const divider = panel.getByRole("separator", { name: /terminal width|终端宽度/ });
  const chat = tab.getByTestId("chat");
  await expect(chat).toBeVisible();
  const original = await chat.elementHandle();
  const checkWidth = async (width: number, target: number) => {
    await expect.poll(async () => {
      const box = await panel.boundingBox();
      return box ? [Math.round(box.width), Math.round(box.x + box.width)] : [];
    }).toEqual([target, width]);
    expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
  };
  const widen = async () => {
    await expect(divider).toHaveAttribute("aria-valuemax", "80");
    const h = (await divider.boundingBox())!;
    await tab.mouse.move(h.x + h.width / 2, h.y + h.height / 2);
    await tab.mouse.down();
    await tab.mouse.move(4, h.y + h.height / 2, { steps: 8 });
    await tab.mouse.up();
    await expect(divider).toHaveAttribute("aria-valuenow", "80");
  };

  await tab.setViewportSize({ width: 1600, height: 900 });
  await widen();
  await checkWidth(1600, 1280);
  expect((await tab.getByTestId("editor-pane").boundingBox())!.width).toBeGreaterThanOrEqual(420);
  expect((await tab.getByTestId("preview-pane").boundingBox())!.width).toBeGreaterThanOrEqual(320);

  await tab.setViewportSize({ width: 850, height: 700 });
  await chatAway(tab);
  await openTheAgentPanel(tab);
  await checkWidth(850, 680);
  await tab.setViewportSize({ width: 375, height: 700 });
  await checkWidth(375, 300);
  await tab.setViewportSize({ width: 1600, height: 900 });
  await checkWidth(1600, 1280);

  await tab.setViewportSize({ width: 1000, height: 700 });
  await chatAway(tab);
  await openTheAgentPanel(tab);
  await checkWidth(1000, 800);
  await divider.press("ArrowRight");
  await checkWidth(1000, 784);
  await divider.press("Enter");
  await checkWidth(1000, 380);
  await widen();
  await checkWidth(1000, 800);
  expect(await tab.evaluate((id) => JSON.parse(localStorage.getItem(`nexttex.widths.${id}`)!).chat, project.id)).toBe(800);
});

test("below 1400 the chat stops taking a column of its own", async ({ tab }) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await chatAway(tab);
  // The files are still there: this width only costs the chat.
  await expect(railFolded(tab)).toBeVisible();
});

test("below 1100 the drawer folds away and the bar stays to bring it back", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1000, height: 1000 });
  await expect(railFolded(tab)).toHaveCount(0);
  await expect(tab.getByTestId("activity-bar")).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  // Brought back from the bar, it overlays the panes rather than taking a
  // column the width cannot spare.
  await tab.getByTestId("bar-files").click();
  await expect(railFolded(tab)).toBeVisible();
  // Polled: the overlay slides in from under the bar, so its box is read
  // once it has arrived rather than part of the way.
  await expect.poll(async () => {
    const drawer = (await railFolded(tab).boundingBox())!;
    const editor = (await tab.locator(".cm-editor").boundingBox())!;
    return drawer.x + drawer.width - (editor.x + 1);
  }).toBeGreaterThan(0);
});

/** How much of the interface is off the right hand edge, in pixels. */
async function offScreen(tab: import("@playwright/test").Page) {
  return tab
    .locator(".nx-frame")
    .evaluate((el) => el.scrollWidth - el.clientWidth);
}

test("a window narrower than the layout scrolls instead of cutting off", async ({
  tab,
}) => {
  // Below the stated minimum the panes stop being arranged and start being
  // crushed, so the layout says so and the frame outside it scrolls.  What
  // this replaced was silent: the right hand edge was simply unreachable,
  // with nothing to indicate anything was missing.
  // Measured rather than guessed: the tight arrangement is one middle pane
  // and a folded rail, and `min-content` follows that, so 700 and even 460
  // still fit and correctly do not scroll.  This is a width where the panes
  // really cannot be honoured.
  await tab.setViewportSize({ width: 380, height: 900 });
  await expect.poll(() => offScreen(tab)).toBeGreaterThan(0);

  // Everything is reachable: the frame can be scrolled to the far edge of the
  // interface rather than merely reporting that something is out there.
  const reached = await tab.locator(".nx-frame").evaluate((el) => {
    el.scrollLeft = el.scrollWidth;
    return el.scrollLeft;
  });
  expect(reached).toBeGreaterThan(0);

  // And the shell still cannot be scrolled, which is the property that stops
  // a focused composer dragging the whole layout sideways.  It overflows, and
  // `overflow: clip` means there is no scroll port to move: asking it to
  // scroll does nothing.  The port is the frame outside it, deliberately.
  const shellMoved = await tab.locator(".nx-shell").evaluate((el) => {
    el.scrollLeft = 200;
    return el.scrollLeft;
  });
  expect(shellMoved).toBe(0);
});

test("a window the layout does fit does not scroll at all", async ({ tab }) => {
  // The guard on the test above: a scroll port that appears at every width
  // would be a regression rather than a fix, and this is the width the
  // narrowest existing arrangement is written for.
  await tab.setViewportSize({ width: 860, height: 1000 });
  await expect(tab.getByTestId("view-toggle")).toBeVisible();
  await expect.poll(() => offScreen(tab)).toBe(0);
});

test("below 900 the source and the preview take turns", async ({ tab }) => {
  await tab.setViewportSize({ width: 860, height: 1000 });
  const toggle = tab.getByTestId("view-toggle");
  await expect(toggle).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();

  await toggle.getByRole("button", { name: "Preview" }).click();
  // Hidden rather than unmounted: switching back must not cost a reparse
  // of the document or the writer's scroll position.
  await expect(tab.locator(".cm-editor")).toBeHidden();
  await tab
    .getByTestId("view-toggle")
    .getByRole("button", { name: "Source" })
    .first()
    .click();
  await expect(tab.locator(".cm-editor")).toBeVisible();
});

test("widening gives back the layout the writer chose, not the default", async ({
  tab,
}) => {
  // Fold the chat away deliberately, then shrink and grow.  Coming back
  // with the panel reopened would undo a decision the writer made.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await expect(composer(tab)).toBeVisible();
  await tab.getByRole("button", { name: "Fold this panel away" }).click();
  await expect(tab.getByRole("button", { name: "Show claude" })).toBeVisible();

  await tab.setViewportSize({ width: 1200, height: 1000 });
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await expect(tab.getByRole("button", { name: "Show claude" })).toBeVisible();
});

test("double-clicking the preview header gives the page the window", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await expect(tab.locator('[role="tree"]')).toBeVisible();

  await tab.getByTestId("preview-header").dblclick();

  // Everything else folds to a strip, and the page is what is left.
  await expect(tab.getByTestId("drawer")).toHaveCount(0);
  await expect(tab.getByTestId("collapsed-source")).toBeVisible();
  await expect(tab.locator('[role="tree"]')).toBeHidden();
  await expect(tab.locator(".cm-editor")).toBeHidden();
  await expect(tab.getByTestId("preview-header")).toBeVisible();

  // And a second double click gives back exactly what was there before.
  await tab.getByTestId("preview-header").dblclick();
  await expect(tab.locator('[role="tree"]')).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await expect(tab.getByTestId("chat")).toBeVisible();
  await expect(tab.getByTestId("drawer")).toBeVisible();
});

test("double-clicking the empty tab strip gives the source the window", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await tab.getByTestId("tabs-blank").dblclick();

  await expect(tab.getByTestId("collapsed-preview")).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  // The file list stays: writing means moving between chapters, and a
  // mode that hides the way to the next one is a mode you leave at once.
  await expect(tab.locator('[role="tree"]')).toBeVisible();
  await expect(tab.getByTestId("drawer")).toBeVisible();
  await expect(tab.getByTestId("chat")).toBeHidden();

  await tab.getByTestId("tabs-blank").dblclick();
  await expect(tab.getByTestId("chat")).toBeVisible();
  await expect(tab.getByTestId("collapsed-preview")).toHaveCount(0);
});

test("a mode gives back the layout it was entered from, not a tidy one", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  // Put the agent away first: coming back from reading should not undo a
  // decision the writer made before they started reading.
  await tab.getByTestId("chat-header").click();
  await expect(tab.getByTestId("chat")).toBeHidden();

  await tab.getByTestId("preview-header").dblclick();
  await expect(tab.locator(".cm-editor")).toBeHidden();

  await tab.getByTestId("preview-header").dblclick();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await expect(tab.getByTestId("chat")).toBeHidden();
});

test("one click on a pane header folds it away", async ({ tab }) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });

  await tab.getByTestId("chat-header").click();
  await expect(tab.getByTestId("chat")).toBeHidden();

  await tab.getByTestId("tabs-blank").click();
  await expect(tab.locator(".cm-editor")).toBeHidden({ timeout: 5_000 });
  await tab.getByTestId("collapsed-source").click();
  await expect(tab.locator(".cm-editor")).toBeVisible();

  await tab.getByTestId("preview-header").click();
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible({
    timeout: 5_000,
  });
});

test("clicking a tab is not clicking the strip it sits in", async ({
  app, project, tab,
}) => {
  // The empty run of the strip folds the pane; a tab must still just be a
  // tab, however close to the blank space it sits.
  await tab.evaluate(
    async ({ base, token, id }) => {
      await fetch(`${base}/api/projects/${id}/file`, {
        method: "PUT",
        headers: { "content-type": "application/json", "x-nexttex-token": token },
        body: JSON.stringify({
          path: "second.tex", text: "x\n", compile: false, create: true,
        }),
      });
    },
    { base: app.base, token: app.token, id: project.id },
  );
  await tab.locator('[role="tree"] [data-path="second.tex"]').click();
  await expect(tab.locator('[data-tab][data-path="second.tex"]')).toBeVisible({
    timeout: 15_000,
  });

  await tab.locator('[data-tab][data-path="main.tex"] button').first().click();
  await tab.waitForTimeout(500);
  await expect(tab.locator(".cm-editor")).toBeVisible();
});

/** Open a second file and leave it in front, so both strips have a tab in
 *  front and a tab that is not. */
async function withSecondFile({ app, project, tab }: any) {
  await fetch(`${app.base}/api/projects/${project.id}/file`, {
    method: "PUT",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ path: "second.tex", text: "x\n", compile: false, create: true }),
  });
  await tab.locator('[role="tree"] [data-path="second.tex"]').click();
  await expect(
    tab.locator('[data-tab][data-path="second.tex"] button[aria-current="true"]'),
  ).toBeVisible({ timeout: 15_000 });
}

test("the tab in front is the header: a click folds, a double-click takes the window", async ({
  app, project, tab,
}) => {
  // A writer with a dozen files open has no empty run left to click, so
  // the tab in front carries the same two gestures on both panes.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await withSecondFile({ app, project, tab });

  const sourceFront = tab.locator('[data-tab][data-path="second.tex"] button[aria-current="true"]');
  await sourceFront.click();
  await expect(tab.locator(".cm-editor")).toBeHidden({ timeout: 5_000 });
  await tab.getByTestId("collapsed-source").click();
  await expect(tab.locator(".cm-editor")).toBeVisible();

  await sourceFront.dblclick();
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await sourceFront.dblclick();
  await expect(tab.getByTestId("collapsed-preview")).toHaveCount(0);

  const previewFront = tab.getByTestId("preview-tab-main.tex");
  await expect(previewFront).toHaveAttribute("aria-current", "true");
  await previewFront.click();
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible({ timeout: 5_000 });
  await tab.getByTestId("collapsed-preview").click();
  await expect(tab.getByTestId("preview-header")).toBeVisible();

  await previewFront.dblclick();
  await expect(tab.getByTestId("collapsed-source")).toBeVisible();
  await previewFront.dblclick();
  await expect(tab.getByTestId("collapsed-source")).toHaveCount(0);
  await expect(tab.locator(".cm-editor")).toBeVisible();
});

test("a double-click on a tab not in front selects it and folds nothing", async ({
  app, project, tab,
}) => {
  // Click one selects the tab; click two lands on a tab that is now in
  // front.  Without a guard that is a fold the writer never asked for.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await withSecondFile({ app, project, tab });
  await tab.locator('[data-tab][data-path="main.tex"] button').first().dblclick();
  await expect(
    tab.locator('[data-tab][data-path="main.tex"] button[aria-current="true"]'),
  ).toBeVisible();
  await tab.waitForTimeout(400);
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await expect(tab.getByTestId("collapsed-source")).toHaveCount(0);
  await expect(tab.getByTestId("collapsed-preview")).toHaveCount(0);
});

test("the two headers are one object", async ({ app, project, tab }) => {
  // Same height, the tab in front open to the pane on both sides, and the
  // empty run answering the pointer the same way.  Read off the computed
  // styles rather than a screenshot, which docs/testing.md asks for.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await withSecondFile({ app, project, tab });
  const measure = (testId: string, front: string) =>
    tab.evaluate(
      ([header, tabSelector]) => {
        const row = document.querySelector(`[data-testid="${header}"]`) as HTMLElement;
        const active = document.querySelector(tabSelector) as HTMLElement;
        const blank = row.querySelector('[data-testid$="-blank"]') as HTMLElement;
        const of = (el: HTMLElement) => getComputedStyle(el);
        return {
          height: row.getBoundingClientRect().height,
          rowBottom: of(row).borderBottomWidth,
          activeBottom: of(active).borderBottomWidth,
          activeBackground: of(active).backgroundColor,
          blankBottom: of(blank).borderBottomWidth,
          blankCursor: of(blank).cursor,
        };
      },
      [testId, front] as const,
    );
  const source = await measure("editor-header", '[data-tab][data-path="second.tex"]');
  const preview = await measure("preview-header", '[data-preview-tab][data-path="main.tex"]');
  // 36 since the overhaul: the page draws the row at 36 with a 2 px
  // underline inside it rather than a border under it.
  expect(source.height).toBe(36);
  expect(preview.height).toBe(36);
  expect(source.rowBottom).toBe("0px");
  expect(preview.rowBottom).toBe("0px");
  expect(source.activeBottom).toBe("0px");
  expect(preview.activeBottom).toBe("0px");
  expect(source.activeBackground).toBe(await tokenColour(tab, "surface"));
  expect(preview.activeBackground).toBe(await tokenColour(tab, "tint-b"));
  expect(source.blankBottom).toBe(preview.blankBottom);
  expect(source.blankCursor).toBe("pointer");
  expect(preview.blankCursor).toBe("pointer");

  // Hovering the empty run tints it, and by the same colour on both.
  const tint = async (testId: string) => {
    const blank = tab.getByTestId(testId);
    const box = (await blank.boundingBox())!;
    await tab.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    return blank.evaluate((el) => getComputedStyle(el).backgroundColor);
  };
  const rest = await tab.getByTestId("tabs-blank").evaluate(
    (el) => getComputedStyle(el).backgroundColor,
  );
  await expect.poll(() => tint("tabs-blank")).not.toBe(rest);
  // Past the 90 ms colour transition, so the value read is the resting
  // hover colour and not a frame of the fade.
  await tab.waitForTimeout(200);
  const sourceTint = await tint("tabs-blank");
  await expect.poll(() => tint("preview-blank")).toBe(sourceTint);
});

/** A token's computed colour, read off a probe painted with it. */
async function tokenColour(tab: import("@playwright/test").Page, token: string) {
  return tab.evaluate((name) => {
    const probe = document.createElement("div");
    probe.style.background = `var(--${name})`;
    document.body.append(probe);
    const colour = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return colour;
  }, token);
}

test("the four headers align and each panel uses its theme surface", async ({ tab }) => {
  await tab.setViewportSize({ width: 1680, height: 1000 });
  const box = async (testId: string) => (await tab.getByTestId(testId).boundingBox())!;
  const background = (testId: string) =>
    tab.getByTestId(testId).evaluate((el) => getComputedStyle(el).backgroundColor);
  const heads = { "title-bar": "surface", "editor-header": "surface-2", "preview-header": "surface", "chat-header": "tint-c" };
  const tops = new Set<number>();
  for (const [head, token] of Object.entries(heads)) {
    const b = await box(head);
    expect(Math.round(b.height), head).toBe(36);
    tops.add(Math.round(b.y));
    expect(await background(head), head).toBe(await tokenColour(tab, token));
  }
  expect([...tops]).toHaveLength(1);
  for (const foot of ["status-strip", "preview-footer"]) {
    expect(Math.round((await box(foot)).height), foot).toBe(28);
    expect(await background(foot), foot).toBe(await tokenColour(tab, foot === "status-strip" ? "surface-2" : "surface"));
  }
  expect(await background("activity-bar")).toBe(await tokenColour(tab, "tint-a"));
  // The top-left home button merges the brand mark and the 2.5D house mark
  // inside the title bar, with the project name sitting cleanly beside it.
  const titleRow = await box("title-bar");
  const homeBtn = await box("switch-project");
  expect(homeBtn.x).toBeGreaterThanOrEqual(titleRow.x);
  expect(await tab.getByTestId("switch-project").locator("svg").count()).toBe(2);
  const name = (await tab.getByTestId("title-bar").locator("span.t-ui-lg").boundingBox())!;
  expect(name.x).toBeGreaterThanOrEqual(homeBtn.x + homeBtn.width);
  // The divider uses the theme line, then the pen on hover.
  const handle = tab.locator(".nx-handle").first();
  expect(await handle.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(await tokenColour(tab, "line"));
  const hint = await tokenColour(tab, "pen");
  await handle.hover();
  await expect.poll(() => handle.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(hint);
  // And it still resizes.
  const before = (await box("drawer")).width;
  const h = (await handle.boundingBox())!;
  await tab.mouse.move(h.x, h.y + 300);
  await tab.mouse.down();
  // A move per two frames, since the handler applies one move a frame:
  // six sent in one burst were partly dropped, and a width read once
  // right after the release caught the drawer 24 px along a 60 px drag
  // (Q-055, as the rail's handle below was).
  const frames = () =>
    tab.evaluate(
      () => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))),
    );
  for (let step = 1; step <= 6; step += 1) {
    await tab.mouse.move(h.x - step * 10, h.y + 300);
    await frames();
  }
  await tab.mouse.up();
  await expect.poll(async () => (await box("drawer")).width).toBeLessThan(before - 30);
});

test("the bar holds its eleven buttons and Settings on a short window", async ({ tab }) => {
  // 800 px high, the shortest laptop: eleven 34 px buttons and Settings
  // at the foot, every one of them inside the window and none clipped.
  await tab.setViewportSize({ width: 1000, height: 800 });
  const bar = tab.getByTestId("activity-bar");
  const ids = ["files", "sections", "search", "papers", "history", "git", "people", "build", "submit", "download", "trash"];
  for (const id of ids) {
    const box = (await tab.getByTestId(`bar-${id}`).boundingBox())!;
    expect(box.y, id).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height, id).toBeLessThanOrEqual(800);
  }
  const settings = (await bar.getByTestId("appearance").first().boundingBox())!;
  expect(settings.y + settings.height).toBeLessThanOrEqual(800);
  const last = (await tab.getByTestId("bar-trash").boundingBox())!;
  expect(settings.y).toBeGreaterThan(last.y + last.height);
});

test("below 1100 the name row shrinks to the mark, and the drawer overlays under the band", async ({ tab }) => {
  await tab.setViewportSize({ width: 1000, height: 1000 });
  await expect(tab.getByTestId("title-bar").locator("span.t-ui-lg")).toHaveCount(0);
  await expect(tab.getByTestId("switch-project").locator("svg").first()).toBeVisible();
  await expect(tab.getByTestId("switch-project").locator("svg").last()).toBeVisible();
  await tab.getByTestId("bar-files").click();
  const drawer = (await tab.getByTestId("drawer").boundingBox())!;
  const row = (await tab.getByTestId("title-bar").boundingBox())!;
  expect(Math.round(drawer.y)).toBe(Math.round(row.y + row.height));
  expect(Math.round(row.width)).toBe(44);
});

test("the name row is as wide as the bar and the drawer, and the name fades and glides when the drawer is narrow", async ({
  app,
  page,
}) => {
  // The writer dragged the drawer narrower than the project's name and
  // found the name running on past the drawer into the editor, the tabs
  // pushed along with it: the left column had no width of its own and
  // grew to the name.  Now the column is the bar, the drawer and its
  // handle, the name fades out at the column's edge, the chevron sits at
  // the row's end, and resting the pointer on the name glides it left
  // until its end is in view.  A long name, since the harness's are short.
  const project = await seedProject(app, `nx-terachem-interface-with-uracil-${Date.now()}`);
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  await openProject(page, project.root);
  await page.setViewportSize({ width: 1680, height: 1000 });
  const box = async (testId: string) => (await page.getByTestId(testId).boundingBox())!;
  const handle = page.locator(".nx-handle").first();
  const drag = async (dx: number) => {
    const h = (await handle.boundingBox())!;
    await page.mouse.move(h.x, h.y + 300);
    await page.mouse.down();
    await page.mouse.move(h.x + dx, h.y + 300, { steps: 8 });
    await page.waitForTimeout(120);
    await page.mouse.up();
    await page.waitForTimeout(120);
  };

  // To the narrowest the drawer goes.
  await drag(-400);
  const drawer = await box("drawer");
  expect(Math.round(drawer.width)).toBe(180);
  const column = await box("left-column");
  const row = await box("title-bar");
  expect(Math.round(column.width)).toBe(44 + 180 + 1);
  expect(Math.round(row.width)).toBe(Math.round(column.width));
  // The source strip starts where the column ends, and nothing of the
  // row reaches past it.
  const strip = await box("editor-header");
  expect(Math.abs(strip.x - (column.x + column.width))).toBeLessThan(1.5);
  const chevron = (await page.getByTestId("title-bar").locator("svg").last().boundingBox())!;
  expect(chevron.x + chevron.width).toBeLessThanOrEqual(row.x + row.width);
  const well = page.getByTestId("project-name");
  await expect(well).toHaveAttribute("data-overflow", "true");
  // The count is the first thing the Files heading gives up.
  await expect(page.getByTestId("file-count")).toBeHidden();
  await expect(page.getByTestId("drawer").getByRole("heading", { name: "Files" })).toBeVisible();

  // Resting the pointer on the name glides it left, and leaving brings it
  // back.  The shift is read from the transform, not from a pixel.
  const shift = () =>
    well.locator(".nx-name").evaluate((el) => {
      const m = getComputedStyle(el).transform;
      const parts = m.startsWith("matrix(") ? m.slice(7, -1).split(",").map(Number) : [1, 0, 0, 1, 0, 0];
      return parts[4];
    });
  expect(await shift()).toBe(0);
  await well.hover();
  await expect.poll(shift, { timeout: 8_000 }).toBeLessThan(-20);
  await page.mouse.move(strip.x + 400, strip.y + 300);
  await expect.poll(shift, { timeout: 4_000 }).toBe(0);

  // Wide enough for the name: nothing fades, nothing moves, the count is
  // back.
  await drag(400);
  expect(Math.round((await box("drawer")).width)).toBe(400);
  await expect(well).not.toHaveAttribute("data-overflow", "true");
  await expect(page.getByTestId("file-count")).toBeVisible();
  await well.hover();
  await page.waitForTimeout(600);
  expect(await shift()).toBe(0);
});

test("the strip's count opens the Build drawer, and the bar's button folds it", async ({ tab }) => {
  // The error list is the Build drawer on the bar: the strip's state
  // words show it and never fold it, the bar's second press folds it,
  // and a double-click on the bar's button starts a build.
  const editor = tab.locator(".cm-content");
  await editor.click();
  await tab.keyboard.press("End");
  await tab.keyboard.type("\n\\badcommand{x}\n");
  await expect(tab.getByTestId("status")).toHaveAttribute("data-state", /error|warn/, {
    timeout: 30_000,
  });
  await tab.getByTestId("status").click();
  await expect(tab.getByTestId("drawer")).toHaveAttribute("data-drawer", "build");
  const list = tab.getByTestId("diagnostics");
  await expect(list).toBeVisible();
  await expect(list.getByTestId("build-state")).toContainText(/error|warning/);
  await expect(list.getByTestId("build-rebuild")).toBeVisible();
  // A second press on the strip shows it still; it never folds.
  await tab.getByTestId("status").click();
  await expect(list).toBeVisible();
  // The bar's button folds it.
  await tab.getByTestId("bar-build").click();
  await expect(list).toHaveCount(0);
  // And a double-click on it shows the drawer and starts a build: the
  // request is what is read, since a fast build can be over before the
  // strip's state is.
  const builds: string[] = [];
  tab.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes("/compile")) builds.push(request.url());
  });
  await tab.getByTestId("bar-build").dblclick();
  await expect(list).toBeVisible();
  await expect.poll(() => builds.length, { timeout: 5_000 }).toBeGreaterThan(0);
});

test("a clean build shows the result and rebuild controls without a tutorial", async ({ app, project, tab }) => {
  // The template has lint findings of its own; a document with nothing
  // to say about it is what the empty drawer is for.
  await fetch(`${app.base}/api/projects/${project.id}/file`, {
    method: "PUT",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({
      path: "main.tex",
      text: "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n",
      compile: true,
    }),
  });
  await tab.getByTestId("bar-build").click();
  const list = tab.getByTestId("diagnostics");
  await expect(list).toBeVisible();
  await expect(list.getByTestId("build-state")).toContainText("no errors, no warnings", { timeout: 60_000 });
  await expect(list).not.toContainText("Compile as you type");
  await expect(list.getByTestId("build-rebuild-everything")).toBeVisible();
  await expect(tab.getByTestId("rebuild-quick")).toBeVisible();
});


test("writing keeps the file list even where the window had hidden it", async ({
  tab,
}) => {
  // Below 1100 the rail folds itself away.  Writing mode is an explicit
  // request for it, so it comes back -- and going back out returns the
  // window to what it was doing on its own.
  await tab.setViewportSize({ width: 1000, height: 900 });
  await expect(tab.getByTestId("drawer")).toHaveCount(0);

  await tab.getByTestId("tabs-blank").dblclick();
  await expect(tab.locator('[role="tree"]')).toBeVisible();
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible();

  await tab.getByTestId("tabs-blank").dblclick();
  await expect(tab.getByTestId("drawer")).toHaveCount(0);
});

test("the agent panel opens and closes from the keyboard, docked", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  // Not Super-A as first asked for: on Linux the window manager takes Super
  // before the browser sees it, Cmd/Ctrl-A alone is Select All, and
  // Cmd/Ctrl-Shift-A is Chrome's own tab search.  Alt keeps the A.
  await tab.keyboard.press("Control+Alt+KeyA");
  await expect(tab.getByTestId("collapsed-claude")).toBeVisible();
  await tab.keyboard.press("Control+Alt+KeyA");
  await expect(composer(tab)).toBeVisible();
});

test("the same shortcut works on the overlay, and leaves the caret in the box", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await chatAway(tab);
  await tab.keyboard.press("Control+Alt+KeyA");
  await chatThere(tab);
  // A shortcut that opens a panel you then have to click into has saved
  // nobody anything.
  await expect(composer(tab)).toBeFocused();
  await tab.keyboard.press("Control+Alt+KeyA");
  await chatAway(tab);
});

test("the pill says its shortcut on hover, in both forms, and not on its face", async ({ tab }) => {
  // The writer's choice on the direction page: the redrawn pill, without
  // the shortcut drawn on it, and the Windows and Mac forms as a tooltip.
  await tab.setViewportSize({ width: 1200, height: 1000 });
  const pill = tab.getByTestId("agent-button-claude");
  await expect(pill).toBeVisible();
  await expect(pill).toHaveText("Claude Code");
  await expect(pill).toHaveAttribute("title", /Ctrl-Alt-A/);
  await expect(pill).toHaveAttribute("title", /⌘⌥A/);
  await expect(pill).toHaveAttribute("aria-label", /Show Claude/);
  // The kit's card: the card's radius and the float, no border.
  const box = await pill.evaluate((el) => {
    const s = getComputedStyle(el);
    return { radius: s.borderTopLeftRadius, border: s.borderTopWidth, height: el.getBoundingClientRect().height };
  });
  expect(box.radius).toBe("12px");
  expect(box.border).toBe("0px");
  expect(Math.round(box.height)).toBe(32);
});

test("reaching for the preview puts the overlay away", async ({ tab }) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await tab.getByTestId("agent-button-claude").click();
  await chatThere(tab);
  // The panel lies over the preview at this width, so the click that means
  // "let me read this" is the one that should give the width back.
  await tab.getByTestId("preview-pane").click({ position: { x: 20, y: 200 } });
  await chatAway(tab);
});

test("the docked panel is not closed by a click on the preview", async ({
  tab,
}) => {
  // Nothing is covered at this width, so nothing needs to get out of the
  // way -- and a panel that vanished on every click into the page would be
  // unusable.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  await tab.getByTestId("preview-pane").click({ position: { x: 20, y: 200 } });
  await chatThere(tab);
});

test("reading mode still gives the overlay back", async ({ tab }) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await tab.getByTestId("agent-button-claude").click();
  await chatThere(tab);
  // The header is a control, not "the page": closing the overlay from it
  // would be saved as the layout reading mode was entered from, and
  // leaving reading mode would then give back a window with no agent in
  // it.
  // The same spot twice, which is the gesture a writer actually makes.
  // Near the left edge, because at this width the overlay covers the
  // middle of the header before the mode starts -- and because the left of
  // this bar has to stay the label rather than becoming the project
  // switcher, or the second click leaves the document.
  const header = tab.getByTestId("preview-header");
  await header.dblclick({ position: { x: 20, y: 16 } });
  await expect(tab.getByTestId("drawer")).toHaveCount(0);
  await header.dblclick({ position: { x: 20, y: 16 } });
  await chatThere(tab);
  await expect(tab.locator(".cm-editor")).toBeVisible();
});

/** Escape closes the agent panel, from inside the agent panel.
 *
 *  The shortcut that opens it leaves the caret in the composer, which is
 *  what makes the two a pair.  It is deliberately not a global binding:
 *  Escape is also how a keyboard leaves CodeMirror, where Tab indents.
 */
test("the terminal handles Escape and the panel shortcut still closes it", async ({ tab }) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  await composer(tab).last().focus();
  await tab.keyboard.press("Escape");
  await chatThere(tab);
  await tab.keyboard.press("Control+Alt+KeyA");
  await expect(tab.getByTestId("collapsed-claude")).toBeVisible();
});

test("the overlay leaves Escape to the terminal and closes on its shortcut", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await chatAway(tab);
  await tab.keyboard.press("Control+Alt+KeyA");
  await chatThere(tab);
  await expect(composer(tab)).toBeFocused();
  await tab.keyboard.press("Escape");
  await chatThere(tab);
  await tab.keyboard.press("Control+Alt+KeyA");
  await chatAway(tab);
});

test("escape closes the panel and never opens it", async ({ tab }) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await chatAway(tab);
  // A key that summoned a panel out of nothing would be a surprise, and
  // there is a shortcut for opening.
  await tab.keyboard.press("Escape");
  await chatAway(tab);
});

test("escape in the editor is the editor's, not the panel's", async ({ tab }) => {
  // Escape is how a keyboard gets out of CodeMirror, where Tab indents
  // rather than moving on.  A global binding took that away and shut the
  // panel instead, which is the regression this stands guard over.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Escape");
  await chatThere(tab);
});

test("escape leaves the panel alone while a box elsewhere has the caret", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  await tab.getByTestId("file-search-open").click();
  await tab.getByTestId("file-search").fill("main");
  await tab.keyboard.press("Escape");
  await chatThere(tab);
});

test("escape closes the popover in front of the panel, not the panel", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  // Escape belongs to the innermost thing that can be dismissed.
  await tab.getByTestId("appearance").first().click();
  await expect(tab.getByRole("dialog", { name: "Settings" })).toBeVisible();
  await tab.keyboard.press("Escape");
  await expect(tab.getByRole("dialog", { name: "Settings" })).toBeHidden();
  await chatThere(tab);
});

/** The agent is reachable with a mouse in every layout.
 *
 *  It used to be two controls that were never both present, and the one
 *  below 1400px lived inside the editor pane -- which is hidden when the
 *  source is folded and when the preview has the window below 900px. In
 *  both of those the only route to the agent was the keyboard.
 */
test("the agent can be reached with the source folded away", async ({ tab }) => {
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await chatAway(tab);
  // Fold the source: the old button went with it.
  await tab.getByTestId("tabs-blank").click();
  await expect(tab.getByTestId("collapsed-source")).toBeVisible();
  await tab.getByTestId("agent-button-claude").click();
  await chatThere(tab);
});

test("the agent can be reached below 900 with the preview showing", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 800, height: 900 });
  await chatAway(tab);
  await tab.getByRole("button", { name: "Preview" }).first().click();
  await tab.getByTestId("agent-button-claude").click();
  await chatThere(tab);
});

test("a parked overlay cannot be reached, and cannot drag the layout", async ({
  tab,
}) => {
  // The overlay is slid off the edge with a transform, which leaves it laid
  // out and hit-testable.  Clicking anything inside it made the browser
  // scroll it into view and take the whole shell with it: the rail ended up
  // at x=-271 and the editor's text was clipped at x=0.  Found by a design
  // review of the rendered screens, not by any assertion here.
  await tab.setViewportSize({ width: 1300, height: 900 });
  await chatAway(tab);

  const geometry = () =>
    tab.evaluate(() => {
      const shell = document.querySelector(".bg-surround") as HTMLElement;
      const rail = document
        .querySelector('[role="tree"]')
        ?.closest(".nx-pane") as HTMLElement | null;
      return {
        scroll: shell?.scrollLeft ?? -1,
        railX: rail ? Math.round(rail.getBoundingClientRect().x) : null,
      };
    });

  // The drawer sits after the 44 px bar.
  expect(await geometry()).toEqual({ scroll: 0, railX: 44 });
  // Nothing inside a panel nobody can see is focusable or clickable.
  await expect(tab.getByTestId("model-open")).toBeHidden();
  await expect(tab.getByTestId("chat-panel")).toHaveAttribute("inert", "");
  expect(await geometry()).toEqual({ scroll: 0, railX: 44 });

  // And it all comes back when the panel is actually opened.
  await tab.keyboard.press("Control+Alt+KeyA");
  await chatThere(tab);
  expect((await geometry()).railX).toBe(44);
});

/** Where the layout actually sits, in viewport pixels: what a screenshot of
 *  the window would show rather than what the classes say it should. */
const placement = (page: any) =>
  page.evaluate(() => {
    // The shell is the outermost of these, so it is first in document
    // order; the PDF pane carries the same ground colour further down.
    const shell = document.querySelector(".bg-surround") as HTMLElement;
    const rail = document
      .querySelector('[role="tree"]')
      ?.closest(".nx-pane") as HTMLElement | null;
    const panel = document.querySelector(
      "[data-testid=chat-panel]",
    ) as HTMLElement;
    const pill = document.querySelector(
      "[data-testid^=agent-button-]",
    ) as HTMLElement;
    const box = panel.getBoundingClientRect();
    return {
      scroll: Math.round(shell.scrollLeft),
      railX: rail ? Math.round(rail.getBoundingClientRect().x) : null,
      // How much of the shell's own ground is showing to the right of the
      // panel.  The black band in the report was this, and it was as wide
      // as the panel itself.
      gap: Math.round(shell.getBoundingClientRect().right - box.right),
      // The pill is `position: fixed`, so it cannot move.  If it ends up
      // over the panel, the panel moved out from under it.  It leaves the
      // document while the overlay is open, so there is nothing to sit
      // inside the panel then.
      pillInsidePanel: pill
        ? pill.getBoundingClientRect().right > box.left + 1
        : false,
    };
  });

for (const scale of [100, 110]) {
  test(`opening the overlay never drags the layout, at ${scale}%`, async ({
    tab,
  }) => {
    // The parked panel is held outside the shell by a transform, so while
    // it is sliding in the composer is still beyond the right edge -- and
    // `toggleChat` puts the caret in that composer 60ms after opening it.
    // A bare `focus()` has the browser scroll the composer into view, and
    // the shell is `overflow: hidden`, which hides the scrollbar but is
    // still a scroll container.  What that leaves is the rail off the
    // screen, the editor's gutter clipped at x=0, and a band of bare
    // ground down the right the width of the panel.  Reported from a
    // screenshot; intermittent in life because it turns on how far the
    // slide had got by the time the focus landed, and on whether anything
    // later relaid the shell out and clamped the offset away.
    //
    // Holding the panel where it is parked takes the timing out of it.  It
    // is the same position the slide passes through, and the caret lands
    // in it either way, so a focus that can scroll the shell will scroll
    // it every time rather than on the runs where the machine was slow.
    if (scale !== 100) {
      await tab.evaluate((value: number) => {
        localStorage.setItem("nexttex.ui.scale", String(value));
      }, scale);
      await tab.reload();
      await tab.locator(".cm-editor").waitFor({ timeout: 20_000 });
    }
    // 1300px is an overlay at either size, and still wide enough at both to
    // keep the file rail on screen, which is what shows the drag.
    await tab.setViewportSize({ width: 1300, height: 900 });
    await chatAway(tab);
    const held = await tab.addStyleTag({
      content:
        '[data-testid="chat-panel"] { transform: translateX(100%) !important;' +
        " transition: none !important; }",
    });

    await tab.keyboard.press("Control+Alt+KeyA");
    await chatThere(tab);
    // Past the 60ms the focus waits for, with frames to spare.
    await tab.waitForTimeout(300);
    const opening = await placement(tab);
    expect(
      opening.scroll,
      "the caret landing in the composer scrolled the shell sideways",
    ).toBe(0);
    // The drawer sits after the 44 px bar, in viewport pixels at the scale.
    expect(opening.railX, "the file rail was dragged off the left").toBe(Math.round(44 * scale / 100));

    // And with the panel let go, it covers the right edge, with the pill
    // that opened it still outside it.
    await held.evaluate((tag: HTMLElement) => tag.remove());
    await tab.waitForTimeout(400);
    const settled = await placement(tab);
    expect(settled.scroll, "the shell is scrolled sideways").toBe(0);
    expect(settled.railX, "the file rail was dragged off the left").toBe(Math.round(44 * scale / 100));
    expect(
      Math.abs(settled.gap),
      "a band of bare ground beside the panel",
    ).toBeLessThanOrEqual(1);
    expect(
      settled.pillInsidePanel,
      "the agent pill is sitting inside the panel",
    ).toBe(false);
  });
}

test("the agent button leaves while the panel it opens is showing", async ({
  tab,
}) => {
  // It used to stay, moved aside by the panel's width, and on a narrow
  // window it once landed inside the overlay: over the model popover, two
  // pixels above Send, and across the corner of the box you type into.
  // Now the open column's own fold control is the one way to close it, so
  // the pill is not in the document at all while the column shows, and
  // is back the moment it is parked.
  await tab.setViewportSize({ width: 1300, height: 900 });
  await expect(tab.getByTestId("agent-button-claude")).toBeVisible();
  await openTheAgentPanel(tab);
  await expect(tab.getByTestId("agent-button-claude")).toHaveCount(0);
  await tab.getByRole("button", { name: "Fold this panel away" }).click();
  await chatAway(tab);
  await expect(tab.getByTestId("agent-button-claude")).toBeVisible();
});

/** The three states of the agent column, and what stands for it in each.
 *
 *  Open, in either form: the column itself, with its fold control, and no
 *  pill.  Docked and folded: a strip at the right edge, like the Source
 *  and Preview strips, and no pill.  Overlaid and parked: the pill, since
 *  nothing else on screen stands for the column then.  Before this the
 *  pill floated in all three, which made it a second control for closing
 *  an open column and left a folded docked column with no strip at all.
 */
test("a docked column folds to a strip, and the pill belongs to the overlay", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await chatThere(tab);
  await expect(tab.getByTestId("agent-button-claude")).toHaveCount(0);
  await expect(tab.getByTestId("collapsed-claude")).toHaveCount(0);

  await tab.getByRole("button", { name: "Fold this panel away" }).click();
  const strip = tab.getByTestId("collapsed-claude");
  await expect(strip).toBeVisible();
  // A name, not a pane: "Show Claude", where the others say "Show source".
  await expect(strip).toHaveAccessibleName("Show Claude Code");
  await expect(tab.getByTestId("agent-button-claude")).toHaveCount(0);
  // The strip is the right edge of the row, where the column was.
  const stripBox = (await strip.boundingBox())!;
  expect(Math.round(stripBox.x + stripBox.width)).toBe(1600);

  await strip.click();
  await chatThere(tab);
  await expect(strip).toHaveCount(0);
  // Opening from the strip is opening on purpose, so the caret goes in.
  await expect(composer(tab)).toBeFocused();

  // Narrower, the same column overlays, and the strip gives way to the pill.
  await tab.setViewportSize({ width: 1200, height: 1000 });
  await chatAway(tab);
  await expect(tab.getByTestId("collapsed-claude")).toHaveCount(0);
  await expect(tab.getByTestId("agent-button-claude")).toBeVisible();
});

test("the rail's handle resizes the rail rather than selecting the editor", async ({
  tab,
}) => {
  // R-111. Two sweep shots that should have differed did not: the rail was
  // at the same 240 pixels before and after a drag, and the only change
  // between the two images was a text selection inside the editor, in both
  // themes. So the press never reached the handle. The visible divider is
  // one pixel and the thing that answers a press is a nine-pixel span that
  // overhangs it, half into the pane on each side, and the half over the
  // editor is the half that has to win.
  const rail = tab.locator('[data-testid="chat"]').first();
  const handle = tab.locator(".nx-handle").first();
  await expect(handle).toBeVisible();

  const before = await tab.evaluate(() =>
    Math.round(
      document.querySelector('[role="tree"]')?.closest(".nx-pane")
        ?.getBoundingClientRect().width ?? 0,
    ),
  );
  expect(before).toBeGreaterThan(0);

  const box = (await handle.boundingBox())!;
  const middle = box.y + box.height / 2;
  // From the half of the hit zone that hangs over the editor, which is the
  // side the record says loses.
  await tab.mouse.move(box.x + box.width / 2 + 3, middle);
  await tab.mouse.down();
  // A move per frame, because the handler is throttled with
  // `requestAnimationFrame`: ten steps dispatched in one tick are nine
  // moves the app never sees, and the last one can land after the release.
  // Two frames after each move, rather than a fixed 40 ms, which a loaded
  // machine could spend before the first frame came (Q-055).
  const frames = () =>
    tab.evaluate(
      () => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))),
    );
  for (const step of [25, 50, 75, 100]) {
    await tab.mouse.move(box.x + step, middle);
    await frames();
  }
  await tab.mouse.up();

  await expect
    .poll(() =>
      tab.evaluate(() =>
        Math.round(
          document.querySelector('[role="tree"]')?.closest(".nx-pane")
            ?.getBoundingClientRect().width ?? 0,
        ),
      ),
    )
    .toBeGreaterThan(before + 40);

  // And nothing was selected on the way past, which is the other half of
  // what those two shots showed.
  const selected = await tab.evaluate(() =>
    (window.getSelection()?.toString() ?? "").trim(),
  );
  expect(selected).toBe("");
  expect(rail).toBeTruthy();
});

/** The two modes from the keyboard.
 *
 *  The gesture that enters writing mode is a double click on the empty run
 *  of the tab strip, and that run shrinks to nothing as tabs fill the
 *  strip.  Asked which handle should replace it, the writer chose a
 *  shortcut, so these are the route that never shrinks.
 */
test("Ctrl-Alt-R is reading mode, and again gives the layout back", async ({ tab }) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  // Put the agent away first: coming back should not undo a decision
  // made before reading started.
  await tab.getByTestId("chat-header").click();
  await expect(tab.getByTestId("chat")).toBeHidden();
  await tab.locator(".cm-content").click();

  await tab.keyboard.press("Control+Alt+r");
  await expect(tab.getByTestId("drawer")).toHaveCount(0);
  await expect(tab.getByTestId("collapsed-source")).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeHidden();
  await expect(tab.getByTestId("preview-header")).toBeVisible();

  await tab.keyboard.press("Control+Alt+r");
  await expect(tab.locator('[role="tree"]')).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await expect(tab.getByTestId("drawer")).toBeVisible();
  // The agent stays put away, exactly as it was.
  await expect(tab.getByTestId("chat")).toBeHidden();
});

test("Ctrl-Alt-E is writing mode, keeps the file list, and again gives the layout back", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 1000 });
  await tab.locator(".cm-content").click();

  await tab.keyboard.press("Control+Alt+e");
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await expect(tab.locator('[role="tree"]')).toBeVisible();
  await expect(tab.getByTestId("drawer")).toBeVisible();
  await expect(tab.getByTestId("chat")).toBeHidden();

  await tab.keyboard.press("Control+Alt+e");
  await expect(tab.getByTestId("chat")).toBeVisible();
  await expect(tab.getByTestId("collapsed-preview")).toHaveCount(0);
});

test("the shortcut works when the empty run is gone, and so does the tab in front", async ({
  app, project, tab,
}) => {
  // Eight files open: the blank run of the strip is gone, and the
  // shortcut is the only way into writing mode.
  for (let i = 1; i <= 8; i += 1) {
    await fetch(`${app.base}/api/projects/${project.id}/file`, {
      method: "PUT",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({
        path: `chapter-${i}.tex`, text: `% ${i}\n`, compile: false, create: true,
      }),
    });
  }
  await tab.setViewportSize({ width: 1600, height: 1000 });
  for (let i = 1; i <= 8; i += 1) {
    await tab.locator(`[role="tree"] [data-path="chapter-${i}.tex"]`).click({ timeout: 15_000 });
    await expect(tab.locator(`[data-tab][data-path="chapter-${i}.tex"]`)).toBeVisible({
      timeout: 15_000,
    });
  }
  const blank = (await tab.getByTestId("tabs-blank").boundingBox())!;
  expect(blank.width).toBeLessThan(8);

  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+Alt+e");
  await expect(tab.getByTestId("collapsed-preview")).toBeVisible();
  await tab.keyboard.press("Control+Alt+e");
  await expect(tab.getByTestId("collapsed-preview")).toHaveCount(0);

  // And the tab in front is a handle that never shrinks away either.
  await tab.locator('[data-tab][data-path="chapter-8.tex"] button[aria-current="true"]').click();
  await expect(tab.locator(".cm-editor")).toBeHidden({ timeout: 5_000 });
});
