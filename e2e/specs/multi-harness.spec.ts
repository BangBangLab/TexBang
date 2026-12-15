import fs from "node:fs";
import path from "node:path";
import { test, expect } from "../fixtures";

/** End-to-end coverage for the terminal-only multi-harness Coding Agent UI:
 *  1. Fixed display order: CodeX -> Agy -> Claude Code -> DSH -> No agent (no Bang Harness).
 *  2. Each harness displays its own inline SVG brand mark.
 *  3. Auth mode matrix: CodeX & Claude Code dual (Account | API Key), Agy Account-only,
 *     DSH Key-only.
 *  4. Anti-Chrome-password-save: zero <form>, zero type="password", masked SecretField.
 *  5. Terminal-only chat pane: mounts CLI terminal directly with no rendered chat composer.
 *  6. Resizing the right pane and switching to VS Code-style bottom dock in Settings never
 *     closes or restarts the active CLI terminal WebSocket.
 */

test("shows four CLI harnesses, mounts terminal directly, and preserves WS across resize and bottom dock", async ({ tab }) => {
  await tab.setViewportSize({ width: 1520, height: 960 });
  // The first terminal mounts before its socket opens. Finish that handshake
  // before counting the connections created by the reload.
  const rows = tab.getByTestId("chat-cli-terminal").locator(".xterm-rows");
  await expect(rows).toContainText("Offline terminal ready", { timeout: 20_000 });
  const cliSocketUrls: string[] = [];
  tab.on("websocket", (ws) => {
    if (ws.url().includes("/agent/cli")) {
      cliSocketUrls.push(ws.url());
    }
  });
  // Reload cleanly after attaching the listener so we capture the fresh terminal WebSocket opening.
  await tab.reload();
  await expect(rows).toContainText("Offline terminal ready", { timeout: 20_000 });
  expect(cliSocketUrls).toHaveLength(1);
  const socketsBeforeResize = cliSocketUrls.length;

  // 1. AgentSheet displays exactly the 4 CLI harnesses + No agent (no Bang Harness).
  await tab.getByTestId("agent-open").click();
  const sheet = tab.getByTestId("agent-sheet");
  await expect(sheet).toBeVisible();

  const choices = await sheet.locator('[role="radio"]').evaluateAll((els) =>
    els.map((el) => el.getAttribute("data-choice")),
  );
  expect(choices).toEqual(["codex", "agy", "claude", "dsh", "none"]);
  await expect(sheet.getByTestId("agent-openai")).toHaveCount(0);

  // 2. Every harness has its own inline SVG brand mark.
  for (const id of ["codex", "agy", "claude", "dsh", "none"]) {
    await expect(sheet.locator(`.nx-harness-icon[data-harness="${id}"] svg`)).toBeVisible();
  }

  // 3. No <form> or <input type="password"> anywhere in AgentSheet.
  await expect(sheet.locator("form")).toHaveCount(0);
  await expect(sheet.locator('input[type="password"]')).toHaveCount(0);

  // 4. Verify CodeX dual mode + masked SecretField (type="text" + .nx-secret-input).
  await sheet.getByTestId("agent-codex").click();
  const codexApiTab = sheet.getByTestId("codex-mode-apikey");
  if (await codexApiTab.isVisible()) {
    await codexApiTab.click();
    const keyInput = sheet.getByTestId("codex-key");
    await expect(keyInput).toBeVisible();
    await expect(keyInput).toHaveAttribute("type", "text");
    await expect(keyInput).toHaveClass(/nx-secret-input/);
    await expect(keyInput).toHaveAttribute("autocomplete", "off");
  }

  // 5. Agy is account-only (no key input).
  await sheet.getByTestId("agent-agy").click();
  await expect(sheet.getByTestId("agy-key")).toHaveCount(0);

  // 6. DSH is API-key-only with masked text input, never type="password".
  await sheet.getByTestId("agent-dsh").click();
  const dshKey = sheet.getByTestId("dsh-key");
  if (await dshKey.isVisible()) {
    await expect(dshKey).toHaveAttribute("type", "text");
    await expect(dshKey).toHaveClass(/nx-secret-input/);
    await expect(dshKey).toHaveAttribute("autocomplete", "off");
  }

  await sheet.getByTestId("agent-cancel").click();
  await expect(sheet).toHaveCount(0);

  // 7. Terminal-only pane: no rendered composer or Rendered/CLI switcher; CLI terminal is active.
  await expect(tab.getByTestId("chat-mode-rendered")).toHaveCount(0);
  await expect(tab.getByTestId("chat-mode-cli")).toHaveCount(0);
  await expect(tab.locator(".nx-composer-box")).toHaveCount(0);
  await expect(tab.getByTestId("chat-cli-terminal")).toBeVisible({ timeout: 10_000 });
  expect(cliSocketUrls.length).toBe(socketsBeforeResize);

  // 8. Drag the right-pane vertical resize handle: width changes, terminal WS does NOT restart.
  const chatPanel = tab.getByTestId("chat-panel");
  await expect(chatPanel).toHaveAttribute("data-terminal-position", "right");
  const initialBox = await chatPanel.boundingBox();
  expect(initialBox).not.toBeNull();

  const verticalSep = tab.locator('[role="separator"][aria-orientation="vertical"]').last();
  await expect(verticalSep).toBeVisible();
  const sepBox = await verticalSep.boundingBox();
  expect(sepBox).not.toBeNull();
  await verticalSep.hover();
  await tab.mouse.down();
  await tab.mouse.move(sepBox!.x - 90, sepBox!.y + sepBox!.height / 2, { steps: 8 });
  await tab.mouse.up();

  const widenedBox = await chatPanel.boundingBox();
  expect(widenedBox!.width).toBeGreaterThan(initialBox!.width + 20);
  await tab.waitForTimeout(300);
  expect(cliSocketUrls.length).toBe(socketsBeforeResize);

  // 9. Switch Terminal position to Bottom via Settings (VS Code-style layout).
  await tab.getByTestId("appearance").first().click();
  const settings = tab.getByTestId("settings-sheet");
  await expect(settings).toBeVisible();
  await settings.getByTestId("terminal-position-bottom").click();
  await settings.getByTestId("settings-close").click();
  await expect(settings).toHaveCount(0);

  await expect(chatPanel).toHaveAttribute("data-terminal-position", "bottom");
  await expect(chatPanel).toHaveClass(/nx-terminal-bottom/);
  await expect(tab.getByTestId("chat-cli-terminal")).toBeVisible();
  // Switching right -> bottom keeps the exact same WebSocket alive!
  await tab.waitForTimeout(300);
  expect(cliSocketUrls.length).toBe(socketsBeforeResize);

  // 10. Drag the horizontal bottom resize handle: height changes, terminal WS STILL does not restart.
  const bottomBoxBefore = await chatPanel.boundingBox();
  const horizSep = tab.locator('[role="separator"][aria-orientation="horizontal"]').first();
  await expect(horizSep).toBeVisible();
  const hBox = await horizSep.boundingBox();
  expect(hBox).not.toBeNull();
  await horizSep.hover();
  await tab.mouse.down();
  await tab.mouse.move(hBox!.x + hBox!.width / 2, hBox!.y - 70, { steps: 8 });
  await tab.mouse.up();

  const bottomBoxAfter = await chatPanel.boundingBox();
  expect(bottomBoxAfter!.height).toBeGreaterThan(bottomBoxBefore!.height + 20);
  await tab.waitForTimeout(300);
  expect(cliSocketUrls.length).toBe(socketsBeforeResize);

  // 11. Fold and restore the bottom terminal using the header toggle / bottom strip.
  await tab.getByTestId("chat-header").click();
  await expect(chatPanel).toBeHidden();
  const bottomStrip = tab.getByTestId("strip-slot-claude").getByRole("button");
  await expect(bottomStrip).toBeVisible();
  await bottomStrip.click();
  await expect(chatPanel).toBeVisible();
  expect(cliSocketUrls.length).toBe(socketsBeforeResize);

  // 12. Quick header button moves terminal cleanly back to right dock.
  await tab.getByTestId("terminal-position-toggle").click();
  await expect(chatPanel).toHaveAttribute("data-terminal-position", "right");
  expect(cliSocketUrls.length).toBe(socketsBeforeResize);
});

