import { test, expect } from "../gui-fixtures";
import { openProject } from "../fixtures";
import { openWorkspace } from "../session";

test.use({ ownServer: true });

for (const provider of ["codex", "agy", "claude"] as const) {
  test.describe(provider, () => {
    test.use({ provider });
    test("consecutive tools fold into one line in live chat, replay and history", async ({ tab }) => {
      const prompt = tab.getByTestId("gui-prompt");
      await prompt.fill("Chapters");
      await tab.getByTestId("gui-send").click();
      const log = tab.getByTestId("agent-gui").getByTestId("gui-log");
      const summary = log.getByRole("button", { name: "Ran 7 commands" });
      await expect(log.getByTestId("gui-response")).toContainText("reply 1");
      await expect(summary).toHaveAttribute("aria-expanded", "false");
      const tools = log.getByTestId("gui-tool");
      await expect(tools).toHaveCount(0);
      await tab.setViewportSize({ width: 1600, height: 380 });
      await summary.press("Enter");
      await expect(tools).toHaveCount(7);
      await expect(summary).toBeInViewport();
      await expect(tools.first()).toBeInViewport({ ratio: 0.99 });
      await tab.setViewportSize({ width: 1600, height: 1000 });
      await tools.last().getByRole("button").click();
      await expect(tools.last()).toContainText("Chapter 7");
      await summary.click();
      await expect(tools).toHaveCount(0);
      await tab.reload();
      await expect(summary).toHaveAttribute("aria-expanded", "false");
      await tab.getByTestId("gui-sessions").click();
      await tab.getByTestId("gui-history").click();
      const history = tab.getByTestId("gui-history-sheet");
      await history.getByTestId("gui-history-preview").first().click();
      await history.getByRole("button", { name: "Ran 7 commands" }).click();
      await expect(history.getByTestId("gui-tool")).toHaveCount(7);
    });
  });
}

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
  await expect(tab.getByTestId("gui-mode")).toHaveText("Auto");
  const model = tab.getByTestId("gui-model");
  const effort = tab.getByTestId("gui-effort");
  await expect(effort).toHaveText("Medium");
  await model.click();
  await tab.keyboard.press("End");
  await tab.keyboard.press("Enter");
  await expect(model).toHaveText("paper-large");
  await expect(prompt).toBeFocused();
  await effort.click();
  await tab.getByRole("menuitemradio", { name: "High", exact: true }).click();
  await expect(effort).toHaveText("High");
  await expect(prompt).toBeFocused();
  await ask("Read the manuscript");
  await expect(replies).toContainText("Codex reply 1: Read the manuscript paper-large high");
  await expect(replies.locator("strong")).toHaveText("Codex");
  await expect(prompt).toHaveValue("");
  const tool = tab.getByTestId("gui-tool");
  await tool.locator("button").first().click();
  await expect(tool).toContainText("A manuscript");
  await tab.getByTestId("gui-diff").locator("button").first().click();
  await expect(tab.getByTestId("gui-patch")).toContainText("New");
  await tab.getByTestId("gui-mode").click();
  await tab.getByRole("menuitemradio", { name: /^Ask/ }).click();
  await expect(tab.getByTestId("gui-mode")).toHaveText("Ask");
  await expect(prompt).toBeFocused();
  await ask("approval");
  await expect(tab.getByTestId("gui-request")).toContainText("latexmk main.tex");
  await tab.reload();
  await expect(tab.getByTestId("gui-mode")).toHaveText("Ask");
  await expect(effort).toHaveText("High");
  await tab.getByTestId("gui-allow").click();
  await expect(replies.last()).toContainText("reply 2: accept");
  await ask("question");
  await tab.getByTestId("gui-reply").fill("Introduction");
  await tab.getByTestId("gui-answer").click();
  await expect(replies.last()).toContainText("reply 3: Introduction");
  await ask("wait");
  await tab.getByTestId("gui-stop").click();
  await expect(tab.getByTestId("gui-send")).toBeVisible();
  await tab.getByTestId("gui-sessions").click();
  await tab.getByTestId("gui-fresh").click();
  await expect(replies).toHaveCount(0);
  await expect(tab.getByTestId("gui-mode")).toHaveText("Ask");
  await expect(model).toHaveText("paper-large");
  await expect(effort).toHaveText("High");
  await expect(prompt).toBeFocused();
  const picking = tab.waitForEvent("filechooser");
  await tab.getByTestId("gui-add").click();
  await tab.getByTestId("gui-attach").click();
  await (await picking).setFiles({
    name: "diagram.png", mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFgAI/ScLlxwAAAABJRU5ErkJggg==", "base64"),
  });
  await ask("Check figure");
  await expect(replies).toContainText("reply 1: Check figure [image]");
  await prompt.fill("Unsent in chat");
  await tab.getByTestId("agent-surface").click();
  await expect(tab.getByTestId("agent-surface-confirm")).toBeVisible();
  await expect(replies).toHaveCount(1);
  await tab.getByTestId("agent-surface-confirm").click();
  const terminal = tab.getByTestId("chat-cli-terminal");
  await expect(terminal.locator(".xterm-rows")).toContainText("1 previous turns");
  await terminal.getByRole("button", { name: "Conversation history" }).click();
  const history = tab.getByTestId("gui-history-sheet");
  await expect(history.getByTestId("gui-history-item")).toHaveCount(2);
  await history.getByRole("button", { name: "Close", exact: true }).click();
  await expect(history).toHaveCount(0);
  await expect(terminal.locator(".xterm-rows")).toContainText("1 previous turns");
  await terminal.locator("textarea").focus();
  await tab.keyboard.type("From terminal");
  await tab.keyboard.press("Enter");
  await expect(terminal.locator(".xterm-rows")).toContainText("Received From terminal");
  await tab.getByTestId("agent-surface").click();
  await tab.getByTestId("agent-surface-confirm").click();
  await expect(prompt).toHaveValue("Unsent in chat");
  await expect(replies).toHaveText([/reply 1: Check figure/, /Received From terminal/]);
  await expect(tab.getByTestId("gui-mode")).toHaveText("Ask");
  await ask("Continue");
  await expect(replies.last()).toContainText("reply 3: Continue");
  await expect(tab.getByTestId("gui-user")).toHaveCount(3);
});

