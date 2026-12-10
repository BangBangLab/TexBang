import type { Page } from "@playwright/test";
import { test, expect } from "../fixtures";
import { zip } from "../zip";

/** The project creation and import forms shared across New project,
 *  Upload a zip, and Bring one from elsewhere. Every Browse button opens
 *  the OS-native .zip file picker so all users (admins and members alike)
 *  upload archives into server-managed folders without exposing host paths.
 */

type Way = "create" | "add" | "bring";
const WAY_ITEMS: Record<Way, string> = {
  create: "New project",
  add: "Upload a zip",
  bring: "Bring one from elsewhere",
};

async function openWay(page: Page, way: Way) {
  if (way === "create") {
    await page.getByTestId("new-project").click();
  } else {
    await page.getByTestId("ways-open").click();
    await page.getByTestId("ways-menu").getByRole("menuitem", { name: new RegExp(WAY_ITEMS[way]) }).click();
  }
  const sheet = page.getByTestId("way-form");
  await expect(sheet).toBeVisible();
  return sheet;
}

test("no field in the sheet is shorter than the control it says it is", async ({
  app, page,
}) => {
  await page.goto(`${app.base}/?token=${app.token}`);
  await page.getByText("Projects", { exact: false }).first().waitFor();

  const short: string[] = [];
  for (const way of ["create", "add", "bring"] as const) {
    const sheet = await openWay(page, way);
    await page.waitForTimeout(200);
    for (const fault of await sheet.evaluate((root) => {
      const out: { tag: string; place: string; height: number }[] = [];
      const drawn = (s: CSSStyleDeclaration) =>
        s.borderTopWidth !== "0px" ||
        s.boxShadow !== "none" ||
        (s.backgroundColor !== "rgba(0, 0, 0, 0)" && s.backgroundColor !== "transparent");
      for (const el of root.querySelectorAll<HTMLElement>("input, textarea, button, .nx-field")) {
        const box = el.getBoundingClientRect();
        if (box.width === 0 && box.height === 0) continue;
        const style = getComputedStyle(el);
        if (style.display === "none") continue;
        if (el.tagName === "INPUT" && el.closest(".nx-field")) continue;
        if (!drawn(style)) continue;
        if (box.height >= 24) continue;
        out.push({
          tag: el.tagName.toLowerCase(),
          place: (el.getAttribute("placeholder") ?? el.textContent ?? "").trim().slice(0, 40),
          height: Math.round(box.height),
        });
      }
      return out;
    })) {
      short.push(`${way}: ${fault.tag} "${fault.place}" is ${fault.height}px`);
    }
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);
  }
  expect(short, short.join("\n")).toEqual([]);
});

test("the sheet carries each way's own field and copy, and its title", async ({ app, page }) => {
  await page.goto(`${app.base}/?token=${app.token}`);
  await page.getByText("Projects", { exact: false }).first().waitFor();

  let sheet = await openWay(page, "create");
  await expect(sheet.getByRole("heading", { name: "New project" })).toBeVisible();
  await expect(sheet.getByPlaceholder("What is it called?")).toBeFocused();
  await expect(sheet.getByTestId("browse-folder")).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Create project" })).toBeVisible();
  await page.keyboard.press("Escape");

  sheet = await openWay(page, "add");
  await expect(sheet.getByRole("heading", { name: "Upload a zip" })).toBeVisible();
  await expect(sheet.getByTestId("browse-folder")).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Upload zip" })).toBeVisible();
  await page.keyboard.press("Escape");

  sheet = await openWay(page, "bring");
  await expect(sheet.getByTestId("bring-source")).toBeVisible();
  await expect(sheet.getByTestId("browse-folder")).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Bring it" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
});

test("a new project can start as something other than an article", async ({
  app,
  page,
}) => {
  await page.goto(`${app.base}/?token=${app.token}`);
  await page.getByText("Projects", { exact: false }).first().waitFor();
  const sheet = await openWay(page, "create");

  await expect(sheet.getByTestId("template-chosen")).toContainText("An article");
  await sheet.getByTestId("template-change").click();
  await expect(
    sheet.getByTestId("template-list").locator(".nx-template-row .nx-template-title").first(),
  ).toHaveText("An article");
  for (const title of ["A report, in chapters", "A talk", "A letter", "A job application", "A reply to reviewers"]) {
    await expect(sheet.getByTestId("template-list")).toContainText(title);
  }

  await sheet.getByTestId("template-beamer").click();
  await expect(sheet.getByTestId("template-chosen")).toContainText("A talk");
  await sheet.getByPlaceholder("What is it called?").fill(`Started As Talk ${Date.now()}`);
  await sheet.getByRole("button", { name: "Create project" }).click();

  await expect(page.locator(".cm-content")).toContainText("documentclass", {
    timeout: 20_000,
  });
  await expect(page.locator(".cm-content")).toContainText("beamer");
});

test("a job application starts as a resume, with the cover letter and the listing beside it", async ({
  app,
  page,
}) => {
  await page.goto(`${app.base}/?token=${app.token}`);
  await page.getByText("Projects", { exact: false }).first().waitFor();
  const sheet = await openWay(page, "create");
  await sheet.getByTestId("template-change").click();
  await sheet.getByTestId("template-application").click();
  await sheet.getByPlaceholder("What is it called?").fill(`Acme Postdoc ${Date.now()}`);
  await sheet.getByRole("button", { name: "Create project" }).click();

  await expect(page.locator(".cm-content")).toContainText("Your Name", { timeout: 20_000 });
  await expect(page.getByTestId("source-strip").locator('[data-path="resume.tex"]')).toBeVisible();
  await expect(page.getByTestId("preview-strip").locator('[data-path="resume.tex"]')).toBeVisible();
  await expect(page.getByRole("treeitem", { name: /cover-letter\.tex/ })).toBeVisible();
  await expect(page.getByRole("treeitem", { name: /posting\.md/ })).toBeVisible();
  await expect(page.getByRole("treeitem", { name: /main\.tex/ })).toHaveCount(0);
});

test("Browse uploads a zip from New project into a managed project", async ({
  app,
  page,
}) => {
  await page.goto(`${app.base}/?token=${app.token}`);
  await page.getByText("Projects", { exact: false }).first().waitFor();
  const sheet = await openWay(page, "create");

  const archive = zip({
    "draft/main.tex": "\\documentclass{article}\\begin{document}Uploaded via Browse.\\end{document}\n",
  });
  await sheet.getByTestId("bring-zip").setInputFiles({
    name: "browsed-paper.zip",
    mimeType: "application/zip",
    buffer: archive,
  });
  await expect(sheet.getByPlaceholder("What is it called?")).toHaveValue("browsed-paper");
  await sheet.getByRole("button", { name: "Upload zip" }).click();

  await expect(page.locator(".cm-content")).toContainText("Uploaded via Browse.", {
    timeout: 20_000,
  });
});

test("Upload a zip creates and opens a managed project", async ({ app, page }) => {
  await page.goto(`${app.base}/?token=${app.token}`);
  await page.getByText("Projects", { exact: false }).first().waitFor();
  const sheet = await openWay(page, "add");

  const archive = zip({
    "paper/main.tex": "\\documentclass{article}\\begin{document}Uploaded archive.\\end{document}\n",
  });
  await sheet.getByTestId("bring-zip").setInputFiles({
    name: "my-archive.zip",
    mimeType: "application/zip",
    buffer: archive,
  });
  await sheet.getByRole("button", { name: "Upload zip" }).click();

  await expect(page.locator(".cm-content")).toContainText("Uploaded archive.", {
    timeout: 20_000,
  });
});
