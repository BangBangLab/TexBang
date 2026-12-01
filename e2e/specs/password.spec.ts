import { test, expect } from "@playwright/test";
import { startServer, type Instance } from "../server";

/** Setting a password, from the nudge on the project list.
 *
 *  Its own server rather than the shared fixture, because a password is
 *  persisted to `config.json`: every later test sharing that instance would
 *  arrive at the sign-in page instead of the app. For the same reason this
 *  is one test rather than several -- the first one to save a password
 *  changes what the next one would see.
 *
 *  What is being checked is not that the password saves -- `tests/api`
 *  covers that -- but that the card gets out of the way afterwards. It used
 *  to stay put, and worse, re-read the settings and re-render as *"Change
 *  the password"* with a Current password field in it, so the writer who had
 *  just set one was looking at a screen that implied it had not worked.
 */

let app: Instance;

test.beforeAll(async () => {
  app = await startServer();
});

test.afterAll(async () => {
  await app?.stop();
});

test("setting a password says so and closes itself", async ({ page }) => {
  await page.goto(`${app.base}/?token=${app.token}`);

  // The lock on the app bar, in the warning colour; resting on it opens
  // the card with the sentence and the one action.
  const lock = page.getByTestId("password-nudge");
  await expect(lock).toBeVisible();
  await lock.hover();
  const nudge = page.getByTestId("password-card");
  await expect(nudge).toContainText("Anyone with the link the server printed");
  await nudge.getByTestId("set-password").click();
  const card = page.getByTestId("access-card");
  await expect(card).toBeVisible();

  // The password box had no label at all in this mode -- the heading above
  // the form was doing the work visually, which leaves anyone navigating by
  // name with an unnamed password box.
  await expect(card.getByText("Password", { exact: true })).toBeVisible();

  await card.getByTestId("display-name").fill("Dakshitha");
  const boxes = card.locator('input[type="password"]');
  await boxes.nth(0).fill("a-long-enough-one");
  await boxes.nth(1).fill("a-long-enough-one");
  await card.getByTestId("save-password").click();

  // It says what happened, by name...
  const done = page.getByTestId("access-done");
  await expect(done).toBeVisible();
  await expect(done).toContainText("Dakshitha");
  // ...and nothing that is now beside the point is still on screen.
  await expect(card.getByTestId("save-password")).toHaveCount(0);
  await expect(card.getByText("Current password")).toHaveCount(0);

  await page.screenshot({ path: "shots/out-password-set.png" });

  // Nobody pressed Close.
  await expect(page.getByTestId("access-card")).toHaveCount(0, { timeout: 6_000 });
  // And the thing that asked for a password stops asking.
  await expect(page.getByTestId("password-nudge")).toHaveCount(0);

  await page.context().clearCookies();
  await page.goto(app.base);
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  await expect(page.locator("pre code")).toHaveText(".venv/bin/python server/run.py --print-url");
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 760 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    for (const control of [page.getByLabel("Password"), page.getByRole("button", { name: "Sign in" })]) {
      await expect(control).toBeInViewport({ ratio: 1 });
    }
  }
});

test("a password set from the cog stops the nudge asking for one", async ({
  page,
}) => {
  // Its own server, for the reason the file's header gives: a password is
  // persisted, so the first test to save one changes what the next would
  // see.
  const own = await startServer();
  try {
    await page.goto(`${own.base}/?token=${own.token}`);
    await expect(page.getByTestId("password-nudge")).toBeVisible();

    // The other way in. There are two mount points for this card and the
    // nudge only ever heard about the one it opened itself, so a password
    // set from here left the line three inches below still saying the
    // install had none, for the rest of the visit.
    await page.getByTestId("appearance").first().click();
    await page.getByTestId("settings-group-install").click();
    await page.getByTestId("open-access").click();
    const card = page.getByTestId("access-card");
    await expect(card).toBeVisible();

    const boxes = card.locator('input[type="password"]');
    await boxes.nth(0).fill("a-long-enough-one");
    await boxes.nth(1).fill("a-long-enough-one");
    await card.getByTestId("save-password").click();
    await expect(page.getByTestId("access-done")).toBeVisible();

    await expect(page.getByTestId("password-nudge")).toHaveCount(0);
  } finally {
    await own.stop();
  }
});

test("the lock's card can be put away for good, and a press on the lock opens the access card", async ({
  page,
}) => {
  const own = await startServer();
  try {
    await page.goto(`${own.base}/?token=${own.token}`);
    const lock = page.getByTestId("password-nudge");
    await expect(lock).toBeVisible();
    // A press goes straight to the card that sets the password.
    await lock.click();
    await expect(page.getByTestId("access-card")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("access-card")).toHaveCount(0);
    // The hover card's other answer: somebody writing alone is making a
    // fine choice, and it is kept on this browser.
    await lock.hover();
    await page.getByTestId("only-one-here").click();
    await expect(lock).toHaveCount(0);
    await page.reload();
    await page.getByText("Projects", { exact: true }).waitFor();
    await expect(page.getByTestId("password-nudge")).toHaveCount(0);
  } finally {
    await own.stop();
  }
});

test("saving the name does not take the caret from the password being typed", async ({ page }) => {
  // Seen once in a full run as "Those two do not match." after both boxes
  // were filled with the same words. Leaving the name field saves it, and
  // when the save came back the card's state changed and its focus effect,
  // written for the card opening, put the caret back in the first password
  // box: whatever was typed next into "Again" went into the box above it.
  // A slow save makes the moment certain rather than rare.
  const own = await startServer();
  try {
    await page.route("**/api/auth/name", async (route) => {
      await new Promise((done) => setTimeout(done, 700));
      await route.continue();
    });
    await page.goto(`${own.base}/?token=${own.token}`);
    await page.getByTestId("password-nudge").click();
    const card = page.getByTestId("access-card");
    await expect(card).toBeVisible();
    const boxes = card.locator('input[type="password"]');
    await card.getByTestId("display-name").click();
    await page.keyboard.type("Dakshitha");
    await boxes.nth(0).click();
    await page.keyboard.type("a-long-enough-one");
    await boxes.nth(1).click();
    // Slowly enough to straddle the name coming back.
    const saved = page.waitForResponse("**/api/auth/name");
    await page.keyboard.type("a-long-enough-one", { delay: 90 });
    await saved;
    await expect(boxes.nth(0)).toHaveValue("a-long-enough-one");
    await expect(boxes.nth(1)).toHaveValue("a-long-enough-one");
    await expect(boxes.nth(1)).toBeFocused();
  } finally {
    await own.stop();
  }
});
