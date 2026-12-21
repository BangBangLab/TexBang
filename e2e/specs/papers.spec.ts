import type { Locator } from "@playwright/test";
import { test, expect } from "../fixtures";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

/** Pointing at a folder of papers.
 *
 *  The pipeline itself is covered in Python; this is about the parts that
 *  only exist in a browser: that the item is on the .bib file's menu and
 *  nowhere else, that the chooser browses the *server's* filesystem, and
 *  that a folder with nothing in it cannot be read by accident.
 */

async function browseFolder(chooser: Locator, folder: string) {
  // The initial directory listing fills the path field when it arrives.
  // Let it finish before entering a different path.
  const path = chooser.getByTestId("papers-path");
  await expect(path).toHaveValue(/\S/);
  await path.fill(folder);
  await path.press("Enter");
}

test("only a .bib file offers to be filled from a folder", async ({ tab }) => {
  await tab.getByLabel("Actions for main.tex").click();
  await expect(
    tab.getByRole("button", { name: /Add papers from a folder/ }),
  ).toHaveCount(0);
  await tab.keyboard.press("Escape");

  await tab.getByLabel("Actions for references.bib").click();
  await expect(
    tab.getByRole("button", { name: /Add papers from a folder/ }),
  ).toBeVisible();
});

test("the chooser browses the machine running NextTex", async ({ tab }) => {
  // In the test's own output folder, which Playwright clears on the next
  // run; under /tmp these were never removed (Q-069).
  const folder = test.info().outputPath("papers");
  mkdirSync(join(folder, "collection"), { recursive: true });
  writeFileSync(join(folder, "collection", "one.pdf"), "%PDF-1.4");
  writeFileSync(join(folder, "collection", "two.pdf"), "%PDF-1.4");

  await tab.getByLabel("Actions for references.bib").click();
  await tab.getByRole("button", { name: /Add papers from a folder/ }).click();

  const chooser = tab.getByTestId("papers-chooser");
  await expect(chooser).toBeVisible();
  await expect(chooser).toContainText("Add papers to references.bib");

  // Typed, because pasting a path somebody sent you is the fastest route
  // into a deep Zotero folder.
  await browseFolder(chooser, folder);
  await expect(chooser.getByRole("button", { name: /collection/ })).toBeVisible({
    timeout: 10_000,
  });

  // The count is of the whole tree, not just this folder: in a Zotero
  // storage/ tree every subfolder holds one paper and a shallow count
  // would say nothing is here.
  await expect(chooser.getByTestId("papers-count")).toContainText("2 PDFs");
  await expect(
    chooser.getByRole("button", { name: "Read 2 papers" }),
  ).toBeEnabled();
});

test("a folder's outcome reads as prose, and a PDF with no DOI is a row that can be given one", async ({
  tab,
}) => {
  // Two PDFs with nothing in them to find a DOI by: the scan runs, adds
  // nothing, and the drawer says so in words rather than as "2 not
  // identified", with a row per PDF and the one thing to do about it.
  const folder = test.info().outputPath("papers");
  mkdirSync(join(folder, "scans"), { recursive: true });
  // Two different files: the scan folds identical bytes into one paper.
  writeFileSync(join(folder, "scans", "scan-2019-03.pdf"), "%PDF-1.4\n% scan");
  writeFileSync(join(folder, "scans", "preprint.pdf"), "%PDF-1.4\n% preprint");
  await tab.getByLabel("Actions for references.bib").click();
  await tab.getByRole("button", { name: /Add papers from a folder/ }).click();
  const chooser = tab.getByTestId("papers-chooser");
  await browseFolder(chooser, join(folder, "scans"));
  await chooser.getByRole("button", { name: "Read 2 papers" }).click();

  await tab.getByTestId("bar-papers").click();
  const panel = tab.getByTestId("papers-panel");
  await expect(panel).toContainText("From the scans folder", { timeout: 30_000 });
  await expect(panel).toContainText("2 PDFs carry no DOI NextTex could find", { timeout: 30_000 });
  // One row per PDF, each with "Give a DOI" under the pointer (hidden at
  // rest, so counted by the element rather than by role).
  await expect(panel.locator("button", { hasText: "Give a DOI" })).toHaveCount(2);
  const preprint = panel.locator(".nx-row", { hasText: "preprint" });
  await preprint.hover();
  await expect(preprint.getByRole("button", { name: "Give a DOI" })).toBeVisible();
  await expect(panel).not.toContainText(/not identified|unidentified/);
  // Reading a folder is the heading's one button, as the page draws it;
  // the foot is the record check alone.
  await expect(panel).not.toContainText("Read a folder of PDFs");
  await tab.getByTestId("drawer").getByRole("button", { name: "Read a folder of PDFs" }).click();
  await expect(tab.getByTestId("papers-chooser")).toContainText("Add papers to references.bib");
  await tab.keyboard.press("Escape");
});