test("DSH uses native embedded WebUI with drag resize, bottom dock, and new-tab open", async ({ tab, context }) => {
  await tab.setViewportSize({ width: 1520, height: 920 });
  const errors: string[] = [];
  tab.on("pageerror", (e) => errors.push(e.message));

  const harnessesDone = tab
    .waitForResponse((r) => r.url().includes("/api/agent/harnesses"), { timeout: 10_000 })
    .catch(() => null);
  await tab.getByTestId("agent-open").click();
  await harnessesDone;
  const sheet = tab.getByTestId("agent-sheet");
  await expect(sheet).toBeVisible();
  const dshRadio = sheet.getByTestId("agent-dsh");
  // Skip live boot assertions when the test host does not have `dsh` installed.
  const dshText = await dshRadio.innerText();
  if (!/v\d/.test(dshText)) {
    await sheet.getByTestId("agent-cancel").click();
    return;
  }

  await dshRadio.click();
  await expect(sheet.getByTestId("dsh-key")).toBeVisible({ timeout: 5_000 });
  await sheet.getByTestId("dsh-key").fill("sk-dsh-e2e-test");
  await sheet.getByTestId("agent-confirm").click();
  await expect(sheet).toHaveCount(0);

  // DSH mounts native WebUI iframe directly (not xterm.js CLI terminal).
  await expect(tab.getByTestId("chat-cli-terminal")).toHaveCount(0);
  const iframeEl = tab.getByTestId("dsh-web-iframe");
  await expect(iframeEl).toBeVisible({ timeout: 30_000 });
  const frame = tab.frameLocator('[data-testid="dsh-web-iframe"]');
  await expect(frame.locator("#root")).not.toBeEmpty({ timeout: 20_000 });

  // Dismiss DSH first-run Preview Notice if shown and verify chat surface is visible.
  const contBtn = frame.getByRole("button", { name: "Continue" });
  if (await contBtn.isVisible({ timeout: 2_000 }).catch(() => false)) {
    await contBtn.click();
  }

  // Dragging vertical separator over the iframe widens the pane cleanly.
  const chatPanel = tab.getByTestId("chat-panel");
  const beforeBox = await chatPanel.boundingBox();
  const verticalSep = tab.locator('[role="separator"][aria-orientation="vertical"]').last();
  const sepBox = await verticalSep.boundingBox();
  await verticalSep.hover();
  await tab.mouse.down();
  await tab.mouse.move(sepBox!.x - 90, sepBox!.y + sepBox!.height / 2, { steps: 8 });
  await tab.mouse.up();
  const afterBox = await chatPanel.boundingBox();
  expect(afterBox!.width).toBeGreaterThan(beforeBox!.width + 30);

  // Dock toggle moves DSH WebUI to bottom without unmounting iframe.
  await tab.getByTestId("terminal-position-toggle").click();
  await expect(chatPanel).toHaveAttribute("data-terminal-position", "bottom");
  await expect(iframeEl).toBeVisible();

  // New-tab button opens standalone full-screen DSH WebUI cleanly.
  const [popup] = await Promise.all([
    context.waitForEvent("page"),
    tab.getByTestId("dsh-web-open-tab").click(),
  ]);
  await expect(popup.locator("#root")).not.toBeEmpty({ timeout: 20_000 });
  await popup.close();

  expect(errors).toEqual([]);
});

