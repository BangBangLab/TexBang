import AxeBuilder from "@axe-core/playwright";
import { test as base, expect as baseExpect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import { test, expect } from "../fixtures";
import { ROOT, seedProject, startServer, type Instance } from "../server";

async function gotoAuthed(page: Page, app: Instance) {
  const parsed = new URL(app.base);
  await page.context().addCookies([{
    name: "nexttex_token",
    value: app.token,
    domain: parsed.hostname,
    path: "/",
    httpOnly: true,
    sameSite: "Lax",
  }]);
  await page.goto(`${app.base}/`);
  await page.getByTestId("project-views").waitFor();
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("texbang.locale", "en"));
});
base.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("texbang.locale", "en"));
});

/** The New project sheet's Start from, and the browser Change opens.
 *
 *  The chosen template is one block with Change at its end; Change turns
 *  the sheet into a field over kind chips over a list grouped by kind,
 *  with guides for the venues NextTex cannot ship.  A choice is one
 *  press and goes back to the form; a template whose class this TeX
 *  lacks says so, and Create installs it first.
 */

async function openBrowser(page: Page) {
  await page.getByTestId("new-project").click();
  const sheet = page.getByTestId("way-form");
  await expect(sheet).toBeVisible();
  await expect(sheet.getByTestId("template-chosen")).toContainText("西交课程报告模板");
  await sheet.getByTestId("template-change").click();
  await expect(sheet.getByTestId("template-browser")).toBeVisible();
  return sheet;
}

const titles = (sheet: ReturnType<Page["getByTestId"]>) =>
  sheet.getByTestId("template-list").locator(".nx-template-row .nx-template-title");

test("the browser finds a venue by name, narrows by kind, and chooses in one press", async ({
  app,
  page,
}) => {
  await gotoAuthed(page, app);
  const sheet = await openBrowser(page);
  await expect(sheet.getByRole("heading", { name: "Start from" })).toBeVisible();

  // Everything: XJTU templates, conferences and publishers first; XJTU course report is default.
  await expect(titles(sheet).first()).toHaveText("西交课程报告模板");
  await expect(sheet.getByTestId("template-xjtu-course-report")).toHaveAttribute("aria-pressed", "true");

  // Every word typed, in the title, the venue or the class.
  const find = sheet.getByTestId("template-find");
  await expect(find).toBeFocused();
  await find.fill("elsevier");
  await expect(titles(sheet)).toHaveText(["Elsevier article", "Elsevier CAS article"]);
  await find.fill("ieee journal");
  await expect(titles(sheet)).toHaveText(["IEEE journal article"]);
  await find.fill("nothing like this anywhere");
  await expect(sheet.getByTestId("template-list")).toContainText("Nothing matches.");

  // Escape in the field clears it first, and does not close the sheet.
  await page.keyboard.press("Escape");
  await expect(find).toHaveValue("");
  await expect(sheet.getByTestId("template-browser")).toBeVisible();

  // A kind chip narrows the list to its group.
  await sheet.getByTestId("template-kind-conference").click();
  await expect(sheet.getByTestId("template-kind-conference")).toHaveAttribute("aria-pressed", "true");
  await expect(sheet.getByTestId("template-list").locator("section")).toHaveCount(1);
  await expect(titles(sheet)).toHaveText([
    "NeurIPS",
    "ICML",
    "ICLR",
    "CVPR / ICCV",
    "ACL / EMNLP / NAACL",
    "AAAI",
    "IJCAI",
    "ACM paper",
    "IEEE conference paper",
    "USENIX",
    "Springer LNCS",
  ]);

  // Read in both themes by axe's contrast rule among the rest.  The theme
  // is the writer's stored choice, not the system's, so it is set the way
  // the settings sheet keeps it, and the page reads it again; the browser
  // is opened back to the same state.
  for (const theme of ["dark", "light"] as const) {
    await page.evaluate((chosen) => localStorage.setItem("nexttex.theme", chosen), theme);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.reload();
    await page.getByTestId("project-views").waitFor();
    const again = await openBrowser(page);
    await again.getByTestId("template-kind-conference").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const found = await new AxeBuilder({ page }).include('[data-testid="way-form"]').analyze();
    expect(found.violations.map((v) => `${theme} ${v.id}: ${v.nodes.length}`)).toEqual([]);
  }

  // Enter chooses the first match and goes back to the form.
  await find.fill("lncs");
  await page.keyboard.press("Enter");
  await expect(sheet.getByTestId("template-browser")).toHaveCount(0);
  await expect(sheet.getByTestId("template-chosen")).toContainText("Springer LNCS");
  await expect(sheet.getByPlaceholder("What is it called?")).toBeVisible();

  // A press on a row does the same; Back and a second Escape go back
  // without choosing.
  await sheet.getByTestId("template-change").click();
  await sheet.getByTestId("template-thesis").click();
  await expect(sheet.getByTestId("template-chosen")).toContainText("A thesis");
  await sheet.getByTestId("template-change").click();
  await sheet.getByTestId("template-back").click();
  await expect(sheet.getByTestId("template-chosen")).toContainText("A thesis");
  await sheet.getByTestId("template-change").click();
  await page.keyboard.press("Escape");
  await expect(sheet.getByTestId("template-chosen")).toContainText("A thesis");
  await expect(sheet).toBeVisible();
});

