import { test, expect, openProject } from "../fixtures";
import { startServer } from "../server";
import { openWorkspace } from "../session";

test.use({ ownServer: true });

test("choosing no agent closes the sheet and survives a reload", async ({ app, page, project }) => {
  await openWorkspace(page, app);
  await page.getByTestId("set-up-agent").click();
  const sheet = page.getByTestId("agent-sheet");
  await sheet.getByTestId("agent-none").click();
  await sheet.getByTestId("agent-confirm").click();
  await expect(sheet).toHaveCount(0);
  await page.reload();
  await openProject(page, project.root);
  await expect(page.getByTestId("chat-panel")).toHaveCount(0);
  await expect(page.getByTestId("chat-cli-terminal")).toHaveCount(0);
  await expect(page.locator(".cm-content")).toBeEditable();
});

test("an unsaved change of agent is discarded by Escape", async ({ tab }) => {
  await tab.getByTestId("agent-open").click();
  await tab.getByTestId("agent-dsh").click();
  await tab.keyboard.press("Escape");
  await expect(tab.getByTestId("agent-sheet")).toHaveCount(0);
  await tab.getByTestId("agent-open").click();
  await expect(tab.getByTestId("agent-claude")).toHaveAttribute("aria-checked", "true");
});

test("an unavailable provider cannot accept credentials", async ({ tab }) => {
  await tab.getByTestId("agent-open").click();
  await tab.getByTestId("agent-dsh").click();
  await expect(tab.getByTestId("agent-dsh")).toContainText("Not installed");
  await expect(tab.getByTestId("dsh-key")).toHaveCount(0);
  await expect(tab.getByTestId("agent-confirm")).toBeDisabled();
});

for (const provider of ["codex", "claude"]) {
  test(provider + " accepts a masked key without exposing it on reopening", async ({ tab }) => {
    await tab.getByTestId("agent-open").click();
    await tab.getByTestId("agent-" + provider).click();
    await tab.getByTestId(provider + "-mode-apikey").click();
    const key = tab.getByTestId(provider + "-key");
    await expect(key).toHaveClass(/nx-secret-input/);
    await expect(key).toHaveAttribute("autocomplete", "off");
    const sample = "offline-e2e-key-" + provider;
    await key.fill(sample);
    await tab.getByTestId("agent-confirm").click();
    await expect(tab.getByTestId("agent-sheet")).toHaveCount(0);
    await tab.getByTestId("agent-open").click();
    await expect(tab.getByTestId("agent-" + provider)).toHaveAttribute("aria-checked", "true");
    await expect(key).toHaveValue("");
    expect(await tab.locator("body").innerText()).not.toContain(sample);
  });
}

test("a custom Codex endpoint and model survive the agent sheet", async ({ tab }) => {
  await tab.getByTestId("agent-open").click();
  await tab.getByTestId("agent-codex").click();
  await tab.getByTestId("codex-mode-apikey").click();
  await tab.getByTestId("codex-key").fill("test-key");
  await tab.getByTestId("codex-base-url").fill("http://127.0.0.1:9/v1");
  await tab.getByTestId("codex-model").fill("local-test-model");
  await tab.getByTestId("agent-confirm").click();
  await expect(tab.getByTestId("agent-sheet")).toHaveCount(0);
  await tab.reload();
  await tab.getByTestId("agent-open").click();
  await expect(tab.getByTestId("codex-base-url")).toHaveValue("http://127.0.0.1:9/v1");
  await expect(tab.getByTestId("codex-model")).toHaveValue("local-test-model");
});

test("switching to an account-only provider clears the key controls", async ({ tab }) => {
  await tab.getByTestId("agent-open").click();
  await tab.getByTestId("agent-codex").click();
  await tab.getByTestId("codex-mode-apikey").click();
  await tab.getByTestId("codex-key").fill("example-only");
  await tab.getByTestId("agent-agy").click();
  await expect(tab.getByTestId("codex-key")).toHaveCount(0);
  await expect(tab.getByTestId("agy-sign-in")).toBeVisible();
  await expect(tab.getByTestId("agent-sheet").locator(".nx-secret-input")).toHaveCount(0);
});

