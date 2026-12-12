import { test, expect } from "../fixtures";

/** The kit, measured on real surfaces.
 *
 *  The visual overhaul put every primitive under frontend/src/ui on one
 *  scale: radii 4 (controls), 8 (menus and cards), 12 (sheets); heights 28
 *  (controls) and 32 (rows); one family, Source Sans 3; planes separated by
 *  tone rather than hairlines.  The unit tests in ui/kit.test.tsx render
 *  the primitives on their own; these open the surfaces a writer actually
 *  sees and read what the browser painted, because a token that is
 *  defined and not applied measures nothing.
 */

const style = (page: any, selector: string, property: string) =>
  page.locator(selector).first().evaluate(
    (el: Element, prop: string) => getComputedStyle(el).getPropertyValue(prop),
    property,
  );

test("the two strips under the panes are one 28 px edge", async ({ tab }) => {
  // The status strip and the preview's strip meet at the split, so they
  // are the same height, the same ground and both without a rule above
  // them, or the bottom of the window ends in a step.
  await tab.setViewportSize({ width: 1600, height: 1000 });
  const status = tab.getByTestId("status-strip");
  const preview = tab.getByTestId("preview-footer");
  await expect(status).toBeVisible();
  await expect(preview).toBeVisible();
  for (const strip of [status, preview]) {
    const box = (await strip.boundingBox())!;
    expect(Math.round(box.height), "a strip is not 28 px").toBe(28);
  }
  for (const [strip, header] of [[status, "editor-header"], [preview, "preview-header"]] as const) {
    const background = await tab.getByTestId(header).evaluate(el => getComputedStyle(el).backgroundColor);
    await expect(strip).toHaveCSS("background-color", background);
  }
  expect(await style(tab, "[data-testid=status-strip]", "border-top-width")).toBe("0px");
  expect(await style(tab, "[data-testid=preview-footer]", "border-top-width")).toBe("0px");
  // What left the status strip: the path (the tab names the file), the
  // repository line and History (both drawers).
  await expect(status.getByRole("button", { name: "History" })).toHaveCount(0);
  await expect(status).not.toContainText("main.tex");
  // And the preview's strip says Download where it said Save, since the
  // header's menu already says Download for the same file.
  await expect(preview.getByTestId("save-pdf")).toHaveText("Download", { timeout: 60_000 });
});

test("a menu is the kit's card: 12 px radius, no border, the sans", async ({ tab }) => {
  // The source tab's menu: the download menu it read went with the
  // title bar, the downloads being a drawer now.
  await tab.locator('[data-tab][aria-current="true"], [data-tab]').first().click({ button: "right" });
  const menu = tab.getByTestId("tab-menu");
  await expect(menu).toBeVisible();
  expect(await style(tab, "[data-testid=tab-menu]", "border-top-left-radius")).toBe("12px");
  expect(await style(tab, "[data-testid=tab-menu]", "border-top-width")).toBe("0px");
  expect(await style(tab, "[data-testid=tab-menu]", "font-family")).toContain("Source Sans 3");
  await tab.keyboard.press("Escape");
});

test("a sheet is the kit's sheet: 16 px radius on the scrim", async ({ tab }) => {
  // The report sheet, from the drawer's foot: sharing is a drawer inside
  // a project now, so the sheet read here is the one the foot opens.
  await tab.getByTestId("report-problem").click();
  const sheet = tab.getByTestId("report-sheet");
  await expect(sheet).toBeVisible();
  expect(await style(tab, "[data-testid=report-sheet]", "border-top-left-radius")).toBe("16px");
  await tab.keyboard.press("Escape");
});

test("the kit's controls are 28 px and the strip's segments 22 px", async ({ app, project, tab }) => {
  await tab.getByTestId("bar-people").click();
  const settings = tab.getByTestId("appearance").first();
  const button = (await settings.boundingBox())!;
  expect(Math.round(button.height)).toBe(28);
  const scroll = tab.getByTestId("preview-footer").getByRole("button", { name: "Scroll" });
  const box = (await scroll.boundingBox())!;
  expect(Math.round(box.height)).toBe(22);
  await expect(scroll).toHaveAttribute("aria-pressed", "true");
});