test("a folder with no papers cannot be read by accident", async ({ tab }) => {
  const empty = test.info().outputPath("empty");
  mkdirSync(empty, { recursive: true });

  await tab.getByLabel("Actions for references.bib").click();
  await tab.getByRole("button", { name: /Add papers from a folder/ }).click();
  const chooser = tab.getByTestId("papers-chooser");
  await browseFolder(chooser, empty);

  await expect(chooser.getByTestId("papers-count")).toContainText("No PDFs here.");
  await expect(chooser.getByRole("button", { name: /^Read/ })).toBeDisabled();
});

test("a folder that is not there says so, in place", async ({ tab }) => {
  await tab.getByLabel("Actions for references.bib").click();
  await tab.getByRole("button", { name: /Add papers from a folder/ }).click();
  const chooser = tab.getByTestId("papers-chooser");
  await browseFolder(chooser, "/definitely/not/here");
  await expect(chooser.getByText("There is no folder at that path.")).toBeVisible();
});

test("Escape closes the chooser without reading anything", async ({ tab, project }) => {
  // The template's bibliography holds one entry; emptied, so the drawer
  // has nothing to say but its one sentence.
  writeFileSync(join(project.root, "references.bib"), "");
  await tab.getByLabel("Actions for references.bib").click();
  await tab.getByRole("button", { name: /Add papers from a folder/ }).click();
  await expect(tab.getByTestId("papers-chooser")).toBeVisible();
  await tab.keyboard.press("Escape");
  await expect(tab.getByTestId("papers-chooser")).toHaveCount(0);
  // The drawer is there, because this project has a bibliography and
  // there are two things to do to one whether or not a folder has ever
  // been read. What must not have happened is a read: no papers, and no
  // account of a run.
  await tab.getByTestId("bar-papers").click();
  // Empty, the drawer is one sentence and the offer to read a folder; and
  // no account of a run, since none ran.
  await expect(tab.getByTestId("papers-panel")).toContainText("Nothing in the bibliography yet");
  await expect(tab.getByTestId("papers-panel")).not.toContainText("added");
  // With entries somebody typed, the sentence would be untrue, so the
  // drawer says what the file holds instead.
  writeFileSync(join(project.root, "references.bib"), "@book{knuth1984,\n  title = {The TeXbook},\n}\n");
  await tab.getByTestId("bar-files").click();
  await tab.getByTestId("bar-papers").click();
  await expect(tab.getByTestId("papers-panel")).toContainText("references.bib holds 1 entry.");
  await expect(tab.getByTestId("papers-panel")).not.toContainText("Nothing in the bibliography yet");
  await expect(tab.getByText(/not identified/)).toHaveCount(0);
});

test("a DOI on its own is enough, and the entries can be checked", async ({
  tab,
  page,
}) => {
  // R-084. The README calls working without an agent "a real option, not a
  // degraded one" and then describes two things that were agent tools and
  // nothing else. Both routes are answered here rather than let through:
  // they reach a publisher, and a browser test must not.
  await page.route("**/library/add", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        added: true,
        key: "LeCun2015deep",
        title: "Deep learning",
        author: "LeCun, Bengio, Hinton",
        year: "2015",
      }),
    }),
  );
  // A pasted DOI goes through the one field: the server resolves it to a
  // row, and the row's Add is the same Add a search result has.
  await page.route("**/library/search?*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        source: "doi",
        results: [{
          doi: "10.1038/nature14539", title: "Deep learning", first: "LeCun", authors: 3,
          year: "2015", journal: "Nature", names: ["Yann LeCun", "Yoshua Bengio", "Geoffrey Hinton"],
          abstract: "Deep learning allows computational models that are composed of multiple processing layers to learn representations of data.",
        }],
      }),
    }),
  );
  await page.route("**/library/verify", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        checked: 3,
        problems: [{ key: "knuth1984", issues: ["year is 1986, not 1984"] }],
        report: "",
      }),
    }),
  );

  await tab.getByTestId("bar-papers").click();
  const panel = tab.getByTestId("papers-panel");
  await expect(panel).toBeVisible({ timeout: 20_000 });

  await tab.getByTestId("papers-search").fill("10.1038/nature14539");
  await tab.keyboard.press("Enter");
  const row = tab.getByTestId("papers-result").first();
  await expect(row).toContainText("Deep learning");
  await expect(row).toContainText("LeCun et al., 2015, Nature");
  // The hover card carries what the row has no room for: every author,
  // the DOI in the mono, and the abstract.
  await row.hover();
  const card = tab.getByTestId("papers-card");
  await expect(card).toBeVisible({ timeout: 5_000 });
  await expect(card).toContainText("Yann LeCun, Yoshua Bengio, Geoffrey Hinton");
  await expect(card).toContainText("10.1038/nature14539");
  await expect(card).toContainText("Deep learning allows");
  await row.getByTestId("papers-result-add").click();
  // What it was added as, beside the row, so the key can be typed at once.
  await expect(row.getByTestId("papers-result-added")).toHaveText("added as LeCun2015deep");

  await tab.getByTestId("papers-verify").click();
  await expect(tab.getByTestId("papers-report")).toContainText("knuth1984");
  await expect(tab.getByTestId("papers-report")).toContainText("1986");
});

