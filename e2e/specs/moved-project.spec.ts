import { shareProject } from "../collab";
import { openWorkspace } from "../session";
import { renameSync, rmSync } from "node:fs";
import { join } from "node:path";
import { test, expect } from "../fixtures";

// A NextTex of its own: this spec removes project folders and reads what
// the projects screen says about them, and a shared server's list holds
// every other test's projects too.
test.use({ ownServer: true });

/** A project whose folder moved or went away.
 *
 *  Both of these were dead ends: the entry could not be removed, because a
 *  missing project had no id to address it by, and there was no way to say
 *  where the folder had gone short of removing it and adding the new path.
 */

test("a folder that is gone is reported, and the entry can be put in the trash and deleted", async ({
  app,
  project,
  page,
}) => {
  rmSync(project.root, { recursive: true, force: true });
  await openWorkspace(page, app);
  await expect(page.getByText("This folder is no longer there.")).toBeVisible({
    timeout: 20_000,
  });

  // A missing folder's row keeps its actions shown; its More menu has
  // nothing to download, only Archive and the trash; the trash needs no
  // confirm, and Delete in the trash is what Remove was.
  await page.getByTestId("row-more").click();
  await expect(page.getByTestId("row-menu").getByRole("menuitem")).toHaveText([
    "Archive", "Move to the trash",
  ]);
  await page.getByTestId("row-trash").click();
  await expect(page.getByText("This folder is no longer there.")).toHaveCount(0);
  await page.getByTestId("view-trash").click();
  await expect(page.getByText("This folder is no longer there.")).toBeVisible();
  await page.getByTestId("row-delete").click();
  // The confirmation used to collapse and do nothing at all.
  await page.getByTestId("confirm-delete").click();
  await expect(page.getByText("This folder is no longer there.")).toHaveCount(0, {
    timeout: 10_000,
  });
  await expect(page.getByTestId("view-empty")).toContainText("The trash is empty.");
});

test("a folder that moved can be pointed at its new home", async ({
  app,
  project,
  page,
}) => {
  const moved = join(project.root, "..", `${project.root.split("/").pop()}-moved`);
  renameSync(project.root, moved);

  await openWorkspace(page, app);
  await expect(page.getByText("This folder is no longer there.")).toBeVisible({
    timeout: 20_000,
  });

  await page.getByTestId("find-project").click();
  await page.getByPlaceholder("Where is it now?").fill(moved);
  await page.getByTestId("confirm-relocate").click();

  // The entry recovers in place rather than being thrown away and re-added.
  await expect(page.getByText("This folder is no longer there.")).toHaveCount(0, {
    timeout: 15_000,
  });
  await expect(page.getByText(moved, { exact: false })).toBeVisible();
  // And it opens, which is the whole point of recovering it.
  await page.getByText(moved, { exact: false }).click();
  await expect(page.locator(".cm-editor")).toBeVisible({ timeout: 30_000 });
});

test("Browse beside the path picks the folder it moved to, and Use this folder moves it", async ({
  app,
  project,
  page,
}) => {
  const moved = join(project.root, "..", `${project.root.split("/").pop()}-browsed`);
  renameSync(project.root, moved);

  await openWorkspace(page, app);
  await expect(page.getByText("This folder is no longer there.")).toBeVisible({ timeout: 20_000 });
  await page.getByTestId("find-project").click();
  await page.getByTestId("relocate-browse").click();
  const picker = page.getByTestId("folder-picker");
  await expect(picker.getByRole("heading", { name: "Which folder holds it?" })).toBeVisible();
  await picker.getByTestId("picker-path").fill(moved);
  await picker.getByTestId("picker-path").press("Enter");
  await expect(picker.getByTestId("picker-path")).toHaveValue(moved);
  await picker.getByTestId("pick-folder").click();
  // Choosing fills the field and moves nothing yet.
  await expect(picker).toHaveCount(0);
  await expect(page.getByTestId("relocate-path")).toHaveValue(moved);
  await expect(page.getByText("This folder is no longer there.")).toBeVisible();
  await page.getByTestId("confirm-relocate").click();
  await expect(page.getByText("This folder is no longer there.")).toHaveCount(0, { timeout: 15_000 });
  await expect(page.getByText(moved, { exact: false })).toBeVisible();
});

