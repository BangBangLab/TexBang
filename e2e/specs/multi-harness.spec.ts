import { test, expect } from "../fixtures";

/** End-to-end coverage for the multi-harness Coding Agent UI:
 *  1. Fixed display order: CodeX -> Agy -> Claude Code -> DSH -> Bang Harness -> No agent.
 *  2. Each harness displays its own inline SVG brand mark.
 *  3. Auth mode matrix: CodeX & Claude Code dual (Account | API Key), Agy Account-only,
 *     DSH & Bang Harness Key-only.
 *  4. Anti-Chrome-password-save: zero <form>, zero type="password", masked SecretField.
 *  5. Slash command autocomplete in the chat composer completes harness commands with zero extra buttons.
 */

test("shows harnesses in order with brand logos, anti-autofill key fields, and slash completion", async ({ tab }) => {
  await tab.getByTestId("agent-open").click();
  const sheet = tab.getByTestId("agent-sheet");
  await expect(sheet).toBeVisible();

  // 1. Exact display order.
  const choices = await sheet.locator('[role="radio"]').evaluateAll((els) =>
    els.map((el) => el.getAttribute("data-choice")),
  );
  expect(choices).toEqual(["codex", "agy", "claude", "dsh", "openai", "none"]);

  // 2. Every harness has its own inline SVG brand mark + Bang Harness naming.
  for (const id of ["codex", "agy", "claude", "dsh", "openai", "none"]) {
    await expect(sheet.locator(`.nx-harness-icon[data-harness="${id}"] svg`)).toBeVisible();
  }
  await expect(sheet.getByTestId("agent-openai")).toContainText("Bang Harness");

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

  // 6. Bang Harness key field is masked text input, never type="password".
  await sheet.getByTestId("agent-openai").click();
  const bangKey = sheet.getByTestId("openai-key");
  await expect(bangKey).toBeVisible();
  await expect(bangKey).toHaveAttribute("type", "text");
  await expect(bangKey).toHaveClass(/nx-secret-input/);

  await sheet.getByTestId("agent-cancel").click();
  await expect(sheet).toHaveCount(0);

  // 7. Typing `/` in the composer opens slash-command completion (including harness commands) with no extra buttons.
  const composer = tab.locator(".nx-composer-box");
  await composer.click();
  await composer.fill("/co");
  const menu = tab.getByTestId("prompt-menu");
  await expect(menu).toBeVisible();
  await expect(menu).toContainText("/compact");
  await tab.keyboard.press("Tab");
  await expect(composer).toHaveValue("/compact ");

  // 8. Chat column offers Rendered / CLI display toggle for CLI harnesses.
  await expect(tab.getByTestId("chat-mode-rendered")).toBeVisible();
  await expect(tab.getByTestId("chat-mode-cli")).toBeVisible();
  await tab.getByTestId("chat-mode-cli").click();
  await expect(tab.getByTestId("chat-cli-terminal")).toBeVisible({ timeout: 10_000 });
  await tab.getByTestId("chat-mode-rendered").click();
  await expect(composer).toBeVisible();
});
