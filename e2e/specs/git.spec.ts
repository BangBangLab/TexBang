import { openWorkspace } from "../session";
import { test, expect, openProject } from "../fixtures";
import { startServer } from "../server";
import type { Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { landed } from "../typing";

/** The local half of version control.
 *
 *  R-095. The panel only ever sent commit, push and pull, so a project with
 *  no repository was shown the GitHub wizard and nothing else: making a
 *  repository, which needs no account and no connection, was reachable
 *  only from a terminal. The route has taken `init` the whole time.
 */

/** The git drawer, from the bar: Files is the default. */
async function gitDrawer(tab: Page) {
  const drawer = tab.getByTestId("drawer");
  const showing =
    (await drawer.count()) > 0 && (await drawer.getAttribute("data-drawer")) === "git";
  if (!showing) await tab.getByTestId("bar-git").click();
}

test("a project with no repository can be given one", async ({ tab, project }) => {
  await gitDrawer(tab);
  const card = tab.getByTestId("git-setup");
  await expect(card).toBeVisible({ timeout: 20_000 });
  // The offer is one sentence, leading with the thing that works offline;
  // the network answer is a note under it.
  await expect(card).toContainText("Keep a record of the project as a whole");
  await expect(card).toContainText("Sending a copy to GitHub is a separate step");
  expect(existsSync(join(project.root, ".git"))).toBe(false);

  await tab.getByTestId("git-init").click();

  // The panel stops offering it, because the repository is there.
  await expect(tab.getByTestId("git-init")).toHaveCount(0, { timeout: 20_000 });
  expect(existsSync(join(project.root, ".git"))).toBe(true);
  // And the README's promise: the ignore file comes with it, so a build
  // directory is not the first thing committed.
  expect(existsSync(join(project.root, ".gitignore"))).toBe(true);
});

test("what changed in a file can be read in the panel, not only named", async ({
  tab, app, project,
}) => {
  // R-089. "See what changed" showed a status letter and a path. The
  // chevron beside a row is the agent's edit chip idiom: it opens the
  // patch, and the row itself still opens the file.
  await gitDrawer(tab);
  await tab.getByTestId("git-init").click();
  await expect(tab.getByTestId("git-init")).toHaveCount(0, { timeout: 20_000 });
  // The card then offers GitHub; the panel itself is behind "Not now".
  // Making the repository made the first commit too, so there is already
  // something for an edit to differ from.
  await tab.getByRole("button", { name: "Not now" }).click();

  // An edit, and the patch for it.
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+End");
  await tab.keyboard.type("\nA line that was not there before.");
  await landed(app, project, "A line that was not there before.");
  await expect(tab.getByText(/file(s)? changed/)).toBeVisible({ timeout: 30_000 });
  await tab.getByText(/file(s)? changed/).click();

  const row = tab.getByTestId("git-change").filter({ hasText: "main.tex" });
  await expect(row).toBeVisible();
  await row.getByTestId("git-change-toggle").click();
  const patch = tab.getByTestId("git-patch");
  await expect(patch).toBeVisible({ timeout: 10_000 });
  await expect(patch).toContainText("+A line that was not there before.");
});

/** Every button in a git surface holds its label on one line, at the
 *  narrowest rail there is.  The card had three labels in one row, no wrap
 *  on the row and no `nowrap` on the labels, so each wrapped inside its
 *  own 26px box and the card showed the top half of every word. */
async function fitting(page: import("@playwright/test").Page, within: string) {
  return page.evaluate((selector) => {
    const root = document.querySelector(selector);
    return [...(root?.querySelectorAll("button") ?? [])].map((b) => {
      // The line boxes the label actually occupies, rather than the
      // button's height over its line height: a quiet control in a row
      // with a 26px button is stretched to 26px and is still one line.
      const range = document.createRange();
      range.selectNodeContents(b);
      const tops = new Set(
        [...range.getClientRects()].filter((r) => r.width > 0).map((r) => Math.round(r.top)),
      );
      return {
        text: (b.textContent ?? "").trim(),
        over: b.scrollWidth - b.clientWidth,
        lines: tops.size,
      };
    });
  }, within);
}

test("the card's buttons fit at the narrowest rail", async ({ page, app, project }) => {
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  // The rail at its minimum, before the project opens and reads it back.
  await page.evaluate(
    (id) => {
      localStorage.setItem(`nexttex.widths.${id}`, JSON.stringify({ rail: 180 }));
      // And the git drawer showing, since Files is the drawer a project
      // opens on.
      localStorage.setItem(`nexttex.drawer.${id}`, JSON.stringify({ open: "git" }));
    },
    project.id,
  );
  await openProject(page, project.root);
  const card = page.getByTestId("git-setup");
  await expect(card).toBeVisible({ timeout: 20_000 });

  const check = async (where: string) => {
    const buttons = await fitting(page, where);
    expect(buttons.length, where).toBeGreaterThan(0);
    for (const b of buttons) {
      expect(b.over, `"${b.text}" overflows by ${b.over}px`).toBeLessThanOrEqual(1);
      expect(b.lines, `"${b.text}" wrapped`).toBe(1);
    }
  };
  // No repository: "Keep versions here" over the quiet pair.
  await check('[data-testid="git-setup"]');
  // A repository and no remote: the GitHub card.
  await page.getByTestId("git-init").click();
  await expect(page.getByTestId("git-init")).toHaveCount(0, { timeout: 20_000 });
  await expect(card).toContainText("A copy somewhere that is not this machine");
  await check('[data-testid="git-setup"]');
  // And the wizard behind it.
  await page.getByTestId("git-backup").click();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeVisible();
  await check('[data-testid="git-wizard"]');
});

test("the line left after setting the card aside fits at the narrowest rail too", async ({
  page, app, project,
}) => {
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  await page.evaluate(
    (id) => {
      localStorage.setItem(`nexttex.widths.${id}`, JSON.stringify({ rail: 180 }));
      // And the git drawer showing, since Files is the drawer a project
      // opens on.
      localStorage.setItem(`nexttex.drawer.${id}`, JSON.stringify({ open: "git" }));
    },
    project.id,
  );
  await openProject(page, project.root);
  await expect(page.getByTestId("git-setup")).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Not now" }).click();
  await expect(page.getByTestId("git-init-again")).toBeVisible();
  for (const b of await fitting(page, '[data-testid="git-aside"]')) {
    expect(b.over, `"${b.text}" overflows by ${b.over}px`).toBeLessThanOrEqual(1);
    expect(b.lines, `"${b.text}" wrapped`).toBe(1);
  }
});

test("the git drawer is remembered across a reload, and the offer is the first thing in it", async ({
  tab,
}) => {
  // One drawer at a time now, opened from the bar; the choice is kept per
  // project, so a writer who left the repository showing finds it
  // showing.  A project with no repository opens the drawer on the offer
  // to keep versions.
  await tab.getByTestId("bar-git").click();
  await expect(tab.getByTestId("drawer")).toHaveAttribute("data-drawer", "git");
  await expect(tab.getByTestId("git-setup")).toBeVisible({ timeout: 20_000 });

  await tab.reload();
  await tab.locator(".cm-editor").waitFor({ timeout: 20_000 });
  await expect(tab.getByTestId("drawer")).toHaveAttribute("data-drawer", "git");
  await expect(tab.getByTestId("git-setup")).toBeVisible({ timeout: 20_000 });

  // A second press folds it; the bar stays.
  await tab.getByTestId("bar-git").click();
  await expect(tab.getByTestId("git-setup")).toHaveCount(0);
  await expect(tab.getByTestId("activity-bar")).toBeVisible();
});

test("setting the card aside on a project with no repository leaves a way back", async ({
  tab, project,
}) => {
  // The footer has had a way back to the wizard since "Not now" was found
  // to have no later, but the footer only draws for a project with a
  // repository. On a project without one the panel was simply empty, and
  // init was gone for the life of the project.
  await gitDrawer(tab);
  await expect(tab.getByTestId("git-setup")).toBeVisible({ timeout: 20_000 });
  await tab.getByRole("button", { name: "Not now" }).click();
  await expect(tab.getByTestId("git-setup")).toHaveCount(0);

  await expect(tab.getByTestId("git-init-again")).toBeVisible();
  expect(existsSync(join(project.root, ".git"))).toBe(false);
  await tab.getByTestId("git-init-again").click();
  await expect(tab.getByTestId("git-init-again")).toHaveCount(0, { timeout: 20_000 });
  expect(existsSync(join(project.root, ".git"))).toBe(true);
  // With a repository and no remote, the footer takes over.
  await expect(tab.getByTestId("back-up-again")).toBeVisible();
});

// Both history and blame compare the commit email with Git's current
// identity. Give just this server a writer, independent of the host.
const withAuthor = test.extend({
  app: async ({}, use, info) => {
    const home = info.outputPath("home");
    mkdirSync(home, { recursive: true });
    writeFileSync(join(home, ".gitconfig"), "[user]\n  name = A Writer\n  email = writer@example.invalid\n");
    const app = await startServer({ HOME: home });
    try {
      await use(app);
    } finally {
      await app.stop();
    }
  },
});

withAuthor("History lists the commits and opens one; the line you are on names its commit", async ({
  tab,
}) => {
  // Reading history is not a fifth operation: nothing here writes. The
  // repository is made the way a writer makes it, which commits once.
  await gitDrawer(tab);
  await tab.getByTestId("git-init").click();
  await expect(tab.getByTestId("git-init")).toHaveCount(0, { timeout: 20_000 });
  await tab.getByRole("button", { name: "Not now" }).click();

  const history = tab.getByTestId("git-history");
  await expect(history.getByTestId("git-commit")).toHaveCount(1, { timeout: 20_000 });
  const first = history.getByTestId("git-commit").first();
  await expect(first).toContainText("You");
  await first.locator("button[aria-expanded]").click();
  await expect(first.getByTestId("git-commit-patch")).toContainText("main.tex");

  // The caret on the first line: the commit that made it, by you.
  await tab.locator(".cm-content").click();
  await tab.keyboard.press("Control+Home");
  const here = tab.getByTestId("git-line");
  await expect(here).toContainText("You", { timeout: 10_000 });
  await expect(here).toContainText("main.tex, line 1");

  // A line typed now is nobody's commit yet, before it reaches the disk.
  await tab.keyboard.press("Control+End");
  await tab.keyboard.type("\nA line nobody has committed.");
  await expect(here).toContainText("Not committed yet", { timeout: 10_000 });

  // Committing it moves both: History gains the commit and the line names it.
  await tab.getByPlaceholder("What changed").fill("Add a line");
  await tab.getByPlaceholder("What changed").press("Enter");
  await expect(history.getByTestId("git-commit")).toHaveCount(2, { timeout: 20_000 });
  await expect(history.getByTestId("git-commit").first()).toContainText("Add a line");
  await expect(here).toContainText("Add a line", { timeout: 10_000 });
});

/** Past the GitHub offer a repository with no remote opens with. */
async function pastTheOffer(tab: Page, shown: ReturnType<Page["getByTestId"]>) {
  const notNow = tab.getByRole("button", { name: "Not now" });
  await expect(shown.or(notNow)).toBeVisible({ timeout: 20_000 });
  if (await notNow.isVisible()) await notNow.click();
}

/** git in the project's folder, the way a terminal beside the app runs it. */
function git(root: string, ...args: string[]) {
  return execFileSync("git", args, {
    cwd: root,
    encoding: "utf-8",
    env: {
      ...process.env,
      GIT_AUTHOR_NAME: "t", GIT_AUTHOR_EMAIL: "t@t",
      GIT_COMMITTER_NAME: "t", GIT_COMMITTER_EMAIL: "t@t",
    },
  });
}

test("a merge a terminal left with conflicts is said, and nothing is committed over it", async ({
  tab, project,
}) => {
  // Q-023. The drawer's Commit ran `git add -A`, which marks a conflicted
  // file resolved whatever it holds, and committed the markers. The file in
  // conflict is one the editor does not have open, so the merge is all the
  // terminal's.
  const root = project.root;
  git(root, "init", "-q", "-b", "main");
  // What the app's own init writes: the build is never committed, and a
  // build writing into it must not stand in the way of a checkout.
  writeFileSync(join(root, ".gitignore"), "build/\n");
  writeFileSync(join(root, "notes.tex"), "The first line.\n");
  git(root, "add", "-A");
  git(root, "commit", "-qm", "first");
  git(root, "checkout", "-qb", "other");
  writeFileSync(join(root, "notes.tex"), "Their line.\n");
  git(root, "commit", "-qam", "theirs");
  git(root, "checkout", "-q", "main");
  writeFileSync(join(root, "notes.tex"), "Our line.\n");
  git(root, "commit", "-qam", "ours");
  try { git(root, "merge", "other"); } catch { /* the conflict is the point */ }
  const head = git(root, "rev-parse", "HEAD");

  await gitDrawer(tab);
  const block = tab.getByTestId("git-merging");
  await pastTheOffer(tab, block);
  await expect(block).toBeVisible({ timeout: 20_000 });
  await expect(block).toContainText("A merge is in progress.");
  await expect(block).toContainText("One file still has conflicts: notes.tex.");
  await expect(block).toContainText("Finish the merge in a terminal");
  await expect(tab.getByPlaceholder("What changed")).toHaveCount(0);
  expect(git(root, "rev-parse", "HEAD")).toBe(head);
});

test("a detached head names the commit it is at", async ({ tab, project }) => {
  // Q-024. The status header's "HEAD (no branch)" was shown as a branch.
  const root = project.root;
  git(root, "init", "-q", "-b", "main");
  // What the app's own init writes: the build is never committed, and a
  // build writing into it must not stand in the way of a checkout.
  writeFileSync(join(root, ".gitignore"), "build/\n");
  git(root, "add", "-A");
  git(root, "commit", "-qm", "first");
  git(root, "checkout", "-q", "--detach");
  const short = git(root, "rev-parse", "--short", "HEAD").trim();

  await gitDrawer(tab);
  const where = tab.getByTestId("git-detached");
  await pastTheOffer(tab, where);
  await expect(where).toHaveText(`detached at ${short}`, { timeout: 20_000 });
  await expect(tab.getByTestId("drawer")).not.toContainText("HEAD (no branch)");
});

test("a preview file the project tracks by mistake says so, and leaves on one press", async ({
  tab, project,
}) => {
  // The thesis committed `.nexttex-preview-main.tex`, so its git panel
  // showed it changed after every build.
  const root = project.root;
  const git = (...args: string[]) => execFileSync("git", args, { cwd: root });
  git("init", "-b", "main");
  git("config", "user.email", "test@example.invalid");
  git("config", "user.name", "A Test");
  writeFileSync(join(root, ".nexttex-preview-main.tex"), "stand-in\n");
  git("add", "-A");
  git("add", "-f", ".nexttex-preview-main.tex");
  git("commit", "-m", "first");
  writeFileSync(join(root, ".nexttex-preview-main.tex"), "stand-in, rewritten by a build\n");

  await gitDrawer(tab);
  const row = tab.locator('[data-testid="git-change"][data-path=".nexttex-preview-main.tex"]');
  await pastTheOffer(tab, row);
  await expect(row.getByTestId("git-preview-tracked"))
    .toContainText("NextTex's own preview file, tracked by mistake", { timeout: 20_000 });
  await row.getByTestId("git-untrack").click();
  await expect(row.getByTestId("git-preview-tracked")).toHaveCount(0, { timeout: 20_000 });
  const tracked = execFileSync("git", ["ls-files"], { cwd: root }).toString();
  expect(tracked).not.toContain(".nexttex-preview-main.tex");
  expect(existsSync(join(root, ".nexttex-preview-main.tex"))).toBe(true);
});