test("pointing it somewhere that is not there says so, on the row", async ({
  app,
  project,
  page,
}) => {
  rmSync(project.root, { recursive: true, force: true });
  await openWorkspace(page, app);
  await expect(page.getByText("This folder is no longer there.")).toBeVisible({
    timeout: 20_000,
  });

  await page.getByTestId("find-project").click();
  await page.getByPlaceholder("Where is it now?").fill("/nowhere/at/all");
  await page.getByTestId("confirm-relocate").click();
  // Beside the input it belongs to, not at the bottom of the screen under
  // the create form, where it would read as a create error.
  await expect(page.getByText(/no such directory/i)).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByText("This folder is no longer there.")).toBeVisible();
});

test("a folder removed while the project is open sends the editor back to the list", async ({
  tab,
  project,
}) => {
  // The watcher has to be looking at this root before it goes; a project
  // it picks up within a second of being opened.
  await tab.waitForTimeout(1_500);
  rmSync(project.root, { recursive: true, force: true });

  // Not a message inside an editor over nothing: the editor is left, and
  // the list says why, beside the row that says the folder is missing.
  await expect(tab.getByTestId("folder-lost")).toBeVisible({ timeout: 20_000 });
  await expect(tab.getByTestId("folder-lost")).toContainText("gone from this disk");
  await expect(tab.getByText("This folder is no longer there.")).toBeVisible();
  await expect(tab.locator(".cm-editor")).toHaveCount(0);

  await tab.getByRole("button", { name: "Dismiss" }).click();
  await expect(tab.getByTestId("folder-lost")).toHaveCount(0);
});

test("a private project whose folder is gone is not offered a rejoin", async ({
  app,
  project,
  page,
}) => {
  rmSync(project.root, { recursive: true, force: true });
  await openWorkspace(page, app);
  await expect(page.getByText("This folder is no longer there.")).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByTestId("find-project")).toBeVisible();
  await expect(page.getByTestId("rejoin-project")).toHaveCount(0);
});

for (const role of ["viewer", "editor"]) {
  test("relocating a missing lab project keeps its " + role + " membership", async ({ app, project, page }) => {
    await openWorkspace(page, app);
    const member = await shareProject(page, app, project.id, role);
    const moved = project.root + "-new";
    renameSync(project.root, moved);
    await page.reload();
    await expect(page.getByText("This folder is no longer there.")).toBeVisible();
    await page.getByTestId("find-project").click();
    await page.getByPlaceholder("Where is it now?").fill(moved);
    const relocated = page.waitForResponse(res => res.url().endsWith("/relocate") && res.ok());
    await page.getByTestId("confirm-relocate").click();
    const { id } = await (await relocated).json();
    await expect(page.getByText(moved, { exact: false })).toBeVisible();
    const response = await page.request.get(app.base + "/api/projects/" + id + "/members");
    expect((await response.json()).members).toContainEqual(expect.objectContaining({ userId: member, role }));
  });
}

test("a missing project can be located or dismissed on a phone without changing its folder", async ({
  app, project, page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const moved = project.root + "-new";
  renameSync(project.root, moved);
  await openWorkspace(page, app);
  await page.getByTestId("find-project").click();
  const where = page.getByPlaceholder("Where is it now?");
  await expect(where).toBeInViewport();
  await where.fill(moved);
  await page.getByRole("button", { name: "Cancel" }).click();
  await page.reload();
  await expect(page.getByText("This folder is no longer there.")).toBeVisible();
});