base("a venue whose class this TeX lacks installs it, then opens on its document", async ({
  page,
}, info) => {
  const log = join(info.outputPath(), "tlmgr.jsonl");
  const app = await startServer({
    NEXTTEX_TLMGR: join(ROOT, "tests", "fake_tlmgr.py"),
    NEXTTEX_FAKE_TLMGR_LOG: log,
    NEXTTEX_KPSEWHICH: join(ROOT, "tests", "fake_kpsewhich.py"),
    NEXTTEX_FAKE_KPSEWHICH_LACKS: "acmart.cls=acmart",
  });
  try {
    await gotoAuthed(page, app);
    const sheet = await openBrowser(page);
    await baseExpect(sheet.getByTestId("template-acm")).toContainText("Installs acmart");
    await sheet.getByTestId("template-acm").click();

    await baseExpect(sheet.getByTestId("template-chosen")).toContainText("ACM paper");
    await baseExpect(sheet.getByTestId("template-needs")).toContainText("does not have acmart yet");
    await sheet.getByPlaceholder("What is it called?").fill("Graph sparsifiers");
    await sheet.getByRole("button", { name: "Install acmart and create" }).click();

    // It opens on the venue's own document, and the stand-in saw the one
    // install.
    await baseExpect(page.locator(".cm-content")).toContainText("acmart", { timeout: 30_000 });
    const calls = readFileSync(log, "utf-8").trim().split("\n").map((line) => JSON.parse(line));
    baseExpect(calls).toEqual([["install", "acmart"]]);

    // Asked again after the install, the TeX has it.
    const listed = await (await fetch(`${app.base}/api/templates`, {
      headers: { "x-nexttex-token": app.token },
    })).json();
    const acm = listed.templates.find((t: { name: string }) => t.name === "acm");
    baseExpect(acm.missing).toEqual([]);
  } finally {
    await app.stop();
  }
});

base("the empty page's template installs what this TeX lacks for it", async ({ page }, info) => {
  // It loaded the template alone, so on a fresh TinyTeX the article's
  // first build stopped on parskip and the Build drawer offered the
  // packages one at a time.
  const log = join(info.outputPath(), "tlmgr.jsonl");
  const app = await startServer({
    NEXTTEX_TLMGR: join(ROOT, "tests", "fake_tlmgr.py"),
    NEXTTEX_FAKE_TLMGR_LOG: log,
    NEXTTEX_KPSEWHICH: join(ROOT, "tests", "fake_kpsewhich.py"),
    NEXTTEX_FAKE_KPSEWHICH_LACKS: "parskip.sty=parskip,microtype.sty=microtype",
  });
  try {
    const project = await seedProject(app, `empty-${Date.now()}`);
    await fetch(`${app.base}/api/projects/${project.id}/file`, {
      method: "PUT",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({
        path: "main.tex",
        text: "\\documentclass{article}\n\\begin{document}\n\\end{document}\n",
        compile: false, create: true,
      }),
    });
    await gotoAuthed(page, app);
    await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
    await page.getByRole("button", { name: "Load a basic document" }).click({ timeout: 45_000 });
    await baseExpect(page.locator(".cm-content")).toContainText("\\documentclass", {
      timeout: 30_000,
    });
    await baseExpect.poll(() => {
      try {
        return readFileSync(log, "utf-8").trim().split("\n").map((line) => JSON.parse(line));
      } catch {
        return [];
      }
    }, { timeout: 30_000 }).toEqual([["install", "parskip", "microtype"]]);
  } finally {
    await app.stop();
  }
});

base("a project whose main file is empty opens, and the page says why it is blank", async ({ page }) => {
  // The compile route answered such a project 500, and the page was left on
  // "NextTex is not answering" over a chunk it could not load.
  const app = await startServer({});
  try {
    const project = await seedProject(app, `bare-${Date.now()}`);
    await fetch(`${app.base}/api/projects/${project.id}/file`, {
      method: "PUT",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({ path: "main.tex", text: "", compile: false, create: true }),
    });
    await gotoAuthed(page, app);
    await page.getByText(project.root.split("/").pop()!, { exact: false }).first().click();
    await baseExpect(page.locator(".cm-editor")).toBeVisible({ timeout: 30_000 });
    await baseExpect(page.getByTestId("interface-failed")).toHaveCount(0);
    // An empty file is not a document pdflatex can finish, so the page says
    // the build stopped and the Build drawer says why, or, with nothing on
    // the strip, offers to start one.
    await baseExpect(page.getByText(
      /The build stopped before a page was made|No document to preview/,
    )).toBeVisible({ timeout: 30_000 });
  } finally {
    await app.stop();
  }
});
