import path from "node:path";
import { test, expect } from "../fixtures";

test.use({ language: "default" });

/** BangTex engine selector: Beta corner badge, instant hover tooltip,
 *  project persistence, and real compilation under BangTex. */
test("switches project engine to BangTex with Beta badge, hover tooltip, and compiles", async ({
  app, project, tab,
}) => {
  const shotDir = process.env.BANGTEX_SHOT_DIR || "";
  await tab.setViewportSize({ width: 1360, height: 900 });
  await expect(tab.locator(".cm-editor")).toBeVisible({ timeout: 45_000 });

  // Open Settings -> Project tab (default Simplified Chinese locale).
  await tab.getByTestId("appearance").first().click();
  const sheet = tab.getByTestId("settings-sheet");
  await expect(sheet).toBeVisible();
  await sheet.getByTestId("settings-group-project").click();

  const bangtex = sheet.getByTestId("engine-bangtex");
  await expect(bangtex).toBeVisible();
  await expect(bangtex).toContainText("BangTex");

  // Top-right Beta badge sits inside the BangTex segment at its top-right corner.
  const badge = bangtex.locator(".nx-segment-badge");
  await expect(badge).toBeVisible();
  await expect(badge).toHaveText("Beta");

  const btnBox = (await bangtex.boundingBox())!;
  const badgeBox = (await badge.boundingBox())!;
  expect(badgeBox.x + badgeBox.width).toBeGreaterThanOrEqual(btnBox.x + btnBox.width - 6);
  expect(badgeBox.y).toBeLessThan(btnBox.y + 4);

  // Hover reveals the BangTex explanation tooltip without clipping inside the sheet pane.
  await bangtex.hover();
  const tip = bangtex.getByRole("tooltip");
  await expect(tip).toBeVisible();
  await expect(tip).toContainText("基于 XeTeX 重构的引擎");

  const paneBox = (await sheet.locator(".nx-settings-pane").boundingBox())!;
  const tipBox = (await tip.boundingBox())!;
  expect(tipBox.x).toBeGreaterThanOrEqual(paneBox.x);
  expect(tipBox.x + tipBox.width).toBeLessThanOrEqual(paneBox.x + paneBox.width);
  expect(tipBox.y + tipBox.height).toBeLessThanOrEqual(btnBox.y);

  // Select BangTex and capture light-theme hover screenshot if requested.
  await bangtex.click();
  await expect(bangtex).toHaveAttribute("aria-pressed", "true");
  await bangtex.hover();
  await expect(tip).toBeVisible();
  if (shotDir) {
    await sheet.screenshot({ path: path.join(shotDir, "verify_bangtex_settings_light.png") });
  }

  // Also check dark theme appearance and tooltip visibility.
  await sheet.getByTestId("settings-group-look").click();
  await sheet.getByTestId("theme-dark").click();
  await sheet.getByTestId("settings-group-project").click();
  await expect(bangtex).toHaveAttribute("aria-pressed", "true");
  await bangtex.hover();
  await expect(tip).toBeVisible();
  if (shotDir) {
    await sheet.screenshot({ path: path.join(shotDir, "verify_bangtex_settings_dark.png") });
  }

  // Close settings and verify real BangTex compilation succeeds.
  await tab.getByTestId("settings-close").click();
  await expect(sheet).toHaveCount(0);

  const compiled = await fetch(`${app.base}/api/projects/${project.id}/compile`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ full: true }),
  }).then((r) => r.json());

  expect(compiled.engine).toBe("bangtex");
  expect(compiled.outcome).toBe("ok");
  expect(compiled.engineVersion).toContain("BangTex");
});
