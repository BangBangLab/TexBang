import { test, expect } from "../gui-fixtures";

test.use({ ownServer: true });

test("duplicate chats keep independent drafts and sessions through reorder, settings and replacement", async ({ tab }) => {
  const active = tab.getByTestId("chat-gui-host");
  const gui = active.getByTestId("agent-gui");
  const input = active.getByTestId("gui-prompt");
  const replies = active.getByTestId("gui-response");
  const sheet = tab.getByTestId("agent-sheet");
  const first = tab.getByTestId("agent-tab-0");
  const second = tab.getByTestId("agent-tab-1");
  const ask = async (text: string) => {
    await expect(gui).toHaveAttribute("data-ready", "true");
    await input.fill(text);
    await input.press("Enter");
    await expect(replies.last()).toContainText(text);
  };
  await ask("first message");
  await input.fill("first draft");
  const original = await input.elementHandle();
  const id = await active.getAttribute("data-agent-window");
  const opened: string[] = [];
  tab.on("websocket", (ws) => {
    if (ws.url().includes("/agent/gui?")) opened.push(new URL(ws.url()).searchParams.get("windowId")!);
  });

  await tab.getByTestId("agent-add").click();
  await sheet.getByTestId("agent-codex").click();
  await expect(sheet.getByTestId("codex-setup")).toBeVisible();
  await sheet.getByTestId("agent-confirm").click();
  await expect(second).toHaveAttribute("data-active", "true");
  const duplicate = await active.getAttribute("data-agent-window");
  expect(duplicate).not.toBe(id);
  await ask("second message");
  await input.fill("second draft");
  const moved = tab.waitForResponse((response) => response.url().endsWith("/agent/windows/order"));
  await second.locator("button").press("Alt+ArrowLeft");
  expect((await moved).ok()).toBe(true);
  await expect(first).toHaveAttribute("data-agent-tab", duplicate!);
  await expect(input).toHaveValue("second draft");
  await second.locator("button").click();
  await expect(input).toHaveValue("first draft");
  await expect(replies).toHaveText([/first message/]);
  expect(await original!.evaluate((el) => el.isConnected)).toBe(true);

  // Confirming an unchanged configuration must not stop the active process.
  await tab.getByTestId("agent-open").click();
  await expect(sheet.getByTestId("codex-setup")).toBeVisible();
  await sheet.getByTestId("agent-confirm").click();
  await expect(sheet).toHaveCount(0);
  await expect(tab.getByTestId("agent-add")).toBeEnabled();
  await expect(input).toHaveValue("first draft");
  await ask("continue first");
  await expect(replies.last()).toContainText("reply 2");
  expect(opened).toEqual([duplicate]);

  // Replacing only the second window by an account-based Agy must leave
  // the other conversation alive, and a reload must replay both sessions.
  await first.locator("button").click();
  await expect(input).toHaveValue("second draft");
  await tab.getByTestId("agent-open").click();
  await sheet.getByTestId("agent-agy").click();
  await expect(sheet.getByTestId("agy-setup")).toBeVisible();
  await sheet.getByTestId("agent-confirm").click();
  await expect(active).toHaveAttribute("data-agent-provider", "agy");
  await expect(replies).toHaveCount(0);
  await ask("agy message");
  await expect(replies).toHaveText([/Agy reply 1/]);
  expect(opened).toEqual([duplicate, duplicate]);
  expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
  await tab.reload();
  await expect(first).toHaveAttribute("data-agent-tab", duplicate!);
  await expect(replies).toHaveText([/agy message/]);
  await second.locator("button").click();
  await expect(replies).toHaveText([/first message/, /continue first/]);
});

test("rotating a key locally or in another browser preserves the unsent draft", async ({ app, tab }) => {
  const gui = tab.getByTestId("agent-gui");
  const input = tab.getByTestId("gui-prompt");
  const sheet = tab.getByTestId("agent-sheet");
  await expect(gui).toHaveAttribute("data-ready", "true");
  await input.fill("private draft");
  const original = await input.elementHandle();

  await tab.getByTestId("agent-open").click();
  await sheet.getByTestId("codex-key").fill("sk-offline-rotated");
  const next = tab.waitForEvent("websocket", (ws) => ws.url().includes("/agent/gui?"));
  await sheet.getByTestId("agent-confirm").click();
  await next;
  await expect(gui).toHaveAttribute("data-ready", "true");
  await expect(input).toHaveValue("private draft");
  expect(await original!.evaluate((el) => el.isConnected)).toBe(true);

  // A credential change in another browser must not silently resend the draft.
  const response = await fetch(app.base + "/api/agent/selection", {
    method: "PUT", headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ provider: "codex", authMode: "api_key", apiKey: "sk-offline-other", credentialsOnly: true }),
  });
  expect(response.ok).toBe(true);
  await tab.getByTestId("gui-reconnect").click();
  await expect(gui).toHaveAttribute("data-ready", "true");
  await expect(input).toHaveValue("private draft");
  await expect(tab.getByTestId("gui-user")).toHaveCount(0);
  await input.press("Enter");
  await expect(tab.getByTestId("gui-response")).toContainText("reply 1: private draft");
});

test.describe("Claude authentication", () => {
  test.use({ provider: "claude" });

  test("changing between an API key and account updates both windows without reloading", async ({ tab }) => {
    const sheet = tab.getByTestId("agent-sheet");
    const gui = tab.getByTestId("agent-gui");
    await expect(gui).toHaveAttribute("data-ready", "true");
    await tab.getByTestId("agent-add").click();
    await sheet.getByTestId("agent-claude").click();
    await expect(sheet.getByTestId("claude-setup")).toBeVisible();
    await sheet.getByTestId("agent-confirm").click();
    await expect(gui).toHaveCount(2);
    await expect(gui.last()).toHaveAttribute("data-ready", "true");

    await tab.getByTestId("agent-open").click();
    await sheet.getByTestId("claude-mode-account").click();
    await sheet.getByTestId("agent-confirm").click();
    await expect(gui).toHaveCount(0);
    const terminal = tab.getByTestId("chat-cli-terminal").locator(".xterm-rows");
    await expect(terminal).toContainText("Offline terminal ready");
    await tab.getByTestId("agent-tab-0").locator("button").click();
    await expect(terminal).toContainText("Offline terminal ready");

    await tab.getByTestId("agent-open").click();
    await sheet.getByTestId("claude-mode-apikey").click();
    await sheet.getByTestId("claude-key").fill("sk-offline-restored");
    await sheet.getByTestId("agent-confirm").click();
    await expect(gui).toHaveCount(2);
    await expect(gui.first()).toHaveAttribute("data-ready", "true");
    await expect(gui.last()).toHaveAttribute("data-ready", "true");
    await expect(terminal).toHaveCount(0);
  });
});
