import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { startServer } from "../server";

test.describe("TexBang lab multi-user flows", () => {
  test("first-admin bootstrap, invite registration, and project sharing", async ({ browser }) => {
    const instance = await startServer({ TEXBANG_SKIP_BOOTSTRAP: "1" });
    try {
      const bootstrapToken = readFileSync(
        join(instance.sandbox, "data", "nexttex", "texbang", "bootstrap.token"),
        "utf-8",
      ).trim();
      expect(bootstrapToken.length).toBeGreaterThan(10);

      // 1. Browser bootstrap of the first administrator
      const adminCtx = await browser.newContext();
      const adminPage = await adminCtx.newPage();
      await adminPage.goto(`${instance.base}/bootstrap?token=${encodeURIComponent(bootstrapToken)}`);
      await adminPage.locator("#em").fill("alice@lab.example");
      await adminPage.locator("#nm").fill("Alice Admin");
      await adminPage.locator("#p1").fill("AliceStrongPass123!");
      await adminPage.locator("#p2").fill("AliceStrongPass123!");
      await adminPage.locator('button[type="submit"]').click();
      await adminPage.getByTestId("project-views").waitFor({ timeout: 15_000 });
      await expect(adminPage.getByTestId("lab-current-user")).toContainText("Alice Admin");

      // 2. Open Admin sheet and create a member invite
      await adminPage.getByTestId("open-admin-sheet").click();
      await adminPage.getByTestId("admin-sheet").waitFor({ timeout: 10_000 });
      await adminPage.getByTestId("admin-invite-email").fill("bob@lab.example");
      await adminPage.getByTestId("admin-create-invite").click();
      const inviteLink = (await adminPage.getByTestId("created-invite-url").inputValue()).trim();
      expect(inviteLink).toContain("/register?token=");

      // 3. Register Bob in an isolated browser context
      const bobCtx = await browser.newContext();
      const bobPage = await bobCtx.newPage();
      await bobPage.goto(inviteLink);
      await bobPage.locator("#nm").fill("Bob Member");
      await bobPage.locator("#p1").fill("BobStrongPass123!");
      await bobPage.locator("#p2").fill("BobStrongPass123!");
      await bobPage.locator('button[type="submit"]').click();
      await bobPage.getByTestId("project-views").waitFor({ timeout: 15_000 });
      await expect(bobPage.getByTestId("lab-current-user")).toContainText("Bob Member");

      // 4. Project search field uses search semantics to prevent credential autofill
      const filterInput = bobPage.getByTestId("project-filter");
      await expect(filterInput).toHaveAttribute("type", "search");
      await expect(filterInput).toHaveAttribute("autocomplete", "off");
      await expect(bobPage.locator('form[role="search"] [data-testid="project-filter"]')).toHaveCount(1);

      // 5. Clicking the username reveals basic account info and signs out cleanly
      await bobPage.getByTestId("lab-current-user").click();
      const userMenu = bobPage.getByTestId("user-menu-popover");
      await expect(userMenu).toBeVisible();
      await expect(userMenu.getByTestId("user-menu-name")).toHaveText("Bob Member");
      await expect(userMenu.getByTestId("user-menu-email")).toHaveText("bob@lab.example");
      await expect(userMenu.getByTestId("user-menu-role")).toHaveText(/成员|Member/);
      await userMenu.getByTestId("user-sign-out").click();
      await bobPage.locator("form#f input#em").waitFor({ timeout: 15_000 });

      await bobCtx.close();
      await adminCtx.close();
    } finally {
      await instance.stop();
    }
  });
});
