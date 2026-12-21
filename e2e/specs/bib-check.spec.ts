import { test, expect } from "../fixtures";

/** Bibliography checks while you type.
 *
 *  A `.bib` file gets rows in the drawer the way a `.tex` file gets chktex
 *  rows, and the rows follow the typing: fix the entry and the row leaves
 *  without reopening the file.  `@` at the start of a line completes the
 *  entry types with their required fields as tab stops, and
 *  `\bibliographystyle{` in a `.tex` file completes the styles this TeX
 *  has.
 */

const BIB = [
  "@article{knuth84,",
  "  author = {Donald E. Knuth},",
  "  title = {Literate programming},",
  "  year = {1984}",
  "}",
  "@article{knuth84,",
  "  author = {Donald E. Knuth},",
  "  title = {Literate programming},",
  "  journal = {The Computer Journal},",
  "  year = {1984}",
  "}",
  "",
].join("\n");

test("a .bib file's rows are in the drawer and leave as the entry is fixed", async ({
  app, project, tab,
}) => {
  await expect(tab.locator(".cm-editor")).toBeVisible({ timeout: 45_000 });
  await fetch(`${app.base}/api/projects/${project.id}/file`, {
    method: "PUT",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ path: "references.bib", text: BIB, compile: false, create: true }),
  });
  await tab.locator('[role="tree"] [data-path="references.bib"]').click();
  await expect(tab.locator(".cm-content")).toContainText("knuth84", { timeout: 15_000 });

  // F8 can jump to a build warning in main.tex while this file is
  // still being checked. Open the drawer without changing files.
  await tab.getByTestId("bar-build").click();
  const drawer = tab.getByTestId("diagnostics");
  await expect(drawer).toBeVisible();
  await expect(drawer.getByText("@article knuth84 has no journal")).toBeVisible({ timeout: 15_000 });
  await expect(drawer.getByText(/knuth84 is defined again/)).toBeVisible();

  // Type the journal in, and the row goes without the file being reopened.
  const editor = tab.locator(".cm-content");
  await editor.click();
  await tab.keyboard.press("Control+Home");
  await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("ArrowDown");
  await tab.keyboard.press("Home");
  await tab.keyboard.type("  journal = {The Computer Journal},\n");
  await expect(drawer.getByText("@article knuth84 has no journal")).toHaveCount(0, { timeout: 15_000 });
  await expect(drawer.getByText(/knuth84 is defined again/)).toBeVisible();

  // A new entry: @ at the start of a line offers the types, and the
  // snippet has the required fields.
  await tab.keyboard.press("Control+End");
  await tab.keyboard.type("\n@inp");
  const list = tab.locator(".cm-tooltip-autocomplete");
  await expect(list).toBeVisible({ timeout: 10_000 });
  await expect(list.locator("li[aria-selected]")).toContainText("@inproceedings");
  await tab.waitForTimeout(400);
  await tab.keyboard.press("Tab");
  await expect(list).toHaveCount(0);
  await expect(editor).toContainText("booktitle = {");
  await expect(editor).toContainText("@inproceedings{key,");
});

test("\\bibliographystyle completes the styles this TeX has", async ({ tab }) => {
  await expect(tab.locator(".cm-editor")).toBeVisible({ timeout: 45_000 });
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+End");
  await tab.keyboard.type("\n\\bibliographystyle{pl");
  const list = tab.locator(".cm-tooltip-autocomplete");
  await expect(list).toBeVisible({ timeout: 15_000 });
  await expect(list).toContainText("plain");
});

test("a row's repair is a verb under the pointer, and the row goes once it is made", async ({
  app, project, tab,
}) => {
  // One entry with unprotected capitals and a url beside its DOI, and a
  // second with the same DOI: three rows a press repairs.
  const bib = [
    "@article{lee2019,",
    "  author = {Lee, Ada},",
    "  title = {Surface hopping with BERT},",
    "  journal = {J},",
    "  year = {2019},",
    "  doi = {10.2/y},",
    "  url = {https://example.org/lee}",
    "}",
    "",
    "@article{lee2019b,",
    "  author = {Lee, Ada},",
    "  title = {Surface hopping},",
    "  year = {2019},",
    "  doi = {10.2/Y}",
    "}",
    "",
  ].join("\n");
  await expect(tab.locator(".cm-editor")).toBeVisible({ timeout: 45_000 });
  await fetch(`${app.base}/api/projects/${project.id}/file`, {
    method: "PUT",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ path: "references.bib", text: bib, compile: false, create: true }),
  });
  await tab.locator('[role="tree"] [data-path="references.bib"]').click();
  await expect(tab.locator(".cm-content")).toContainText("lee2019b", { timeout: 15_000 });
  await tab.getByTestId("bar-build").click();
  const drawer = tab.getByTestId("diagnostics");
  await expect(drawer).toBeVisible();

  const press = async (message: RegExp, verb: string) => {
    const row = drawer.locator("div.group").filter({ hasText: message });
    await row.hover();
    await row.getByTestId("diagnostic-repair").filter({ hasText: verb }).click();
    await expect(drawer.getByText(message)).toHaveCount(0, { timeout: 15_000 });
  };
  await press(/title has BERT unprotected/, "Protect capitals");
  await expect(tab.locator(".cm-content")).toContainText("{BERT}");
  await press(/an abstract, or a url beside its DOI/, "Drop them");
  await expect(tab.locator(".cm-content")).not.toContainText("example.org");
  await press(/lee2019b has the same DOI as lee2019/, "Merge");
  // lee2019 had the journal, so it stayed.
  await expect(tab.locator(".cm-content")).not.toContainText("lee2019b");
});
