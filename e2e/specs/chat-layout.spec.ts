import { openWorkspace } from "../session";
import { test, expect } from "@playwright/test";
import { startServer, seedProject, type Instance } from "../server";

/** Where the agent panel is, through every way it can change.
 *
 *  It has two arrangements -- a docked column when the window is wide
 *  enough, an overlay when it is not -- and the width at which it swaps is
 *  1400px of layout space. The swap is where this goes wrong: the panel's
 *  class comes from which arrangement it is in, and its width and its
 *  neighbours come from the measured width, and for a while those were two
 *  separate pieces of state that could disagree for a render. What that
 *  looks like is a panel pushed off to one side with an empty box of
 *  exactly its own size beside it -- reported, and not reproducible on
 *  purpose, which is the shape of a race.
 *
 *  So this asserts the invariant rather than the mechanism: the layout
 *  never scrolls sideways, and the panel is either flush with the right
 *  edge or not on screen at all.
 */

let app: Instance;
let project: { id: string; root: string };

test.beforeAll(async () => {
  app = await startServer();
  project = await seedProject(app, `layout-${Date.now()}`);
});

test.afterAll(async () => {
  await app?.stop();
});

type Fault = {
  label: string;
  shellScroll: number;
  scrollW: number;
  clientW: number;
  right: number;
};

async function settled(page: any, label: string, faults: Fault[]) {
  // Past the slide, --dur-move in styles.css (180 ms), with room to spare,
  // so an animation in flight is not read as a fault.
  await page.waitForTimeout(420);
  const info = await page.evaluate(() => {
    const panel = document.querySelector("[data-testid=chat-panel]") as HTMLElement | null;
    if (!panel) return null;
    const box = panel.getBoundingClientRect();
    // The shell as well as the document.  The document never scrolled for
    // this bug: it was the shell, one element in, that the browser moved
    // when the caret landed in a composer still outside it.
    const shell = document.querySelector(".bg-surround") as HTMLElement;
    return {
      shellScroll: shell ? Math.round(shell.scrollLeft) : 0,
      scrollW: document.documentElement.scrollWidth,
      clientW: document.documentElement.clientWidth,
      right: Math.round(box.right),
      width: Math.round(box.width),
      hidden: getComputedStyle(panel).visibility === "hidden",
      panels: document.querySelectorAll("[data-testid=chat-panel]").length,
    };
  });
  if (!info) return;
  // Exactly one, ever: two mounts of the same panel is the other way this
  // family of bug happens.
  expect(info.panels).toBe(1);
  if (info.scrollW > info.clientW + 1) {
    faults.push({ label: `${label}: the page scrolls sideways`, ...info });
  }
  if (info.shellScroll > 1) {
    faults.push({ label: `${label}: the shell scrolls sideways`, ...info });
  }
  if (!info.hidden && info.right > info.clientW + 1) {
    faults.push({ label: `${label}: the panel hangs off the right`, ...info });
  }
  if (!info.hidden && info.width > 0 && info.right < info.clientW - 1) {
    faults.push({ label: `${label}: a gap to the right of the panel`, ...info });
  }
}

test("the panel stays where it belongs through every change", async ({ browser }) => {
  const faults: Fault[] = [];
  const context = await browser.newContext({ viewport: { width: 1600, height: 900 } });
  const page = await context.newPage();
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
  await page.locator(".cm-editor").waitFor({ timeout: 45_000 });

  for (let round = 0; round < 3; round += 1) {
    await page.keyboard.press("Control+Alt+a");
    await settled(page, `toggle ${round}`, faults);
  }

  // Across the breakpoint in both directions, and either side of it.
  for (const width of [1380, 1420, 1399, 1401, 1300, 1600]) {
    await page.setViewportSize({ width, height: 900 });
    await settled(page, `at ${width}px`, faults);
    await page.keyboard.press("Control+Alt+a");
    await settled(page, `at ${width}px, toggled`, faults);
  }

  expect(faults).toEqual([]);
  await context.close();
});

