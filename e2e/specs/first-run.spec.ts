import { openWorkspace } from "../session";
import { test, expect } from "../fixtures";

test("an anonymous visitor sees the lab sign-in form", async ({ app, page }) => {
  await page.goto(app.base);
  await expect(page.locator('input[type="email"]')).toBeVisible();
  await expect(page.locator('input[type="password"]')).toBeVisible();
  await expect(page.getByTestId("project-views")).toHaveCount(0);
});

test("signing in opens the project list with a private cookie and a clean URL", async ({ app, page }) => {
  await page.goto(app.base);
  await page.locator('input[type="email"]').fill(app.adminEmail);
  await page.locator('input[type="password"]').fill(app.adminPassword);
  await page.locator('button[type="submit"]').click();
  await expect(page.getByTestId("project-views")).toBeVisible();
  const session = (await page.context().cookies(app.base)).find(c => c.name === "nexttex_token");
  expect(session?.httpOnly).toBe(true);
  expect(page.url()).not.toContain("token=");
  await page.reload();
  await expect(page.getByTestId("project-views")).toBeVisible();
});

test("a project opens from anywhere in its row", async ({ app, project, page }) => {
  await openWorkspace(page, app);
  const row = page.getByText(project.root.split("/").pop()!, { exact: false }).first();
  await row.click();
  await expect(page.locator(".cm-editor")).toBeVisible({ timeout: 20_000 });
});
