import { test, expect } from "../fixtures";

test("project exclusion settings survive reopening and only remove the selected pattern", async ({ tab }) => {
  const open = async () => {
    await tab.getByTestId("appearance").click();
    await tab.getByTestId("settings-group-project").click();
  };
  await open();
  const list = tab.getByTestId("settings-not-shared");
  for (const entry of ["scratch/", "*.dat"]) {
    await list.getByLabel("Add to what is not shared").fill(entry);
    await list.getByRole("button", { name: "Add" }).click();
    await expect(list.getByText(entry)).toBeVisible();
  }
  await tab.keyboard.press("Escape");
  await tab.reload();
  await expect(tab.locator(".cm-editor")).toBeVisible();
  await open();
  await expect(list.getByText("scratch/")).toBeVisible();
  await list.getByRole("button", { name: "Share scratch/ again" }).click();
  await expect(list.getByText("scratch/")).toHaveCount(0);
  await expect(list.getByText("*.dat")).toBeVisible();
});
