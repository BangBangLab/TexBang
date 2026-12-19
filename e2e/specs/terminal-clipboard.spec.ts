import path from "node:path";
import { test, expect } from "../fixtures";

test.use({ ownServer: true, language: "default" });

/** Live browser E2E verification for HarnessTerminal copy/paste:
 *  1. Pressing Ctrl+V never sends raw 0x16 into headless CodeX (no X11 error).
 *  2. Pasting UTF-8 text uses bracketed paste cleanly.
 *  3. Pasting a PNG screenshot uploads to `.nexttex/attachments/` and pastes
 *     its sandbox absolute path to the active CLI.
 *  4. Real `@xterm/xterm` v6 parser decodes an OSC 52 UTF-8 binary frame from
 *     the PTY stream and writes it to `navigator.clipboard.writeText`.
 */
test("pastes text/images into the offline CodeX terminal without X11 errors and copies via real OSC 52", async ({
  tab,
}) => {
  const shotDir = process.env.TERM_CLIP_SHOT_DIR || "";
  const consoleErrors: string[] = [];
  tab.on("pageerror", (err) => consoleErrors.push(err.message));

  let emitToClient: ((payload: Buffer) => void) | null = null;
  await tab.routeWebSocket(/\/api\/projects\/[^/]+\/agent\/cli/, (ws) => {
    const server = ws.connectToServer();
    ws.onMessage((msg) => server.send(msg));
    server.onMessage((msg) => ws.send(msg));
    emitToClient = (payload: Buffer) => {
      ws.send(payload);
    };
  });

  // Spy on navigator.clipboard.writeText in the page to verify real copy calls.
  await tab.addInitScript(() => {
    const writes: string[] = [];
    (window as unknown as { __copiedTexts: string[] }).__copiedTexts = writes;
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (text: string) => {
          writes.push(text);
        },
        readText: async () => "clipboard-read-text",
      },
    });
  });

  await tab.setViewportSize({ width: 1440, height: 900 });
  await tab.reload();

  // Switch to CodeX via AgentSheet API Key mode (exact user flow).
  await tab.getByTestId("agent-open").click();
  const sheet = tab.getByTestId("agent-sheet");
  await expect(sheet).toBeVisible();
  await expect(sheet.getByTestId("claude-setup")).toBeVisible({ timeout: 10_000 });
  await sheet.getByTestId("agent-codex").click();
  await sheet.getByTestId("codex-mode-apikey").click();
  await sheet.getByTestId("codex-key").fill("sk-e2e-dummy-key");
  await sheet.getByTestId("codex-base-url").fill("https://api.openai.com/v1");
  await sheet.getByTestId("agent-confirm").click();
  await expect(sheet).toHaveCount(0);

  // API keys open chat by default. Wait for the newly selected provider,
  // then open its terminal before exercising the PTY clipboard bridge.
  await expect(tab.getByTestId("chat-gui-host")).toHaveAttribute("data-agent-provider", "codex");
  await tab.getByTestId("agent-surface").click();
  await tab.getByTestId("agent-surface-confirm").click();
  const terminal = tab.getByTestId("chat-cli-terminal");
  await expect(terminal).toBeVisible({ timeout: 20_000 });
  // Wait for CodeX TUI to finish loading its model/session (past the initial `loading` state).
  await expect(terminal.locator(".xterm-rows")).toContainText("Offline terminal ready", {
    timeout: 25_000,
  });

  // 1. Focus xterm and press Ctrl+V: must NOT trigger CodeX's X11 clipboard error.
  const viewport = terminal.locator(".nx-cli-viewport");
  await viewport.click();
  await tab.keyboard.press("Control+v");
  await tab.waitForTimeout(400);
  await expect(terminal.locator(".xterm-rows")).not.toContainText("X11 server connection timed out");
  await expect(terminal.locator(".xterm-rows")).not.toContainText("Failed to paste image");

  // 2. Paste UTF-8 Chinese text via browser paste event -> bracketed paste.
  await viewport.evaluate((el) => {
    const dt = new DataTransfer();
    dt.setData("text/plain", "你好BangTex");
    const ev = new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true });
    el.dispatchEvent(ev);
  });
  await expect(terminal.locator(".xterm-rows")).toContainText("你好BangTex", { timeout: 10_000 });

  // 3. Clear input line (Ctrl+U), then paste a real 1x1 PNG screenshot.
  await tab.keyboard.press("Control+u");
  await tab.waitForTimeout(200);

  const uploadPromise = tab.waitForResponse(
    (res) => res.url().includes("/agent/attachment") && res.request().method() === "POST",
    { timeout: 15_000 },
  );

  await viewport.evaluate((el) => {
    const b64 =
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
    const file = new File([bytes], "screenshot.png", { type: "image/png" });
    const dt = new DataTransfer();
    dt.items.add(file);
    const ev = new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true });
    el.dispatchEvent(ev);
  });

  const uploadResp = await uploadPromise;
  expect(uploadResp.status()).toBe(200);
  const uploaded = await uploadResp.json();
  expect(uploaded.absPath).toContain(".nexttex/attachments/");

  await expect(tab.getByTestId("chat-cli-terminal-clip-status")).toContainText("已粘贴图片", {
    timeout: 10_000,
  });
  await expect(terminal.locator(".xterm-rows")).toContainText(path.basename(uploaded.absPath), { timeout: 15_000 });
  await expect(terminal.locator(".xterm-rows")).not.toContainText("X11 server connection timed out");

  if (shotDir) {
    await terminal.screenshot({ path: path.join(shotDir, "verify_codex_image_paste.png") });
  }

  // 4. Emit a real binary OSC 52 UTF-8 frame through the live PTY WebSocket
  //    and verify real xterm.js decodes and copies it to the browser clipboard.
  expect(emitToClient).not.toBeNull();
  const sample = "TexBang 实测 OSC 52 复制成功";
  const b64 = Buffer.from(sample, "utf8").toString("base64");
  emitToClient!(Buffer.from(`\x1b]52;c;${b64}\x07`, "utf8"));

  await expect
    .poll(
      () =>
        tab.evaluate(() => (window as unknown as { __copiedTexts: string[] }).__copiedTexts),
      { timeout: 10_000 },
    )
    .toContain(sample);
  await expect(tab.getByTestId("chat-cli-terminal-clip-status")).toContainText("已复制", {
    timeout: 10_000,
  });

  if (shotDir) {
    await terminal.screenshot({ path: path.join(shotDir, "verify_codex_osc52_copy.png") });
  }

  expect(consoleErrors).toEqual([]);
});