test("account terminals fit the sheet on first connection and resize without restarting", async ({ tab }) => {
  const logins: URL[] = [];
  const sizes: { cols: number; rows: number }[] = [];
  tab.on("websocket", (socket) => {
    const url = new URL(socket.url());
    if (!url.pathname.endsWith("/login/ws")) return;
    logins.push(url);
    socket.on("framesent", ({ payload }) => {
      if (typeof payload !== "string") return;
      const frame = JSON.parse(payload);
      if (frame.type === "resize") sizes.push(frame);
    });
  });
  await tab.getByTestId("agent-open").click();
  const sheet = tab.getByTestId("agent-sheet");
  await sheet.getByTestId("agent-codex").click();
  await sheet.getByTestId("codex-mode-apikey").click();
  await sheet.getByTestId("codex-model").fill("unsaved-model");
  await sheet.getByTestId("codex-mode-account").click();

  for (const provider of ["codex", "agy", "claude"]) {
    await tab.setViewportSize({ width: 1366, height: 768 });
    const choice = sheet.getByTestId("agent-" + provider);
    await choice.click();
    const before = logins.length;
    await sheet.getByTestId(provider + "-sign-in").click();
    const terminal = sheet.getByTestId(provider + "-login-terminal");
    const rows = terminal.locator(".xterm-rows");
    await expect(rows).toContainText(provider === "claude" ? "Paste the code here" : "Offline terminal ready");
    if (provider === "claude") await expect(terminal.getByRole("link")).toBeVisible();
    await expect(terminal.locator("textarea")).toBeFocused();
    expect(logins[before].pathname).toBe(`/api/agent/harnesses/${provider}/login/ws`);
    expect(Number(logins[before].searchParams.get("cols"))).toBeGreaterThanOrEqual(100);
    expect(Number(logins[before].searchParams.get("rows"))).toBeGreaterThanOrEqual(28);

    sizes.length = 0;
    await tab.setViewportSize({ width: 800, height: 600 });
    await expect.poll(() => sizes.at(-1)?.cols ?? Infinity).toBeLessThan(100);
    expect(sizes.at(-1)?.cols).toBeGreaterThanOrEqual(80);
    expect(sizes.at(-1)?.rows).toBeGreaterThanOrEqual(24);
    await expect(terminal.locator(".xterm-screen")).toBeInViewport({ ratio: 1 });
    await expect(sheet).toBeInViewport({ ratio: 1 });
    expect(logins).toHaveLength(before + 1);

    await terminal.getByTestId(provider + "-login-terminal-close").click();
    await expect(choice).toBeFocused();
    await expect(choice).toHaveAttribute("aria-checked", "true");
  }

  await sheet.getByTestId("agent-codex").click();
  await sheet.getByTestId("codex-mode-apikey").click();
  await expect(sheet.getByTestId("codex-model")).toHaveValue("unsaved-model");
});

for (const action of ["sign-in", "console"]) {
  test("an isolated Claude " + action + " uses the login PTY and accepts a code", async ({ page }) => {
    const app = await startServer({
      NEXTTEX_FAKE_CLAUDE_AUTH: "",
    });
    try {
      await openWorkspace(page, app);
      await page.getByTestId("set-up-agent").click();
      await page.getByTestId("agent-claude").click();
      await page.getByTestId("claude-" + action).click();
      const term = page.getByTestId("claude-login-terminal");
      await expect(term.locator(".xterm-rows")).toContainText("Paste the code here");
      await term.locator(".xterm-screen").click();
      await page.keyboard.type("offline-authorization-code");
      await page.keyboard.press("Enter");
      await expect(page.getByTestId("claude-sign-out")).toBeVisible({ timeout: 20_000 });
    } finally {
      await app.stop();
    }
  });
}

test("a legacy OpenAI provider cannot overwrite the chosen CLI", async ({ app, tab }) => {
  const response = await tab.request.post(app.base + "/api/agent/provider", {
    data: { provider: "openai", key: "offline-key" },
  });
  expect(response.status()).toBe(400);
  await tab.reload();
  await expect(tab.getByTestId("agent-open")).toHaveText("Claude Code");
});