test("ContextPanel auto-creates AGENTS.md & CLAUDE.md on memory save and syncs commands to all harnesses", async ({
  tab,
  project,
}) => {
  await tab.setViewportSize({ width: 1480, height: 920 });
  const errors: string[] = [];
  tab.on("pageerror", (err) => errors.push(String(err)));

  const agentsPath = path.join(project.root, "AGENTS.md");
  const claudePath = path.join(project.root, "CLAUDE.md");

  // Untouched project must NOT have AGENTS.md or CLAUDE.md yet.
  expect(fs.existsSync(agentsPath)).toBe(false);
  expect(fs.existsSync(claudePath)).toBe(false);

  // Open ContextPanel inside the Coding Agent pane.
  await tab.getByTestId("context-open").click();
  await expect(tab.getByTestId("harness-sync-status")).toBeVisible();

  // Save project memory -> auto-creates AGENTS.md + CLAUDE.md referencing @AGENTS.md.
  await tab.getByTestId("memory-edit").click();
  await tab
    .getByTestId("memory-editor")
    .fill("- 优先使用国际单位制与 booktabs 三线表\n- 所有公式编号保持连续");
  await tab.getByTestId("memory-save").click();
  await expect(tab.getByTestId("memory-text")).toContainText("booktabs");

  expect(fs.existsSync(agentsPath)).toBe(true);
  expect(fs.existsSync(claudePath)).toBe(true);
  expect(fs.readFileSync(agentsPath, "utf8")).toContain("booktabs");
  expect(fs.readFileSync(claudePath, "utf8")).toContain("@AGENTS.md");

  // Save formatting rules inline -> immediately updates AGENTS.md.
  await tab.getByTestId("summary-edit-style").click();
  await tab
    .getByTestId("summary-editor-style")
    .fill("- 双栏 IEEEtran 格式\n- 图题居中，表题置顶");
  await tab.getByTestId("summary-save-style").click();
  await expect(tab.getByTestId("summary-preview-style")).toContainText("IEEEtran");
  expect(fs.readFileSync(agentsPath, "utf8")).toContain("IEEEtran");

  // Sync commands to .agents/skills/ and .claude/commands/.
  await tab.getByTestId("harness-sync-now").click();
  await expect(tab.getByTestId("context-notice")).toBeVisible();
  expect(
    fs.existsSync(path.join(project.root, ".agents", "skills", "review-friendly", "SKILL.md")),
  ).toBe(true);
  expect(
    fs.existsSync(path.join(project.root, ".claude", "commands", "review-friendly.md")),
  ).toBe(true);

  // FileTree displays AGENTS.md & CLAUDE.md while hiding .agents/ and .claude/.
  const treeToggle = tab.getByTestId("tree-toggle");
  if (await treeToggle.isVisible().catch(() => false)) {
    const treeVisible = await tab.locator('[role="tree"]').isVisible().catch(() => false);
    if (!treeVisible) await treeToggle.click();
  }
  await expect(tab.locator('[role="tree"] [data-path="AGENTS.md"]')).toBeVisible({ timeout: 10_000 });
  await expect(tab.locator('[role="tree"] [data-path="CLAUDE.md"]')).toBeVisible({ timeout: 10_000 });
  await expect(tab.locator('[role="tree"] [data-path=".agents"]')).toHaveCount(0);
  await expect(tab.locator('[role="tree"] [data-path=".claude"]')).toHaveCount(0);

  // Open AGENTS.md in editor so QA screenshot shows both AGENTS.md and ContextPanel cleanly.
  await tab.locator('[role="tree"] [data-path="AGENTS.md"]').click();
  await tab.waitForTimeout(300);
  const qaShot = process.env.TEXBANG_QA_SHOT;
  if (qaShot) {
    await tab.screenshot({ path: qaShot });
  }

  // Triggering a command switches back to the live CLI terminal cleanly.
  await tab.getByTestId("prompt-run-review-friendly").click();
  await expect(tab.getByTestId("chat-cli-terminal")).toBeVisible();

  expect(errors).toEqual([]);
});

