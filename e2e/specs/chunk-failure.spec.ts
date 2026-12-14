import { openWorkspace } from "../session";
import { test, expect } from "@playwright/test";
import { startServer, seedProject, type Instance } from "../server";

/** What happens when part of the interface is not there.
 *
 *  The interface is split into chunks fetched when first needed, and their
 *  names carry a content hash, so an update replaces all of them. A tab
 *  that was already open is then holding an `index.html` naming files the
 *  server no longer has -- and NextTex updates itself while people are
 *  looking at it, so this is an ordinary Tuesday rather than an edge case.
 *
 *  There was no error boundary anywhere in the application. React unwound
 *  past every component and unmounted the tree, leaving a black window with
 *  no message and no way back, for a fault a reload would have fixed.
 */

let app: Instance;
/** The chip's chunk, and the same chunk asked for again with a query. */
const COLLABORATORS = /\/assets\/Collaborators-[^/?]+\.js(\?.*)?$/;
let project: { id: string; root: string };

test.beforeAll(async () => {
  app = await startServer();
  project = await seedProject(app, `chunk-${Date.now()}`);
});

test.afterAll(async () => {
  await app?.stop();
});

test("a missing chunk does not leave a black window", async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();

  // Gone every time, so the one automatic reload is used up and the
  // message is what is left. In the real case the reload is the fix. A
  // 404, as the server's static mount answers for a file an update
  // replaced: the boundary asks for the chunk itself before reloading, and
  // a request that cannot be made at all is a network, not an update.
  await page.route("**/assets/Pdf-*.js", (route) => route.fulfill({ status: 404 }));

  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false })
    .first().click();

  // Something legible, rather than nothing at all.
  await expect(page.getByTestId("interface-failed")).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByTestId("interface-failed"))
    .toContainText("could not be loaded");
  const failure = page.getByTestId("interface-failed");
  await expect(failure).not.toContainText("your work is on disk");
  await expect(failure.locator("details")).not.toHaveAttribute("open");
  await failure.getByText("Error details").click();
  await expect(failure.locator("details")).toHaveAttribute("open");
  await expect(page.getByRole("button", { name: "Reload" })).toBeVisible();

  // And only the pane is lost. The preview has a boundary of its own, so a
  // chunk that will not load costs the pane rather than the window, and the
  // writing carries on in the half of the screen that still works.
  await expect(page.locator(".cm-editor")).toBeVisible();
});

test("it reloads itself once before giving up", async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();

  let loads = 0;
  page.on("load", () => (loads += 1));

  // Gone for the whole of the first page's life, there on the next: what
  // an update looks like from a tab that was already open. Keyed on the
  // load count rather than on a request count, because the build also
  // emits a modulepreload for the same file -- failing only the first
  // request kills the preload, which nothing is waiting on, and the import
  // that follows then succeeds and there is no fault to recover from.
  await page.route("**/assets/Pdf-*.js", (route) =>
    loads <= 1 ? route.fulfill({ status: 404 }) : route.continue(),
  );

  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false })
    .first().click();

  // Waited for explicitly. The editor is up on the first load already --
  // the fault is confined to the preview -- so asserting on the editor
  // would pass before the reload had even been decided on.
  await expect.poll(() => loads, { timeout: 30_000 }).toBeGreaterThan(1);

  // The writer sees the app, not an apology: after an update one reload is
  // the entire fix, and asking them to do it by hand is asking them to
  // guess.
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  await expect(page.getByTestId("interface-failed")).toHaveCount(0);
});

test("a second update in the same tab reloads it again", async ({ browser }) => {
  // The marker said "yes" for the life of the tab, so the tab that had
  // reloaded after one update showed the failure screen after the next.
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  let loads = 0;
  page.on("load", () => (loads += 1));
  await openWorkspace(page, app);
  // As though an earlier update had reloaded this tab onto another commit.
  await page.evaluate(() =>
    sessionStorage.setItem("nexttex.reloadedAfterChunkError", "0000000"));
  await page.route("**/assets/Pdf-*.js", (route) =>
    loads <= 1 ? route.fulfill({ status: 404 }) : route.continue(),
  );
  await page.getByText(project.root.split("/").pop()!, { exact: false })
    .first().click();
  await expect.poll(() => loads, { timeout: 30_000 }).toBeGreaterThan(1);
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  await expect(page.getByTestId("interface-failed")).toHaveCount(0);
  await context.close();
});

