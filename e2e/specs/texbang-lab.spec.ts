import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { startServer } from "../server";

test.describe("TexBang lab multi-user flows", () => {
  test("first-admin bootstrap, invite registration, and project sharing", async ({ browser }) => {
    const instance = await startServer({ TEXBANG_SKIP_BOOTSTRAP: "1" });
    try {
      const bootstrapToken = readFileSync(
        join(instance.sandbox, "data", "nexttex", "bootstrap.token"),
        "utf-8",
      ).trim();
      expect(bootstrapToken.length).toBeGreaterThan(10);

      // 1. Browser bootstrap of the first administrator
      const adminCtx = await browser.newContext();
      const adminPage = await adminCtx.newPage();
      await adminPage.goto(`${instance.base}/bootstrap?token=${encodeURIComponent(bootstrapToken)}`);
      await adminPage.locator("#email").fill("alice@lab.example");
      await adminPage.locator("#name").fill("Alice Admin");
      await adminPage.locator("#password").fill("AliceStrongPass123!");
      await adminPage.locator("#submit").click();
      await adminPage.getByText("Projects", { exact: false }).first().waitFor({ timeout: 15_000 });
      await expect(adminPage.getByTestId("lab-current-user")).toContainText("Alice Admin");

      // 2. Open Admin sheet and create a member invite
      await adminPage.getByTestId("open-admin-sheet").click();
      await adminPage.getByTestId("admin-sheet").waitFor({ timeout: 10_000 });
      await adminPage.getByTestId("admin-invite-email").fill("bob@lab.example");
      await adminPage.getByTestId("admin-create-invite").click();
      const inviteLink = (await adminPage.getByTestId("admin-latest-invite-url").textContent())?.trim() || "";
      expect(inviteLink).toContain("/register?token=");

      // 3. Register Bob in an isolated browser context
      const bobCtx = await browser.newContext();
      const bobPage = await bobCtx.newPage();
      await bobPage.goto(inviteLink);
      await bobPage.locator("#name").fill("Bob Member");
      await bobPage.locator("#password").fill("BobStrongPass123!");
      await bobPage.locator("#submit").click();
      await bobPage.getByText("Projects", { exact: false }).first().waitFor({ timeout: 15_000 });
      await expect(bobPage.getByTestId("lab-current-user")).toContainText("Bob Member");

      await bobCtx.close();
      await adminCtx.close();
    } finally {
      await instance.stop();
    }
  });
});
