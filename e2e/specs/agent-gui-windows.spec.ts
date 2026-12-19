import { test, expect } from "../gui-fixtures";
import type { Page } from "@playwright/test";

test.use({ ownServer: true });

async function openWindow(tab: Page) {
  await tab.getByTestId("agent-add").click();
  const sheet = tab.getByTestId("agent-sheet");
  await sheet.getByTestId("agent-codex").click();
  await sheet.getByTestId("agent-confirm").click();
  await expect(sheet).toHaveCount(0);
}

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

test("the conversation menu keeps live work, settings and drafts in the right window", async ({ tab }) => {
  const active = tab.getByTestId("chat-gui-host");
  const prompt = active.getByTestId("gui-prompt");
  const mode = active.getByTestId("gui-mode");
  const menu = tab.getByTestId("gui-sessions-menu");
  const switcher = active.getByTestId("gui-sessions");
  const ask = async (text: string) => {
    await expect(active.getByTestId("agent-gui")).toHaveAttribute("data-ready", "true");
    await prompt.fill(text);
    await prompt.press("Enter");
  };
  await ask("approval");
  await expect(active.getByTestId("gui-response")).toContainText("reply 1: accept");
  await mode.click();
  await tab.getByRole("menuitemradio", { name: /^Ask/ }).click();
  await expect(mode).toHaveText("Ask");
  await ask("question");
  await expect(active.getByTestId("gui-request")).toBeVisible();
  await prompt.fill("Save these notes");
  const original = await prompt.elementHandle();
  await expect(active.getByTestId("gui-new")).toBeDisabled();
  await openWindow(tab);
  await expect(active.getByTestId("gui-response")).toHaveCount(0);
  await expect(prompt).toBeFocused();
  await expect(mode).toHaveText("Auto");
  await ask("Review the appendix");
  await expect(active.getByTestId("gui-response")).toContainText("reply 1: Review the appendix");
  await prompt.fill("Another draft");
  await switcher.click();
  await expect(menu.getByRole("menuitemradio", { checked: true })).toContainText("Review the appendix");
  const first = menu.getByRole("menuitemradio", { name: /approval/ });
  await expect(first).toContainText("Needs your reply");
  await first.click();
  await expect(prompt).toHaveValue("Save these notes");
  await expect(prompt).toBeFocused();
  await expect(mode).toHaveText("Ask");
  expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
  await active.getByTestId("gui-reply").fill("Results");
  await active.getByTestId("gui-answer").click();
  await expect(active.getByTestId("gui-response").last()).toContainText("reply 2: Results");
  await switcher.click();
  const other = menu.getByRole("menuitemradio", { name: /Review the appendix/ });
  await expect(other).toContainText("Draft");
  await other.click();
  await expect(prompt).toHaveValue("Another draft");
  await prompt.press("Enter");
  await expect(active.getByTestId("gui-response").last()).toContainText("reply 2: Another draft");
  await tab.reload();
  await expect(switcher).toHaveText("Review the appendix");
  await switcher.click();
  await first.click();
  await expect(active.getByTestId("gui-response").last()).toContainText("reply 2: Results");
  await expect(mode).toHaveText("Ask");
});

