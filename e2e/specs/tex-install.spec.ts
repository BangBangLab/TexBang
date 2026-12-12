import { openWorkspace } from "../session";
import { test, expect } from "@playwright/test";
import { readFileSync, existsSync } from "node:fs";
import { join } from "node:path";
import { ROOT, startServer, seedProject } from "../server";
import { openProject } from "../fixtures";
import { watchEvents } from "../events";

/** The drawer's row for a missing package carries a button.
 *
 *  The server is pointed at `tests/fake_tlmgr.py`, which answers the file
 *  search and the install the way tlmgr does and writes every argv it saw
 *  to a log, so the spec can assert what would have been run without a
 *  mirror.  The build is a real pdflatex over a document that asks for a
 *  package nothing has, which is what produces the row.
 */

async function put(
  app: { base: string; token: string }, projectId: string, path: string, text: string,
) {
  await fetch(`${app.base}/api/projects/${projectId}/file`, {
    method: "PUT",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ path, text, compile: false, create: true }),
  });
}

test("a missing package is installed from its row in two presses, and the build follows", async ({
  page,
}, info) => {
  const log = join(info.outputPath(), "tlmgr.jsonl");
  const app = await startServer({
    NEXTTEX_TLMGR: join(ROOT, "tests", "fake_tlmgr.py"),
    NEXTTEX_FAKE_TLMGR_LOG: log,
  });
  try {
    const project = await seedProject(app, `tex-${Date.now()}`);
    await put(
      app, project.id, "main.tex",
      "\\documentclass{article}\n\\usepackage{nothere}\n\\begin{document}\nHello.\n\\end{document}\n",
    );
    await openWorkspace(page, app);
    await page.getByTestId("project-views").waitFor();
    await openProject(page, project.root);
    await expect(page.locator(".cm-editor")).toBeVisible({ timeout: 45_000 });
    const events = await watchEvents(app, project.id);

    // The build fails for want of the file, and the strip opens the drawer.
    await expect(page.getByTestId("status")).toHaveAttribute("data-state", "errors", {
      timeout: 60_000,
    });
    await page.getByTestId("status").click();
    const row = page.getByTestId("diagnostics").getByRole("button", { name: /nothere\.sty/ }).first();
    await row.click();

    // The raw log opens with the engine's own version line, so a build
    // that differs between two machines can be explained from the drawer.
    await page.getByTestId("show-raw-log").first().click();
    await expect(page.getByTestId("diagnostics").locator("pre").last())
      .toContainText(/^(pdfTeX|XeTeX|This is LuaHBTeX)/, { timeout: 15_000 });

    // Start here asked which package provides the file, and carries the
    // button its "What to do" promises, so no row has to be opened for it
    // (13 November 2026, the laptop). The row it is about has none of its
    // own, or there would be two.
    const install = page.getByTestId("build-summary").getByTestId("tex-install");
    await expect(install).toHaveText("Install nothere-pkg", { timeout: 15_000 });
    await expect(page.getByTestId("tex-install")).toHaveCount(1);
    await install.click();
    await expect(install).toHaveText("Yes, install nothere-pkg");
    await expect(page.getByTestId("diagnostics")).toContainText("Downloads nothere-pkg from a CTAN mirror");
    const builds = events.count("compile_start");
    await install.click();
    await expect(page.getByTestId("tex-install-done")).toBeVisible({ timeout: 15_000 });

    // The stand-in saw exactly the search and the install, and a build
    // followed the install.
    const calls = readFileSync(log, "utf-8").trim().split("\n").map((line) => JSON.parse(line));
    expect(calls).toEqual([
      ["search", "--file", "--global", "/nothere.sty"],
      ["install", "nothere-pkg"],
    ]);
    await expect.poll(() => events.count("compile_start"), { timeout: 30_000 })
      .toBeGreaterThan(builds);
    events.stop();

    // A failing install shows the manager's own words under the row.
    await put(
      app, project.id, "main.tex",
      "\\documentclass{article}\n\\usepackage{stale}\n\\begin{document}\nHello.\n\\end{document}\n",
    );
    await fetch(`${app.base}/api/projects/${project.id}/compile`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({ full: true }),
    });
    const stale = page.getByTestId("diagnostics").getByRole("button", { name: /stale\.sty/ }).first();
    await stale.click({ timeout: 30_000 });
    const again = page.getByTestId("tex-install");
    await expect(again).toHaveText("Install stale-pkg", { timeout: 15_000 });
    await again.click();
    await again.click();
    await expect(page.getByTestId("tex-install-error")).toContainText(
      "Remote repository is newer than local", { timeout: 15_000 },
    );
    expect(existsSync(log)).toBe(true);
  } finally {
    await app.stop();
  }
});