test("the literature can be searched without an agent, and a result added by its DOI", async ({
  tab, page,
}) => {
  /* The agent has had this search since its literature tool landed; the
     writer without an agent did not.  Both routes are answered here: they
     reach a publisher, and a browser test must not. */
  const asked: string[] = [];
  await page.route("**/library/search?*", (route) => {
    asked.push(new URL(route.request().url()).search);
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        source: "openalex",
        results: [
          { doi: "10.1038/nature14539", title: "Deep learning", first: "LeCun", authors: 3, year: "2015", journal: "Nature" },
          { doi: "", title: "A record with no DOI", first: "Nobody", authors: 1, year: "", journal: "" },
        ],
      }),
    });
  });
  await page.route("**/library/add", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ added: true, key: "LeCun2015deep", title: "Deep learning", author: "LeCun", year: "2015" }),
    }),
  );

  await tab.getByTestId("bar-papers").click();
  const panel = tab.getByTestId("papers-panel");
  await expect(panel).toBeVisible({ timeout: 20_000 });
  // The publisher chooser appears once there is something to ask.
  await expect(tab.getByTestId("papers-source")).toHaveCount(0);
  await tab.getByTestId("papers-search").fill("deep learning");
  await tab.getByTestId("papers-source").selectOption("openalex");
  await tab.getByTestId("papers-search").press("Enter");

  const rows = tab.getByTestId("papers-result");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("Deep learning");
  await expect(rows.nth(0)).toContainText("LeCun et al., 2015, Nature");
  await expect(rows.nth(1)).toContainText("no DOI");
  expect(asked[0]).toContain("q=deep%20learning");
  expect(asked[0]).toContain("source=openalex");

  await rows.nth(0).getByTestId("papers-result-add").click();
  await expect(rows.nth(0).getByTestId("papers-result-added")).toHaveText("added as LeCun2015deep");
});

test("the publisher chooser is as wide as the name it shows, and the query keeps the field", async ({ tab }) => {
  /* A native select took its longest option's width, Semantic Scholar's,
     whichever was chosen: Crossref sat at the left of a wide box with its
     chevron far off, and the query had about a third of the field. */
  await tab.getByTestId("bar-papers").click();
  const search = tab.getByTestId("papers-search");
  await search.fill("surface hopping electronic transitions");
  const frame = tab.getByTestId("papers-source-frame");
  const measure = async () => {
    const chooser = (await frame.boundingBox())!;
    const field = (await search.boundingBox())!;
    return { chooser: chooser.width, field: field.width };
  };
  const crossref = await measure();
  await tab.getByTestId("papers-source").selectOption("semanticscholar");
  const scholar = await measure();
  // The chooser follows its label, and Crossref is the shorter name.
  expect(crossref.chooser).toBeLessThan(scholar.chooser - 15);
  // With Crossref chosen, the query has the larger part of the field.
  expect(crossref.field).toBeGreaterThan(crossref.chooser * 2);
});