test("only the header arrow needs a free window, the summary plus works at the limit", async ({ tab }) => {
  const active = tab.getByTestId("chat-gui-host");
  const input = active.getByTestId("gui-prompt");
  const create = active.getByTestId("gui-new");
  const menu = tab.getByTestId("gui-sessions-menu");
  await input.fill("Draft in window one");
  for (let count = 2; count <= 4; ++count) {
    await openWindow(tab);
    await expect(tab.getByTestId("agent-gui")).toHaveCount(count);
    await expect(active.getByTestId("agent-gui")).toHaveAttribute("data-ready", "true");
  }
  await expect(tab.getByTestId("agent-add")).toBeDisabled();
  await input.fill("Fourth window");
  await input.press("Enter");
  await expect(active.getByTestId("gui-response")).toContainText("Fourth window");
  await expect(create).toBeEnabled();
  await create.click();
  await expect(active.getByTestId("gui-response")).toHaveCount(0);
  await expect(tab.getByTestId("agent-gui")).toHaveCount(4);
  await active.getByTestId("gui-sessions").click();
  await expect(menu.getByTestId("gui-fresh")).toBeEnabled();
  await expect(menu.getByRole("menuitemradio")).toHaveCount(4);
  await menu.getByTestId("gui-close").click();
  await expect(tab.getByTestId("agent-gui")).toHaveCount(4);
  await active.getByTestId("gui-close-confirm").click();
  await expect(tab.getByTestId("agent-gui")).toHaveCount(3);
  await expect(tab.getByTestId("agent-add")).toBeEnabled();
  await active.getByTestId("gui-sessions").click();
  await menu.getByRole("menuitemradio", { name: /Draft/ }).click();
  await expect(input).toHaveValue("Draft in window one");
});

test("closed and previous conversations stay searchable and resume in their original threads", async ({ tab }) => {
  const active = tab.getByTestId("chat-gui-host");
  const prompt = active.getByTestId("gui-prompt");
  const replies = active.getByTestId("gui-response");
  const history = tab.getByTestId("gui-history-sheet");
  const openHistory = async () => {
    await active.getByTestId("gui-sessions").click();
    await tab.getByTestId("gui-history").click();
    await expect(history).toBeInViewport({ ratio: 1 });
  };
  const send = async (text: string, turn: number) => {
    await expect(active.getByTestId("agent-gui")).toHaveAttribute("data-ready", "true");
    await prompt.fill(text);
    await prompt.press("Enter");
    await expect(replies.last()).toContainText(`reply ${turn}: ${text}`);
  };

  await send("Original chapter", 1);
  const windowId = await active.getAttribute("data-agent-window");
  const original = await prompt.elementHandle();
  const newWindows: string[] = [];
  tab.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/agent/windows")) newWindows.push(request.url());
  });
  tab.on("websocket", (ws) => { if (ws.url().includes("/agent/gui?")) newWindows.push(ws.url()); });
  await prompt.fill("Unsent appendix");
  await active.getByTestId("gui-new").click();
  await expect(replies).toHaveCount(0);
  await expect(prompt).toBeFocused();
  await expect(prompt).toHaveValue("Unsent appendix");
  expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
  await expect(active).toHaveAttribute("data-agent-window", windowId!);
  await expect(tab.getByTestId("agent-gui")).toHaveCount(1);
  await send("New appendix", 1);
  expect(newWindows).toEqual([]);
  await tab.setViewportSize({ width: 375, height: 720 });
  await expect(tab.getByTestId("chat-panel")).toHaveAttribute("aria-hidden", "true");
  await tab.keyboard.press("Control+Alt+KeyA");
  await openHistory();
  const items = history.getByTestId("gui-history-item");
  await expect(items).toHaveCount(2);
  await history.getByRole("searchbox").fill("chapter");
  await expect(items).toHaveCount(1);
  await history.getByTestId("gui-history-preview").click();
  await expect(history.getByTestId("gui-response")).toContainText("Original chapter");
  await expect(tab.getByTestId("agent-gui")).toHaveCount(1);
  await history.getByRole("button", { name: "Resume chat" }).click();
  await expect(replies).toHaveText([/Original chapter/]);
  await send("Continue this chapter", 2);
  await active.getByTestId("gui-sessions").click();
  await tab.getByTestId("gui-close").click();
  await active.getByTestId("gui-close-confirm").click();
  await expect(replies).toHaveText([/New appendix/]);
  await tab.setViewportSize({ width: 1600, height: 900 });
  await openHistory();
  await items.filter({ hasText: "Original chapter" }).click();
  await expect(replies).toHaveText([/Original chapter/, /Continue this chapter/]);
  await send("After reopening", 3);
  await openHistory();
  await items.filter({ hasText: "New appendix" }).click();
  await expect(replies).toHaveText([/New appendix/]);
  await expect(tab.getByTestId("agent-gui")).toHaveCount(2);
});
