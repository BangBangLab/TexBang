import { test, expect } from "../gui-fixtures";
import { openProject } from "../fixtures";
import { openWorkspace } from "../session";

test.use({ ownServer: true });

test("one hint follows the pointer and keyboard between the toolbar and composer", async ({ tab }) => {
  const tip = tab.locator(".nx-tip:popover-open");
  const arrow = tab.getByTestId("agent-add");
  const plus = tab.getByTestId("gui-new");
  const context = tab.getByTestId("context-open");
  await expect(plus).toBeEnabled();
  await arrow.hover();
  await expect(tip).toHaveText("Open a new agent window");
  await expect(tip).toHaveCSS("pointer-events", "none");
  await expect(tip).toBeInViewport({ ratio: 1 });
  await expect(arrow).toHaveAttribute("title", "");
  const box = (await arrow.boundingBox())!;
  expect((await tip.boundingBox())!.y).toBeGreaterThan(box.y + box.height);
  await tab.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);
  await context.hover();
  await expect(tip).toContainText("Memory, template");
  await expect(context).toHaveAccessibleDescription(/Memory, template/);
  await expect(arrow).toHaveAttribute("title", "Open a new agent window");
  await plus.hover();
  await expect(tip).toHaveText("New conversation in this window");
  await expect(context).not.toHaveAttribute("aria-describedby", /nx-control-tip/);
  const above = (await tip.boundingBox())!;
  expect(above.y + above.height).toBeLessThan((await plus.boundingBox())!.y);
  await plus.click();
  await expect(tip).toHaveCount(0);
  await expect(tab.getByTestId("gui-prompt")).toBeFocused();
  await tab.getByTestId("agent-open").focus();
  await tab.keyboard.press("Tab");
  await expect(arrow).toBeFocused();
  await expect(tip).toHaveText("Open a new agent window");
  await tab.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);
  await expect(arrow).toBeFocused();
});

test("a long conversation title wraps inside a zoomed phone window without parsing markup", async ({
  app, page, project,
}) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.addInitScript(() => {
    localStorage.setItem("nexttex.ui.scale", "150");
    localStorage.setItem("nexttex.theme", "dark");
  });
  await openWorkspace(page, app);
  await openProject(page, project.root);
  await expect(page.getByTestId("chat-panel")).toHaveAttribute("aria-hidden", "true");
  await page.keyboard.press("Control+Alt+KeyA");
  const message = "<strong>Review</strong> " + "appendix".repeat(8);
  const prompt = page.getByTestId("gui-prompt");
  await prompt.fill(message);
  await page.getByTestId("gui-send").click();
  const sessions = page.getByTestId("gui-sessions");
  await expect(sessions).toContainText(message);
  await sessions.hover();
  const tip = page.locator(".nx-tip:popover-open");
  await expect(tip).toContainText(message);
  await expect(tip.locator("strong")).toHaveCount(0);
  await expect(tip).toBeInViewport({ ratio: 1 });
  expect(await tip.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await sessions.click();
  await expect(page.getByTestId("gui-sessions-menu")).toBeVisible();
  await expect(tip).toHaveCount(0);
});
