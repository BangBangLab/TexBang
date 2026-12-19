import { test, expect } from "../gui-fixtures";
import { openProject } from "../fixtures";
import { openWorkspace } from "../session";

test.use({ ownServer: true });

for (const [action, outcome] of [
  ["wait", "focuses the composer when it mounts"],
  ["search", "respects a later search shortcut"],
  ["type", "keeps the caret when editing continues"],
  ["click", "keeps the caret after another click in the editor"],
]) {
  test(`opening the overlay before the agent window arrives ${outcome}`, async ({ app, project, page }) => {
    await page.setViewportSize({ width: 1200, height: 900 });
    const endpoint = /\/agent\/windows\?ensure=1$/;
    let release!: () => void;
    const hold = new Promise<void>((resolve) => { release = resolve; });
    await page.route(endpoint, async (route) => {
      const response = await route.fetch();
      await hold;
      await route.fulfill({ response });
    });
    const loading = page.waitForRequest(endpoint);
    const prompt = page.getByTestId("gui-prompt");
    const panel = page.getByTestId("chat-panel");
    const field = page.getByTestId("project-search");
    const editor = page.locator(".cm-content");
    const stayInEditor = action === "type" || action === "click";
    try {
      await openWorkspace(page, app);
      await page.getByTestId("project-views").waitFor();
      await openProject(page, project.root);
      await loading;
      await expect(panel).toHaveAttribute("aria-hidden", "true");
      if (stayInEditor) {
        await expect(editor).toBeEditable();
        await editor.focus();
      }
      await page.keyboard.press("Control+Alt+KeyA");
      // Finish the slide while there is still no input to focus.
      await expect(panel).toBeInViewport({ ratio: 0.99 });
      await expect(prompt).toHaveCount(0);
      // The placeholder has no window id and must not open global settings.
      await expect(page.getByTestId("agent-open")).toBeDisabled();
      await expect(page.getByTestId("agent-add")).toBeDisabled();
      if (stayInEditor) {
        if (action === "type") await page.keyboard.type("x");
        else await editor.click({ position: { x: 12, y: 8 } });
        await expect(editor).toBeFocused();
      } else if (action === "search") {
        await page.keyboard.press("Control+Shift+F");
        await expect(field).toBeFocused();
      }
    } finally {
      release();
    }
    await expect(page.getByTestId("agent-gui")).toHaveAttribute("data-ready", "true");
    await expect(page.getByTestId("agent-open")).toBeEnabled();
    await expect(page.getByTestId("agent-add")).toBeEnabled();
    await expect(stayInEditor ? editor : action === "search" ? field : prompt).toBeFocused();
  });
}

test("Codex shows streamed replies, tools, approvals and changes in one private chat", async ({ tab }) => {
  const prompt = tab.getByTestId("gui-prompt");
  const replies = tab.getByTestId("gui-response");
  const ask = async (text: string) => {
    await prompt.fill(text);
    await tab.getByTestId("gui-send").click();
  };
  await tab.getByTestId("gui-model").selectOption("paper-large");
  await expect(tab.getByTestId("gui-model")).toHaveValue("paper-large");
  await ask("Read the manuscript");
  await expect(replies).toContainText("Codex reply 1: Read the manuscript paper-large");
  await expect(replies.locator("strong")).toHaveText("Codex");
  await expect(prompt).toHaveValue("");
  const tool = tab.getByTestId("gui-tool");
  await tool.locator("button").first().click();
  await expect(tool).toContainText("A manuscript");
  await tab.getByTestId("gui-diff").locator("button").first().click();
  await expect(tab.getByTestId("gui-patch")).toContainText("New");
  await ask("approval");
  await expect(tab.getByTestId("gui-request")).toContainText("latexmk main.tex");
  await tab.reload();
  await tab.getByTestId("gui-allow").click();
  await expect(replies.last()).toContainText("reply 2: accept");
  await ask("question");
  await tab.getByTestId("gui-reply").fill("Introduction");
  await tab.getByTestId("gui-answer").click();
  await expect(replies.last()).toContainText("reply 3: Introduction");
  await ask("wait");
  await tab.getByTestId("gui-stop").click();
  await expect(tab.getByTestId("gui-send")).toBeVisible();
  await tab.getByTestId("gui-new").click();
  await tab.getByTestId("gui-new-confirm").click();
  await expect(replies).toHaveCount(0);
  const picking = tab.waitForEvent("filechooser");
  await tab.getByTestId("gui-attach").click();
  await (await picking).setFiles({
    name: "diagram.png", mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFgAI/ScLlxwAAAABJRU5ErkJggg==", "base64"),
  });
  await ask("Check figure");
  await expect(replies).toContainText("reply 1: Check figure [image]");
  await tab.getByTestId("agent-surface").click();
  await expect(tab.getByTestId("agent-surface-confirm")).toBeVisible();
  await expect(replies).toHaveCount(1);
  await tab.getByTestId("agent-surface-confirm").click();
  await expect(tab.getByTestId("chat-cli-terminal").locator(".xterm-rows")).toContainText("Offline terminal ready");
  await tab.getByTestId("agent-surface").click();
  await tab.getByTestId("agent-surface-confirm").click();
  await expect(prompt).toBeEnabled();
  await expect(replies).toHaveCount(0);
});