test("zoomed controls stay usable on a phone and beside an approval in the shortest dock", async ({ app, project, page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("nexttex.ui.scale", "150");
    localStorage.setItem("texbang.terminal.height", "150");
  });
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  await openProject(page, project.root);
  const panel = page.getByTestId("chat-panel");
  await expect(panel).toHaveAttribute("aria-hidden", "true");
  await page.keyboard.press("Control+Alt+KeyA");
  await expect(page.getByTestId("agent-gui")).toHaveAttribute("data-ready", "true");
  const prompt = page.getByTestId("gui-prompt");
  await prompt.fill("A conversation with a long title in a narrow panel");
  await prompt.press("Enter");
  await expect(page.getByTestId("gui-response")).toHaveCount(1);
  await prompt.fill("approval");
  await page.setViewportSize({ width: 320, height: 730 });
  await expect.poll(async () => Math.round((await panel.boundingBox())!.width)).toBe(256);
  // The terminal switch used to intercept the arrow at this zoom.
  const arrow = page.getByTestId("agent-add");
  await arrow.hover();
  await expect(page.locator(".nx-tip:popover-open")).toHaveText("Open a new agent window");
  await arrow.click();
  await expect(page.getByTestId("agent-sheet")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("agent-sheet")).toHaveCount(0);
  await expect(prompt).toHaveValue("approval");
  for (const name of ["mode", "model", "effort", "sessions"]) {
    const control = page.getByTestId(`gui-${name}`);
    await expect(control).toBeInViewport({ ratio: 0.99 });
    expect(await control.locator("span").first().evaluate((el) => el.clientWidth)).toBeGreaterThan(16);
    await control.click();
    await expect(page.getByTestId(`gui-${name}-menu`)).toBeInViewport({ ratio: 0.99 });
    await page.keyboard.press("Escape");
    await expect(control).toBeFocused();
  }
  await expect(page.getByTestId("gui-new")).toBeInViewport({ ratio: 0.99 });
  await page.setViewportSize({ width: 1600, height: 900 });
  await page.getByTestId("terminal-position-toggle").click();
  await expect(panel).toHaveAttribute("data-terminal-position", "bottom");
  await page.getByTestId("gui-mode").click();
  await page.getByRole("menuitemradio", { name: /^Ask/ }).click();
  await expect(page.getByTestId("gui-mode")).toHaveText("Ask");
  await expect(prompt).toHaveValue("approval");
  await prompt.press("Enter");
  const decisionInView = async () => {
    for (const name of ["allow", "stop", "sessions", "new"]) {
      await expect(page.getByTestId(`gui-${name}`)).toBeInViewport({ ratio: 0.99 });
    }
  };
  await decisionInView();
  const desktopHeight = (await panel.boundingBox())!.height;
  await page.setViewportSize({ width: 320, height: 800 });
  await expect(panel).toBeInViewport({ ratio: 0.99 });
  await decisionInView();
  await page.locator(".nx-frame").evaluate((el) => { el.scrollLeft = el.scrollWidth; });
  await expect(panel).toBeInViewport({ ratio: 0.99 });
  await decisionInView();
  await page.getByTestId("gui-allow").click();
  await expect(page.getByTestId("gui-response").last()).toContainText("reply 2: accept");
  await page.setViewportSize({ width: 1600, height: 900 });
  await expect.poll(async () => (await panel.boundingBox())!.height).toBe(desktopHeight);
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
      await tab.getByTestId("gui-model").click();
      await tab.getByRole("menuitemradio", { name: "paper-large" }).click();
      await tab.getByTestId("gui-effort").click();
      await tab.getByRole("menuitemradio", { name: "High", exact: true }).click();
      await prompt.fill("Hello");
      await prompt.press("Enter");
      const label = provider === "agy" ? "Agy" : "Claude";
      await expect(tab.getByTestId("gui-response")).toContainText(label + " reply 1: Hello paper-large high");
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
      for (const control of ["send", "mode", "model", "effort", "sessions", "new"]) {
        await expect(tab.getByTestId(`gui-${control}`)).toBeInViewport({ ratio: 0.99 });
      }
      await tab.getByTestId("gui-effort").click();
      await expect(tab.getByTestId("gui-effort-menu")).toBeInViewport({ ratio: 0.99 });
      await tab.keyboard.press("Escape");
      await expect(tab.getByTestId("gui-effort")).toBeFocused();
      await tab.getByTestId("gui-model").click();
      await tab.getByRole("menuitemradio", { name: "paper-small" }).click();
      await expect(tab.getByTestId("gui-effort")).not.toHaveText("High");
      await tab.getByTestId("gui-effort").click();
      await expect(tab.getByRole("menuitemradio", { name: "High", exact: true })).toHaveCount(0);
      await tab.getByRole("menuitemradio", { name: "Low", exact: true }).click();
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
      await expect(tab.getByTestId("gui-response").last()).toContainText("reply 2: Draft paper-small low");
      expect(sockets).toEqual([]);
    });
  });
}