test("a chunk that fails again on the same commit shows the screen", async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  let loads = 0;
  page.on("load", () => (loads += 1));
  await page.route("**/assets/Pdf-*.js", (route) => route.fulfill({ status: 404 }));
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false })
    .first().click();
  await expect(page.getByTestId("interface-failed")).toBeVisible({ timeout: 45_000 });
  // One reload, then the screen: never a loop.
  await page.waitForTimeout(2_000);
  expect(loads).toBe(2);
  await context.close();
});

test("a chunk the network dropped does not reload the tab", async ({ browser }) => {
  // The laptop's tab reloaded ten times from 8 to 17 November 2026 with its
  // network down and the socket not yet saying so. Asked for again, the
  // chunk cannot be reached at all, so a reload would land on nothing.
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  let loads = 0;
  page.on("load", () => (loads += 1));
  await page.route("**/assets/Pdf-*.js", (route) => route.abort());
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false })
    .first().click();
  await expect(page.getByTestId("interface-failed")).toBeVisible({ timeout: 45_000 });
  await expect(page.getByTestId("interface-failed")).toContainText("not answering");
  await page.waitForTimeout(2_000);
  expect(loads).toBe(1);
  await expect(page.locator(".cm-editor")).toBeVisible();
  await context.close();
});

test("a collaborators chip that will not load leaves the window alone", async ({ browser }) => {
  // The chip at the strip's end is a chunk of its own, and its failure
  // replaced the whole window, editor and all.
  const open = async (block: boolean) => {
    const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
    const page = await context.newPage();
    if (block) {
      // The first attempt fails; every retry hangs, as a fetch does on a
      // network that is not back yet, so the chip stays suspended.
      await page.route(COLLABORATORS, (route) =>
        route.request().url().includes("retry=") ? new Promise<void>(() => {}) : route.abort());
    }
    await openWorkspace(page, app);
    await page.getByText(project.root.split("/").pop()!, { exact: false })
      .first().click();
    await page.getByText("main.tex", { exact: false }).first().click();
    await expect(page.locator(".cm-content")).toContainText("documentclass", {
      timeout: 30_000,
    });
    return { context, page };
  };
  const mine = await open(true);
  let loads = 0;
  mine.page.on("load", () => (loads += 1));
  const theirs = await open(false);
  // The other window has the chip, so a collaborator is present for both.
  // Counted rather than seen: that window's source pane can open folded,
  // which hides the strip the chip sits on.
  await expect(theirs.page.getByTestId("collaborators")).toHaveCount(1, { timeout: 20_000 });
  // Past the first timed retry, which is still waiting on the network: the
  // window around the chip stays as it was while it waits.
  await mine.page.waitForTimeout(8_000);
  await expect(mine.page.getByTestId("collaborators")).toHaveCount(0);
  await expect(mine.page.getByTestId("interface-failed")).toHaveCount(0);
  // The window is still the project's: its tree, and the editor mounted.
  await expect(mine.page.getByRole("tree")).toBeVisible();
  await expect(mine.page.locator(".cm-editor")).toHaveCount(1);
  expect(loads).toBe(0);
  await theirs.context.close();
  await mine.context.close();
});

test("a collaborators chip that failed once comes back by itself", async ({ browser }) => {
  // The laptop woke from standby for a few seconds, the chip's fetch
  // failed with the Wi-Fi not yet up, and the stream never noticed, so
  // the chip stayed missing until a reload. It is now tried again on a
  // clock, and the browser fetches the chunk afresh.
  const theirs = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const theirPage = await theirs.newPage();
  await openWorkspace(theirPage, app);
  await theirPage.getByText(project.root.split("/").pop()!, { exact: false }).first().click();

  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  let attempts = 0;
  await page.route(COLLABORATORS, (route) => {
    attempts += 1;
    return attempts === 1 ? route.abort("internetdisconnected") : route.continue();
  });
  let loads = 0;
  page.on("load", () => (loads += 1));
  await openWorkspace(page, app);
  await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
  await page.getByText("main.tex", { exact: false }).first().click();
  await expect(page.locator(".cm-content")).toContainText("documentclass", { timeout: 30_000 });
  await expect.poll(() => attempts, { timeout: 20_000 }).toBeGreaterThanOrEqual(1);
  // Counted rather than seen, as above: the strip can open folded.
  await expect(page.getByTestId("collaborators")).toHaveCount(1, { timeout: 20_000 });
  expect(attempts).toBe(2);
  expect(loads).toBe(1);
  await expect(page.getByTestId("interface-failed")).toHaveCount(0);
  await theirs.close();
  await context.close();
});