test("an install queued behind another project's says it is waiting, then installs", async ({
  page,
}, info) => {
  // Q-020. TeX's packages go in one at a time for the whole computer, and a
  // second project's Install waited up to five minutes saying nothing.
  const app = await startServer({
    NEXTTEX_TLMGR: join(ROOT, "tests", "fake_tlmgr.py"),
    NEXTTEX_FAKE_TLMGR_LOG: join(info.outputPath(), "tlmgr.jsonl"),
    NEXTTEX_FAKE_TLMGR_SLOW: "8",
  });
  try {
    const other = await seedProject(app, `tex-other-${Date.now()}`);
    const project = await seedProject(app, `tex-${Date.now()}`);
    await put(
      app, project.id, "main.tex",
      "\\documentclass{article}\n\\usepackage{nothere}\n\\begin{document}\nHello.\n\\end{document}\n",
    );
    await openWorkspace(page, app);
    await page.getByTestId("project-views").waitFor();
    await openProject(page, project.root);
    await expect(page.getByTestId("status")).toHaveAttribute("data-state", "errors", {
      timeout: 60_000,
    });
    await page.getByTestId("status").click();
    await page.getByTestId("diagnostics").getByRole("button", { name: /nothere\.sty/ }).first().click();
    const install = page.getByTestId("tex-install");
    await expect(install).toHaveText("Install nothere-pkg", { timeout: 15_000 });
    await install.click();

    // The other project's install starts first and holds the lock.
    const first = fetch(`${app.base}/api/projects/${other.id}/tex/install`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({ package: "slow-pkg" }),
    });
    await expect.poll(async () => {
      const now = await fetch(`${app.base}/api/tex/installing`, {
        headers: { "x-nexttex-token": app.token },
      });
      return (await now.json()).package;
    }, { timeout: 10_000 }).toBe("slow-pkg");

    await install.click();
    await expect(install).toHaveText("Waiting to install nothere-pkg", { timeout: 5_000 });
    await expect(page.getByTestId("tex-install-waiting")).toHaveText(
      "Another project on this computer is installing a package. This one starts when that finishes.",
    );
    await first;
    await expect(page.getByTestId("tex-install-done")).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId("tex-install-waiting")).toHaveCount(0);
  } finally {
    await app.stop();
  }
});

test("a tlmgr that must update itself first still installs from the row", async ({
  page,
}, info) => {
  // TinyTeX's tlmgr lags its repository and refuses every install until
  // `tlmgr update --self` has run; the button runs it and tries again.
  const log = join(info.outputPath(), "tlmgr.jsonl");
  const app = await startServer({
    NEXTTEX_TLMGR: join(ROOT, "tests", "fake_tlmgr.py"),
    NEXTTEX_FAKE_TLMGR_LOG: log,
  });
  try {
    const project = await seedProject(app, `tex-self-${Date.now()}`);
    await put(
      app, project.id, "main.tex",
      "\\documentclass{article}\n\\usepackage{selfupdate}\n\\begin{document}\nHello.\n\\end{document}\n",
    );
    await openWorkspace(page, app);
    await page.getByTestId("project-views").waitFor();
    await openProject(page, project.root);
    await expect(page.getByTestId("status")).toHaveAttribute("data-state", "errors", {
      timeout: 60_000,
    });
    await page.getByTestId("status").click();
    await page.getByTestId("diagnostics").getByRole("button", { name: /selfupdate\.sty/ })
      .first().click();
    const install = page.getByTestId("tex-install");
    await expect(install).toHaveText("Install selfupdate-pkg", { timeout: 15_000 });
    await install.click();
    await install.click();
    await expect(page.getByTestId("tex-install-done")).toBeVisible({ timeout: 15_000 });
    const calls = readFileSync(log, "utf-8").trim().split("\n").map((line) => JSON.parse(line));
    expect(calls.slice(1)).toEqual([
      ["install", "selfupdate-pkg"],
      ["update", "--self"],
      ["install", "selfupdate-pkg"],
    ]);
  } finally {
    await app.stop();
  }
});
