import { test, expect } from "../fixtures";

/** Flat colour-block 2.5D default styling, redesigned logo, and 16-theme gallery. */

test("opens in the white-base Tangerine Cloud light 2.5D theme with flat solid geometry", async ({ tab }) => {
  await expect(tab.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(tab.locator("html")).toHaveAttribute("data-preset", "tangerine-cloud");

  // Brand SVG mark is pure flat facets with zero gradient definitions.
  const gradients = await tab.locator('svg[aria-label="TexBang"] linearGradient, svg[aria-label="TexBang"] radialGradient').count();
  expect(gradients).toBe(0);

  // Core 2.5D surfaces avoid CSS background gradients.
  const hasGradient = await tab.evaluate(() => {
    const selectors = [
      '[data-testid="activity-bar"]',
      '[data-testid="title-bar"]',
      '[data-testid="preview-pane"]',
      '[data-testid="theme-switcher"]',
      '[data-testid="lang-switcher"]',
    ];
    return selectors.some((sel) => {
      const el = document.querySelector(sel);
      return el ? getComputedStyle(el).backgroundImage.includes("gradient(") : false;
    });
  });
  expect(hasGradient).toBe(false);
});

test("displays 12 light and 4 dark pure-HTML WebUI thumbnails and switches themes cleanly", async ({ tab }) => {
  await expect(tab.getByTestId("theme-switcher")).toHaveCount(1);
  await tab.getByTestId("theme-switcher").click();

  const popover = tab.getByTestId("theme-popover");
  await expect(popover).toBeVisible();
  await expect(popover.getByTestId("theme-grid-light").locator(".nx-theme-card")).toHaveCount(12);
  await expect(popover.getByTestId("theme-grid-dark").locator(".nx-theme-card")).toHaveCount(4);

  // Each abstract HTML thumbnail shows key workspace modules.
  const sampleThumb = popover.getByTestId("theme-thumb-tangerine-cloud");
  await expect(sampleThumb.locator(".nx-mini-top")).toBeVisible();
  await expect(sampleThumb.locator(".nx-mini-rail")).toBeVisible();
  await expect(sampleThumb.locator(".nx-mini-drawer")).toBeVisible();
  await expect(sampleThumb.locator(".nx-mini-editor")).toBeVisible();
  await expect(sampleThumb.locator(".nx-mini-pdf")).toBeVisible();
  await expect(sampleThumb.locator(".nx-mini-chat")).toBeVisible();

  // Switch to preserved warm-paper Apricot Celadon and verify live tokens update.
  await popover.getByTestId("theme-card-apricot-celadon").click();
  await expect(tab.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(tab.locator("html")).toHaveAttribute("data-preset", "apricot-celadon");
  const apricotSurround = await tab.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue("--surround").trim().toUpperCase(),
  );
  expect(apricotSurround).toBe("#F3E7DD");

  // Switch to a dark preset (Plum Nebula) and verify persistence across reload.
  await popover.getByTestId("theme-card-plum-nebula").click();
  await expect(tab.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(tab.locator("html")).toHaveAttribute("data-preset", "plum-nebula");

  await tab.keyboard.press("Escape");
  await expect(popover).toHaveCount(0);

  await tab.reload();
  await tab.locator(".cm-editor").waitFor({ timeout: 20_000 });
  await expect(tab.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(tab.locator("html")).toHaveAttribute("data-preset", "plum-nebula");
});

test("keeps a single top-right switcher visible as right panes fold", async ({ tab }) => {
  await expect(tab.getByTestId("theme-switcher")).toHaveCount(1);
  await expect(tab.getByTestId("chat-header").getByTestId("theme-switcher")).toHaveCount(1);

  // Fold the chat column: controls move to preview-header.
  await tab.getByTestId("chat-header").click();
  await expect(tab.getByTestId("theme-switcher")).toHaveCount(1);
  await expect(tab.getByTestId("preview-header").getByTestId("theme-switcher")).toHaveCount(1);

  // Return to projects screen: full pill controls sit in the top-right app bar.
  await tab.getByTestId("switch-project").click();
  await expect(tab.getByTestId("project-views")).toBeVisible();
  await expect(tab.getByTestId("theme-switcher")).toHaveCount(1);
  await expect(tab.getByTestId("lang-switcher")).toHaveCount(1);
});