for (const provider of ["claude", "agy"] as const) {
  test.describe(provider, () => {
    test.use({ provider });
    test("the same GUI, socket and draft survive resizing, narrow layout and docking", async ({ tab }) => {
      const gui = tab.getByTestId("agent-gui");
      const panel = tab.getByTestId("chat-panel");
      const prompt = tab.getByTestId("gui-prompt");
      await expect(gui).toHaveAttribute("data-ready", "true");
      const original = await prompt.elementHandle();
      const sockets: string[] = [];
      tab.on("websocket", (ws) => {
        if (/\/agent\/(gui|cli)\?/.test(ws.url())) sockets.push(ws.url());
      });
      await prompt.fill("Hello");
      await prompt.press("Enter");
      const label = provider === "agy" ? "Agy" : "Claude";
      await expect(tab.getByTestId("gui-response")).toContainText(label + " reply 1: Hello");
      await prompt.fill("Draft");
      const divider = panel.getByRole("separator", { name: /terminal width/i });
      const box = (await divider.boundingBox())!;
      await tab.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await tab.mouse.down();
      await tab.mouse.move(4, box.y + box.height / 2, { steps: 6 });
      await tab.mouse.up();
      await expect.poll(async () => Math.round((await panel.boundingBox())!.width)).toBe(1280);
      await tab.setViewportSize({ width: 375, height: 760 });
      await expect(panel).toHaveAttribute("aria-hidden", "true");
      await tab.keyboard.press("Control+Alt+KeyA");
      await expect(panel).not.toHaveAttribute("aria-hidden", "true");
      await expect.poll(async () => Math.round((await panel.boundingBox())!.width)).toBe(300);
      await expect(tab.getByTestId("gui-send")).toBeInViewport();
      expect(await gui.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      await tab.setViewportSize({ width: 1600, height: 900 });
      await tab.getByTestId("appearance").first().click();
      const settings = tab.getByTestId("settings-sheet");
      // Changing interface zoom crosses the docking breakpoint twice.
      const larger = settings.getByRole("button", { name: /Larger interface/ }).first();
      const smaller = settings.getByRole("button", { name: /Smaller interface/ }).first();
      for (let step = 0; step < 3; step++) await larger.click();
      await expect(prompt).toHaveValue("Draft");
      await expect.poll(async () => Math.round((await panel.boundingBox())!.width)).toBe(1280);
      for (let step = 0; step < 3; step++) await smaller.click();
      await settings.getByTestId("terminal-position-bottom").click();
      await settings.getByTestId("settings-close").click();
      await expect(panel).toHaveAttribute("data-terminal-position", "bottom");
      await expect(prompt).toHaveValue("Draft");
      expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
      await prompt.press("Enter");
      await expect(tab.getByTestId("gui-response").last()).toContainText("reply 2: Draft");
      expect(sockets).toEqual([]);
    });
  });
}