test("the drawer says nothing about the bibliography until it knows", async ({ tab }) => {
  // The writer: the "Read a folder of PDFs" button "appears for a
  // fraction of a second and flashes out".  The drawer's counts started at
  // zero and zero drew "Nothing in the bibliography yet" with its button
  // for the round trip, until the answer said the file holds an entry.
  // With the answer held back, neither state may show; when it lands, the
  // right one does, alone.
  //
  // Held until the checks below are done, not for a fixed time. It was
  // 700 ms, and on a loaded host the four rounds of checks took longer
  // than that, so the answer landed in the middle of them and the check
  // that nothing was said yet failed on the right answer (29 November
  // 2026, load average 155 on eight cores).
  let release = () => {};
  const released = new Promise<void>((resolve) => { release = resolve; });
  let held = 0;
  await tab.route("**/api/projects/*/library", async (route) => {
    held += 1;
    await released;
    await route.continue();
  });
  await tab.getByTestId("bar-papers").click();
  const panel = tab.getByTestId("papers-panel");
  await expect(panel).toBeVisible();
  await expect.poll(() => held, { timeout: 10_000 }).toBeGreaterThan(0);
  for (let i = 0; i < 4; i++) {
    await expect(panel.getByRole("button", { name: "Read a folder of PDFs" })).toHaveCount(0);
    await expect(panel).not.toContainText("Nothing in the bibliography yet");
    await expect(panel).not.toContainText("holds");
    await tab.waitForTimeout(100);
  }
  release();
  await expect(panel).toContainText("references.bib holds 1 entry.", { timeout: 10_000 });
  await expect(panel).not.toContainText("Nothing in the bibliography yet");
});

test("a book is added by its ISBN and says to check it against the title page", async ({
  tab,
  page,
}) => {
  // Catalogues drop co-authors and lower-case titles, so the row that
  // added a book says so, in the warn colour, under it.
  const added: unknown[] = [];
  await page.route("**/library/search?*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        source: "isbn",
        results: [{
          doi: "", isbn: "9780486691862", title: "Modern Quantum Chemistry", first: "Szabo",
          authors: 1, year: "1996", journal: "Dover Publications", names: ["Attila Szabo"],
          abstract: "",
        }],
      }),
    }),
  );
  await page.route("**/library/add", async (route) => {
    added.push(route.request().postDataJSON());
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        added: true, key: "Szabo1996modern", title: "Modern Quantum Chemistry",
        check: "From a library catalogue: check the author list and the title's capitals against the book's title page.",
      }),
    });
  });
  await tab.getByTestId("bar-papers").click();
  await expect(tab.getByTestId("papers-panel")).toBeVisible({ timeout: 20_000 });
  await tab.getByTestId("papers-search").fill("978-0-486-69186-2");
  await tab.keyboard.press("Enter");
  const row = tab.getByTestId("papers-result");
  await expect(row).toContainText("Modern Quantum Chemistry");
  await row.getByTestId("papers-result-add").click();
  await expect(row.getByTestId("papers-result-added")).toHaveText("added as Szabo1996modern");
  await expect(row.getByTestId("papers-result-check")).toContainText("title page");
  await expect(row.getByTestId("papers-result-check")).toHaveClass(/text-warn/);
  expect(added).toEqual([{ isbn: "9780486691862" }]);
});

test("an entry with nothing to look up can be marked checked by hand, and is kept apart", async ({
  tab,
  page,
}) => {
  const marked: unknown[] = [];
  await page.route("**/library/verify", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        checked: 4,
        problems: [
          { key: "horton2018", status: "FAIL", unidentified: true,
            issues: ["no DOI, ISBN or arXiv ID, so it cannot be looked up."] },
          { key: "kinetics", status: "FAIL", unidentified: true, isbn: "9780132139458",
            issues: ["no DOI, ISBN or arXiv ID, so it cannot be looked up."] },
        ],
        by_hand: ["allison2010", "g16"],
        report: "",
      }),
    }),
  );
  await page.route("**/library/checked-by-hand", async (route) => {
    marked.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify({ key: "horton2018", marked: true }) });
  });
  await tab.getByTestId("bar-papers").click();
  await expect(tab.getByTestId("papers-panel")).toBeVisible({ timeout: 20_000 });
  await tab.getByTestId("papers-verify").click();
  const report = tab.getByTestId("papers-report");
  await expect(report.getByTestId("papers-by-hand")).toContainText("allison2010, g16");
  // The ISBN is offered, not written.
  await expect(report.getByTestId("papers-problem-isbn")).toContainText("9780132139458");
  const first = report.getByTestId("papers-problem").first();
  await first.getByTestId("papers-mark-by-hand").click();
  await expect(first.getByTestId("papers-problem-marked")).toHaveText("Marked checked by hand.");
  expect(marked).toEqual([{ key: "horton2018" }]);
});