test("the offline CLI echoes typed input through the actual PTY", async ({ tab }) => {
  const terminal = tab.getByTestId("chat-cli-terminal");
  const rows = terminal.locator(".xterm-rows");
  await expect(rows).toContainText("Offline terminal ready");
  await terminal.locator(".xterm-screen").click();
  await tab.keyboard.type("a short question");
  await tab.keyboard.press("Enter");
  await expect(rows).toContainText("Received a short question");
  await tab.locator(".cm-content").first().click();
  await expect(tab.locator(".cm-content").first()).toBeFocused();
});

test("live PTY terminal never closes or restarts across viewport breakpoints, UI zoom, theme switches, and dock toggles", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1600, height: 900 });
  const terminal = tab.getByTestId("chat-cli-terminal");
  const rows = terminal.locator(".xterm-rows");
  await expect(rows).toContainText("Offline terminal ready", { timeout: 20_000 });

  const cliSockets: string[] = [];
  let cliCloseCount = 0;
  let resizeFramesSent = 0;
  tab.on("websocket", (ws) => {
    if (!ws.url().includes("/agent/cli")) return;
    cliSockets.push(ws.url());
    ws.on("close", () => {
      cliCloseCount += 1;
    });
    ws.on("framesent", (frame) => {
      if (typeof frame.payload === "string" && frame.payload.includes('"type":"resize"')) {
        resizeFramesSent += 1;
      }
    });
  });

  // Reload once so our listener observes the single active PTY WebSocket from open onward.
  await tab.reload();
  await expect(rows).toContainText("Offline terminal ready", { timeout: 20_000 });
  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);

  // Echo a unique marker string into the live PTY so we prove true process/buffer continuity.
  await terminal.locator(".xterm-screen").click();
  await tab.keyboard.type("SURVIVE_MARKER_944");
  await tab.keyboard.press("Enter");
  await expect(rows).toContainText("Received SURVIVE_MARKER_944", { timeout: 10_000 });

  // 1. Resize viewport across chat (1400px) and tight (900px) breakpoints and back.
  for (const vp of [
    { width: 1300, height: 900 },
    { width: 850, height: 600 },
    { width: 1600, height: 900 },
  ]) {
    await tab.setViewportSize(vp);
    await tab.waitForTimeout(250);
  }
  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);

  // 2. Switch UI zoom 100% -> 150% -> 100% via SettingsSheet (crosses 1400px shell breakpoint twice).
  await tab.getByTestId("appearance").first().click();
  const largerScale = tab.getByRole("button", { name: /Larger interface|放大|增大/ }).first();
  const smallerScale = tab.getByRole("button", { name: /Smaller interface|缩小|减小/ }).first();
  for (let step = 0; step < 3; step += 1) {
    if (await largerScale.isEnabled()) await largerScale.click();
  }
  await tab.waitForTimeout(250);
  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);
  for (let step = 0; step < 3; step += 1) {
    if (await smallerScale.isEnabled()) await smallerScale.click();
  }
  await tab.waitForTimeout(250);
  await tab.getByTestId("settings-close").click();
  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);

  // 3. Switch theme presets light -> dark -> light via ThemeGallery.
  await tab.getByTestId("theme-switcher").first().click();
  await tab.getByTestId("theme-card-plum-nebula").click();
  await tab.waitForTimeout(150);
  await tab.getByTestId("theme-card-vermilion-paper").click();
  await tab.waitForTimeout(150);
  await tab.keyboard.press("Escape");
  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);

  // 4. Toggle dock right -> bottom -> right and verify marker survives intact.
  await expect(tab.getByTestId("terminal-position-toggle")).toBeVisible();
  await tab.getByTestId("terminal-position-toggle").click();
  await expect(tab.getByTestId("chat-panel")).toHaveAttribute("data-terminal-position", "bottom");
  await tab.waitForTimeout(200);
  await tab.getByTestId("terminal-position-toggle").click();
  await expect(tab.getByTestId("chat-panel")).toHaveAttribute("data-terminal-position", "right");
  await tab.waitForTimeout(200);

  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);
  expect(resizeFramesSent).toBeGreaterThan(0);
  await expect(rows).toContainText("Received SURVIVE_MARKER_944");

  // 5. Drag the right terminal divider wider and narrower and verify xterm + live PTY SIGWINCH adapt without restart.
  let probeSeq = 0;
  const queryPty = async (): Promise<{ cols: number; rows: number; winches: number }> => {
    const tag = `s${++probeSeq}`;
    await terminal.locator(".xterm-screen").click();
    await tab.keyboard.type(`__SIZE__:${tag}`);
    await tab.keyboard.press("Enter");
    const re = new RegExp(`PTY_SIZE:${tag} (\\d+)x(\\d+) WINCH=(\\d+)`);
    await expect(rows).toContainText(re, { timeout: 10_000 });
    const text = (await rows.textContent()) ?? "";
    const match = text.match(re);
    expect(match).toBeTruthy();
    return { cols: Number(match![1]), rows: Number(match![2]), winches: Number(match![3]) };
  };

  const beforeDrag = await queryPty();
  const chatHandle = tab
    .locator('[role="separator"][aria-label*="终端宽度"], [role="separator"][aria-label*="terminal width"]')
    .first();
  const hb = (await chatHandle.boundingBox())!;
  await tab.mouse.move(hb.x + hb.width / 2, hb.y + hb.height / 2);
  await tab.mouse.down();
  await tab.mouse.move(hb.x + hb.width / 2 - 160, hb.y + hb.height / 2, { steps: 10 });
  await tab.mouse.up();
  await tab.waitForTimeout(350);

  const afterWider = await queryPty();
  expect(afterWider.cols).toBeGreaterThan(beforeDrag.cols + 8);
  expect(afterWider.winches).toBeGreaterThan(beforeDrag.winches);
  const wideDims = await terminal.evaluate((el) => {
    const vp = el.querySelector(".nx-cli-viewport") as HTMLElement;
    const screen = el.querySelector(".xterm-screen") as HTMLElement;
    return {
      vpW: vp.getBoundingClientRect().width,
      screenW: screen.getBoundingClientRect().width,
    };
  });
  expect(wideDims.vpW - wideDims.screenW).toBeLessThan(48);

  const hb2 = (await chatHandle.boundingBox())!;
  await tab.mouse.move(hb2.x + hb2.width / 2, hb2.y + hb2.height / 2);
  await tab.mouse.down();
  await tab.mouse.move(hb2.x + hb2.width / 2 + 180, hb2.y + hb2.height / 2, { steps: 10 });
  await tab.mouse.up();
  await tab.waitForTimeout(350);

  const afterNarrower = await queryPty();
  expect(afterNarrower.cols).toBeLessThan(afterWider.cols - 8);
  expect(afterNarrower.winches).toBeGreaterThan(afterWider.winches);
  expect(cliSockets).toHaveLength(1);
  expect(cliCloseCount).toBe(0);
});
