import { test, expect } from "../fixtures";

/** End-to-end coverage for VS Code-style multi-window Coding Agent management:
 *  1. `↗` button sits right beside `.nx-column-agent` in `chat-header` and reuses AgentSheet.
 *  2. Up to 4 concurrent agents (including duplicate harnesses) run simultaneously; `↗` disables at 4.
 *  3. Switching cards is instant and preserves live PTY output without restarting sockets.
 *  4. Dragging cards horizontally reorders them, and reloading the browser preserves both order
 *     and live background PTY sessions (replaying scrollback).
 *  5. Right-clicking a card opens the close/configure menu ONLY when > 1 agents are open, and
 *     closing a card kills its backend process while keeping sibling agents running.
 */

test("manages up to 4 draggable agents, preserves background PTYs across reload, and closes via right-click", async ({
  tab,
}) => {
  await tab.setViewportSize({ width: 1560, height: 940 });
  const errors: string[] = [];
  tab.on("pageerror", (e) => errors.push(e.message));

  const terminal = tab.getByTestId("chat-cli-terminal");
  const rows = terminal.locator(".xterm-rows");
  await expect(rows).toContainText("Offline terminal ready", { timeout: 20_000 });

  // 1. Single agent: right-click does NOT open a close menu; `↗` button is visible and enabled.
  await tab.getByTestId("agent-tab-0").click({ button: "right" });
  await expect(tab.getByTestId("agent-tab-menu")).toHaveCount(0);
  const addBtn = tab.getByTestId("agent-add");
  await expect(addBtn).toBeVisible();
  await expect(addBtn).toBeEnabled();

  // Type a unique marker into Agent 1.
  await terminal.locator(".xterm-screen").click();
  await tab.keyboard.type("MARKER_ONE_101");
  await tab.keyboard.press("Enter");
  await expect(rows).toContainText("Received MARKER_ONE_101", { timeout: 10_000 });

  const id0 = await tab.getByTestId("agent-tab-0").getAttribute("data-agent-tab");
  expect(id0).toBeTruthy();

  // 2. Click `↗` to reuse AgentSheet (add mode hides "No agent") and launch Agent 2 (Claude Code 2).
  await addBtn.click();
  const sheet = tab.getByTestId("agent-sheet");
  await expect(sheet).toBeVisible();
  await expect(sheet.getByTestId("agent-none")).toHaveCount(0);
  await sheet.getByTestId("agent-claude").click();
  await sheet.getByTestId("agent-confirm").click();
  await expect(sheet).toHaveCount(0);

  await expect(tab.getByTestId("agent-tab-0")).toContainText("Claude Code 1");
  await expect(tab.getByTestId("agent-tab-1")).toContainText("Claude Code 2");
  await expect(tab.getByTestId("agent-tab-1")).toHaveAttribute("data-active", "true");
  const id1 = await tab.getByTestId("agent-tab-1").getAttribute("data-agent-tab");
  expect(id1).toBeTruthy();
  expect(id1).not.toBe(id0);

  // Agent 2 has its own live PTY; type a distinct marker.
  await expect(rows).toContainText("Offline terminal ready", { timeout: 20_000 });
  await terminal.locator(".xterm-screen").click();
  await tab.keyboard.type("MARKER_TWO_202");
  await tab.keyboard.press("Enter");
  await expect(rows).toContainText("Received MARKER_TWO_202", { timeout: 10_000 });

  // Track sockets from here: switching tabs must NOT open new sockets!
  const socketsDuringSwitch: string[] = [];
  tab.on("websocket", (ws) => {
    if (ws.url().includes("/agent/cli")) socketsDuringSwitch.push(ws.url());
  });

  // Switch back to Agent 1 and then back to Agent 2: zero new sockets, both markers intact.
  await tab.getByTestId("agent-tab-0").locator("button").click();
  await expect(tab.getByTestId("agent-tab-0")).toHaveAttribute("data-active", "true");
  await expect(rows).toContainText("Received MARKER_ONE_101");

  await tab.getByTestId("agent-tab-1").locator("button").click();
  await expect(tab.getByTestId("agent-tab-1")).toHaveAttribute("data-active", "true");
  await expect(rows).toContainText("Received MARKER_TWO_202");
  expect(socketsDuringSwitch).toHaveLength(0);

  // 3. Launch Agent 3 and Agent 4: `↗` button becomes disabled at the 4-agent cap.
  for (let i = 0; i < 2; i += 1) {
    await addBtn.click();
    await expect(sheet).toBeVisible();
    await sheet.getByTestId("agent-claude").click();
    await sheet.getByTestId("agent-confirm").click();
    await expect(sheet).toHaveCount(0);
  }
  await expect(tab.getByTestId("agent-tab-3")).toBeVisible();
  await expect(addBtn).toBeDisabled();

  const beforeOrder = await Promise.all(
    [0, 1, 2, 3].map((i) => tab.getByTestId(`agent-tab-${i}`).getAttribute("data-agent-tab")),
  );
  expect(beforeOrder).toHaveLength(4);

  // 4. Drag card 0 across to the right of card 2 to reorder horizontally.
  const firstBox = (await tab.getByTestId("agent-tab-0").boundingBox())!;
  const thirdBox = (await tab.getByTestId("agent-tab-2").boundingBox())!;
  await tab.mouse.move(firstBox.x + firstBox.width / 2, firstBox.y + firstBox.height / 2);
  await tab.mouse.down();
  await tab.mouse.move(thirdBox.x + thirdBox.width * 0.85, thirdBox.y + thirdBox.height / 2, {
    steps: 10,
  });
  await tab.mouse.up();

  await expect(tab.getByTestId("agent-tab-2")).toHaveAttribute("data-agent-tab", beforeOrder[0]!);
  const afterOrder = await Promise.all(
    [0, 1, 2, 3].map((i) => tab.getByTestId(`agent-tab-${i}`).getAttribute("data-agent-tab")),
  );
  expect(afterOrder).toEqual([beforeOrder[1], beforeOrder[2], beforeOrder[0], beforeOrder[3]]);

  // 5. Reload the browser: reordered tabs AND live background PTY scrollback survive!
  await tab.reload();
  await expect(tab.getByTestId("agent-tab-3")).toBeVisible({ timeout: 20_000 });
  const reloadedOrder = await Promise.all(
    [0, 1, 2, 3].map((i) => tab.getByTestId(`agent-tab-${i}`).getAttribute("data-agent-tab")),
  );
  expect(reloadedOrder).toEqual(afterOrder);

  // Switch to the moved Agent 1 (now at index 2) and verify its background PTY replayed MARKER_ONE_101!
  await tab.getByTestId("agent-tab-2").locator("button").click();
  await expect(rows).toContainText("Received MARKER_ONE_101", { timeout: 15_000 });

  // Switch to Agent 2 (now at index 0) and verify its background PTY replayed MARKER_TWO_202!
  await tab.getByTestId("agent-tab-0").locator("button").click();
  await expect(rows).toContainText("Received MARKER_TWO_202", { timeout: 15_000 });

  // 6. Right-click card 3 and close it via context menu: count drops to 3 and `↗` re-enables.
  const closedId = await tab.getByTestId("agent-tab-3").getAttribute("data-agent-tab");
  await tab.getByTestId("agent-tab-3").click({ button: "right" });
  const menu = tab.getByTestId("agent-tab-menu");
  await expect(menu).toBeVisible();
  await expect(menu.getByTestId("agent-tab-configure")).toBeVisible();
  await expect(menu.getByTestId("agent-tab-close")).toBeVisible();
  const shotDir = process.env.TEXBANG_MULTI_SHOT_DIR;
  if (shotDir) {
    await tab.waitForTimeout(220);
    await tab.screenshot({ path: `${shotDir}/multi-agent-light.png` });
    await tab.keyboard.press("Escape");
    await tab.getByTestId("theme-switcher").first().click();
    await tab.getByTestId("theme-card-plum-nebula").click();
    await tab.keyboard.press("Escape");
    await tab.waitForTimeout(200);
    await tab.getByTestId("agent-tab-3").click({ button: "right" });
    await expect(menu).toBeVisible();
    await tab.waitForTimeout(220);
    await tab.screenshot({ path: `${shotDir}/multi-agent-dark.png` });
  }
  await menu.getByTestId("agent-tab-close").click();

  await expect(menu).toHaveCount(0);
  await expect(tab.locator(`[data-agent-tab="${closedId}"]`)).toHaveCount(0);
  await expect(tab.getByTestId("agent-tab-3")).toHaveCount(0);
  await expect(addBtn).toBeEnabled();

  // Sibling Agent 2 is still alive and responsive after closing Agent 4.
  await terminal.locator(".xterm-screen").click();
  await tab.keyboard.type("STILL_ALIVE_303");
  await tab.keyboard.press("Enter");
  await expect(rows).toContainText("Received STILL_ALIVE_303", { timeout: 10_000 });

  expect(errors).toEqual([]);
});
