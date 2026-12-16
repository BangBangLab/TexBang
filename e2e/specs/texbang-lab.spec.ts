import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { startServer } from "../server";

test.describe("TexBang lab multi-user flows", () => {
  test("registration shows a single, localized next step", async ({ page }) => {
    const app = await startServer({ TEXBANG_ALLOW_SELF_REGISTER: "1", TEXBANG_SMTP_HOST: "" });
    try {
      await page.goto(app.base);
      const main = page.locator("main");
      await expect(main).not.toContainText(/非管理员|开放成员注册/);
      await page.getByTestId("self-register-link").click();
      await expect(page.getByRole("alert")).toContainText("请联系管理员");
      await page.locator("#em").fill("reader@lab.example");
      await page.getByRole("button", { name: "发送注册链接" }).click();
      await expect(page.getByRole("alert")).toContainText("请联系管理员");
      await expect(main).not.toContainText(/非管理员|SMTP/);
      await page.getByTestId("lang-switcher").click();
      await expect(page.getByRole("alert")).toContainText("Contact your administrator");

      await page.route("**/api/register/request", (route) => route.fulfill({ json: { ok: true } }));
      await page.getByRole("button", { name: "Send registration link" }).click();
      await expect(page.getByRole("alert")).toBeHidden();
      await expect(page.getByRole("status")).toContainText("24 hours");
      await page.getByTestId("lang-switcher").click();
      await expect(page.getByRole("status")).toContainText("24 小时");
      await expect(page.getByRole("button", { name: "重新发送注册链接" })).toBeVisible();

      await page.goto(app.base + "/register");
      await page.getByTestId("lang-switcher").click();
      await expect(page.getByRole("status")).toContainText("full registration link");
      await page.goto(app.base + "/register?token=invalid");
      await expect(page.getByRole("status")).toContainText("Request a new link");
      await page.getByTestId("lang-switcher").click();
      await expect(page.getByRole("status")).toContainText("请重新获取");
      await expect(page.locator("#reg")).toBeHidden();

      const invite = await page.request.post(app.base + "/api/admin/invites", {
        headers: { "x-nexttex-token": app.token },
        data: { email: "another-admin@lab.example", role: "admin", sendEmail: false },
      });
      expect(invite.ok()).toBeTruthy();
      await page.goto((await invite.json()).inviteUrl);
      await expect(page.locator("#role-note")).toContainText("你受邀成为管理员");
      await expect(page.locator("#status")).toBeHidden();
      await page.getByTestId("lang-switcher").click();
      await expect(page.locator("#role-note")).toContainText("administrator");
    } finally {
      await app.stop();
    }
  });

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
      await expect(bobPage.locator("#status")).toBeHidden();
      await expect(bobPage.locator("#role-note")).toBeHidden();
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

      // 4b. A member's private project stays hidden from lab administrators in the UI until shared.
      const headers = { Origin: instance.base };
      const bobPrivate = await bobCtx.request.post(instance.base + "/api/projects/create", {
        headers, data: { name: "Bob Private Manuscript" },
      });
      expect(bobPrivate.ok()).toBeTruthy();
      const bobProject = await bobPrivate.json();
      await bobPage.reload();
      await expect(bobPage.getByTestId("project-name").filter({ hasText: "Bob Private Manuscript" })).toHaveCount(1);
      await adminPage.reload();
      await adminPage.getByTestId("project-views").waitFor({ timeout: 15_000 });
      await expect(adminPage.getByTestId("project-name").filter({ hasText: "Bob Private Manuscript" })).toHaveCount(0);
      expect((await adminCtx.request.post(`${instance.base}/api/projects/${bobProject.id}/open`, { headers })).status()).toBe(404);
      const shareWithAdmin = await bobCtx.request.post(`${instance.base}/api/projects/${bobProject.id}/members`, {
        headers, data: { email: "alice@lab.example", role: "viewer" },
      });
      expect(shareWithAdmin.ok()).toBeTruthy();
      await adminPage.reload();
      await expect(adminPage.getByTestId("project-name").filter({ hasText: "Bob Private Manuscript" })).toHaveCount(1);

      // 5. Suspend outgoing text updates to leave a genuine unsynced draft.
      const created = await adminCtx.request.post(instance.base + "/api/projects/create", {
        headers, data: { name: "Shared paper" },
      });
      expect(created.ok()).toBeTruthy();
      const project = await created.json();
      const members = instance.base + "/api/projects/" + project.id + "/members";
      const invited = await adminCtx.request.post(members, {
        headers, data: { email: "bob@lab.example", role: "editor" },
      });
      const userId = (await invited.json()).member.userId;
      const editor = await bobCtx.newPage();
      let dropUpdates = true;
      let dropped = 0;
      await editor.routeWebSocket(/\/sync\/text\//, (socket) => {
        const upstream = socket.connectToServer();
        socket.onMessage((message) => {
          if (dropUpdates && Buffer.isBuffer(message) && message[0] === 0 && message[1] === 2) {
            dropped++;
            return;
          }
          upstream.send(message);
        });
      });
      await editor.goto(instance.base);
      await editor.getByText("Shared paper", { exact: false }).first().click();
      await editor.getByRole("treeitem", { name: /main\.tex/ }).first().click();
      const content = editor.locator(".cm-content").first();
      await expect(content).toContainText("documentclass");
      await expect(editor.getByTestId("editor-host")).toHaveAttribute("data-shown", "main.tex");
      await content.press("Control+Home");
      await content.pressSequentially("% draft from Bob");
      await expect(content).toContainText("draft from Bob");
      await expect.poll(() => dropped).toBeGreaterThan(0);
      const changeRole = (role: string) => adminCtx.request.patch(members + "/" + userId, {
        headers, data: { role },
      });
      expect((await changeRole("viewer")).ok()).toBeTruthy();
      const notice = editor.getByTestId("access-notice");
      await expect(notice).toBeVisible();
      await expect(content).toHaveAttribute("contenteditable", "false");
      await bobCtx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: instance.base });
      await notice.getByRole("button", { name: /复制草稿|Copy draft/ }).click();
      await expect.poll(() => editor.evaluate(() => navigator.clipboard.readText())).toContain("draft from Bob");
      const download = editor.waitForEvent("download");
      await notice.getByRole("button", { name: /下载草稿|Download draft/ }).click();
      expect(readFileSync(await (await download).path(), "utf8")).toContain("draft from Bob");
      await expect(content).toContainText("documentclass");
      await expect(content).not.toContainText("draft from Bob");
      dropUpdates = false;
      const file = instance.base + "/api/projects/" + project.id + "/file";
      const remote = await adminCtx.request.put(file, {
        headers, data: { path: "main.tex", text: "% Alice's edit\n", compile: false },
      });
      expect(remote.ok()).toBeTruthy();
      await expect(content).toContainText("Alice's edit");
      expect((await changeRole("editor")).ok()).toBeTruthy();
      await expect(content).toHaveAttribute("contenteditable", "true");
      await content.press("Control+Home");
      await content.pressSequentially("Restored ");
      await expect.poll(async () => {
        const response = await adminCtx.request.get(file + "?path=main.tex");
        return (await response.json()).text;
      }).toBe("Restored % Alice's edit\n");
      await editor.reload();
      await expect(editor.getByTestId("editor-host")).toHaveAttribute("data-shown", "main.tex");
      await expect(content).toContainText("Restored % Alice's edit");
      await expect(notice).toHaveCount(0);
      await editor.close();

      // 6. Clicking the username reveals basic account info and signs out cleanly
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