test("the panel stays where it belongs at every interface size", async ({
  browser,
}) => {
  // The interface size is a `zoom` on the root, so stepping it changes the
  // space the layout has to arrange in without the window changing size and
  // without a `resize` to notice it by.  At 1500px the app crosses the
  // 1400px breakpoint on the size alone: 100% is a docked column and every
  // size above it is an overlay, so this walks the same swap the resize
  // sweep above walks, by the other route.
  const faults: Fault[] = [];
  const context = await browser.newContext({
    viewport: { width: 1500, height: 900 },
  });
  const page = await context.newPage();
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
  await page.locator(".cm-editor").waitFor({ timeout: 45_000 });

  for (const size of ["100%", "110%", "125%", "150%"]) {
    if (size !== "100%") {
      await page.getByTestId("appearance").first().click();
      await page.getByRole("button", { name: "Larger interface" }).click();
      await page.keyboard.press("Escape");
    }
    await settled(page, `at ${size}`, faults);
    await page.keyboard.press("Control+Alt+a");
    await settled(page, `at ${size}, opened`, faults);
    await page.keyboard.press("Control+Alt+a");
    await settled(page, `at ${size}, closed again`, faults);
  }

  expect(faults).toEqual([]);
  await context.close();
});

test("a narrow window never docks it, not even for a frame", async ({ browser }) => {
  // The panel used to paint as a docked column and be moved a render
  // later, because the flag saying which arrangement it was in was state
  // synced from the width by an effect rather than read from the width.
  //
  // Checking after things settle would pass either way -- the effect
  // corrects it within a frame or two. So every frame is sampled, from
  // before the page has run any of its own script.
  const context = await browser.newContext({ viewport: { width: 1200, height: 900 } });
  const page = await context.newPage();
  await page.addInitScript(() => {
    (window as any).__seen = new Set<string>();
    const look = () => {
      const panel = document.querySelector("[data-testid=chat-panel]");
      if (panel) (window as any).__seen.add(getComputedStyle(panel).position);
      requestAnimationFrame(look);
    };
    requestAnimationFrame(look);
  });
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
  await page.locator(".cm-editor").waitFor({ timeout: 45_000 });
  await page.waitForTimeout(800);

  const seen = await page.evaluate(() => [...(window as any).__seen]);
  // Below the breakpoint it is an overlay, and it is only ever that.
  expect(seen).toEqual(["absolute"]);
  await context.close();
});

test("the line saying what the agent is doing gets the room it has", async ({
  browser,
}) => {
  // R-110. Two `flex-1` siblings in the header: the activity line and a
  // spacer whose job is to push Stop to the right. Flex splits the slack
  // between them equally, so the line clipped at half the width it could
  // have had, with a hundred-odd pixels of nothing beside it, on a panel
  // 320px wide where every pixel is the difference between reading
  // `Read chapters/02_theory.tex` and reading `Read chapte…`. The spacer
  // is only needed when there is no activity line to do its job.
  const context = await browser.newContext({ viewport: { width: 1600, height: 900 } });
  const page = await context.newPage();
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
  await page.locator(".cm-editor").waitFor({ timeout: 45_000 });
  // The toggle, not an opener: at this width the panel may already be
  // there, and pressing it once would be what closed it.
  const composer = page.locator("textarea");
  for (let tries = 0; tries < 4; tries += 1) {
    if (await composer.isVisible()) break;
    await page.keyboard.press("Control+Alt+a");
    await page.waitForTimeout(400);
  }
  await expect(composer).toBeVisible({ timeout: 20_000 });
  await composer.click();
  await composer.fill("#script:working\nRead the theory chapter.");
  await page.getByRole("button", { name: "Send" }).click();

  const working = page.getByTestId("working");
  await expect(working).toBeVisible({ timeout: 20_000 });
  const room = await working.evaluate((element) => {
    const header = element.parentElement!;
    const label = element.querySelector("span.truncate") as HTMLElement;
    return {
      // Nothing else in the header is claiming a share of the slack.
      spacers: header.querySelectorAll(":scope > span.flex-1:not([data-testid])").length,
      text: label.textContent ?? "",
      clipped: label.scrollWidth > label.clientWidth + 1,
    };
  });

  expect(room.spacers).toBe(0);
  expect(room.text).toContain("02_theory.tex");
  expect(room.clipped).toBe(false);
  await context.close();
});
