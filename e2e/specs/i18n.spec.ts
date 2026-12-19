import { test, expect } from "../fixtures";

test.use({ language: "default" });

/** Simplified Chinese default localization and top-right bilingual switcher. */

test("defaults to Simplified Chinese and toggles cleanly to English and back", async ({ tab }) => {
  // Workspace defaults to zh-CN.
  await expect(tab.locator("html")).toHaveAttribute("lang", "zh-CN");
  await expect(tab.getByTestId("lang-switcher")).toHaveAttribute("data-locale", "zh-CN");
  await expect(tab.getByTestId("bar-files")).toHaveAttribute("aria-label", "文件");
  await expect(tab.getByTestId("bar-sections")).toHaveAttribute("aria-label", "大纲");

  // Projects screen shows Simplified Chinese copy.
  await tab.getByTestId("switch-project").click();
  await expect(tab.getByTestId("project-views")).toBeVisible();
  await expect(tab.getByTestId("new-project")).toContainText("新建项目");
  await expect(tab.getByTestId("lang-switcher")).toContainText("中文");

  // Click top-right language switcher to switch to English live.
  await tab.getByTestId("lang-switcher").click();
  await expect(tab.locator("html")).toHaveAttribute("lang", "en");
  await expect(tab.getByTestId("new-project")).toContainText("New project");
  await expect(tab.getByTestId("lang-switcher")).toContainText("EN");

  // Reloading preserves the chosen locale.
  await tab.reload();
  await expect(tab.getByTestId("project-views")).toBeVisible();
  await expect(tab.locator("html")).toHaveAttribute("lang", "en");
  await expect(tab.getByTestId("new-project")).toContainText("New project");

  // Settings sheet language segmented control switches back to Simplified Chinese.
  await tab.getByTestId("appearance").click();
  await expect(tab.getByTestId("settings-sheet")).toBeVisible();
  await tab.getByTestId("lang-zh").click();
  await expect(tab.locator("html")).toHaveAttribute("lang", "zh-CN");
  await tab.getByTestId("settings-close").click();
  await expect(tab.getByTestId("new-project")).toContainText("新建项目");
});

test("standalone sign-in page defaults to Simplified Chinese and toggles to English", async ({ app, browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  try {
    await page.goto(`${app.base}/`);
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
    await expect(page.locator('button[type="submit"]')).toContainText("登录");

    const language = page.getByTestId("lang-switcher");
    await language.hover();
    await expect(page.getByRole("tooltip")).toHaveText("Switch to English");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("tooltip")).toHaveCount(0);
    await language.click();
    await expect(language).toHaveAccessibleDescription("切换为简体中文");
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.locator('button[type="submit"]')).toContainText("Sign in");
  } finally {
    await ctx.close();
  }
});
