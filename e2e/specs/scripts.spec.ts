import { openWorkspace } from "../session";
import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, openFolders, openProject } from "../fixtures";

// A NextTex of its own: this spec changes the agent provider, which the whole install holds, and a
// shared server holds every other test's projects and choices.
test.use({ ownServer: true });

/** Python scripts in the source pane.
 *
 *  The agent draws a figure by writing a script into `scripts/` and running
 *  it, and the README promised the writer could open that script and change
 *  it.  These specs are about the script being a file the editor treats as
 *  its own: it opens, it reads as Python, and the spell checker leaves it
 *  alone.
 */

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");

const HELLO = `# A script the agent might have written.
def greet(name):
    return "hello " + name

print(greet("world"))
`;

async function withScript({ app, project, page }: any, body = HELLO) {
  mkdirSync(join(project.root, "scripts"), { recursive: true });
  writeFileSync(join(project.root, "scripts", "hello.py"), body);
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
  await openProject(page, project.root);
  await openFolders(page, "scripts/hello.py");
  await page.locator('[role="tree"] [data-path="scripts/hello.py"]').click();
  const first = body.split("\n")[0];
  await expect(page.locator(".cm-content")).toContainText(first, { timeout: 15_000 });
}

test("a script opens in the editor and reads as Python", async ({ app, project, page }) => {
  await withScript({ app, project, page });
  // The keyword is a highlighted span of its own, which LaTeX never gave
  // it: as stex, `def` was prose.  A class name from the highlighter is
  // generated, so the assertion is that the token is wrapped at all.
  const keyword = page.locator(".cm-line span", { hasText: /^def$/ }).first();
  await expect(keyword).toBeVisible();
  const comment = page.locator(".cm-line span", { hasText: "A script the agent" }).first();
  await expect(comment).toBeVisible();
  // And it is live, not a read-only fallback: the tab is bound to a
  // shared document, so typing reaches the buffer.
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+End");
  await page.keyboard.type("\nx = 1");
  await expect(page.locator(".cm-content")).toContainText("x = 1");
});

/** Running a script, and reading what it did in the preview pane.
 *
 *  The pane shows a script tab beside the documents: what the run printed,
 *  what it drew, what it wrote, and on a failure the traceback and the two
 *  ways forward.  One run at a time per script; the run is announced to
 *  every window; the tab is this window's own.
 */

test("Run shows what the script printed on a script tab in the preview pane", async ({
  app, project, page,
}) => {
  await withScript({ app, project, page });
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-tab-scripts/hello.py")).toBeVisible();
  await expect(page.getByTestId("script-tab-scripts/hello.py")).toHaveAttribute("aria-current", "true");
  await expect(page.getByTestId("script-stdout")).toContainText("hello world", { timeout: 20_000 });
  await expect(page.getByTestId("script-outcome")).toHaveText(/Ran in/);
  // The page comes back when a chapter comes to the front, and the script
  // tab stays where it is.
  await page.locator('[role="tree"] [data-path="main.tex"]').click();
  await expect(page.getByTestId("preview-tab-main.tex")).toHaveAttribute("aria-current", "true");
  await expect(page.getByTestId("script-tab-scripts/hello.py")).toBeVisible();
  await expect(page.getByTestId("script-pane")).toBeHidden();
  // Clicking the script tab brings the run back; closing it returns to the page.
  await page.getByTestId("script-tab-scripts/hello.py").click();
  await expect(page.getByTestId("script-stdout")).toContainText("hello world");
  // The source tab has a close button of the same name; the strip's is
  // the one the test means.
  await page.getByTestId("preview-strip").getByRole("button", { name: "Close hello.py" }).click();
  await expect(page.getByTestId("script-tab-scripts/hello.py")).toHaveCount(0);
  await expect(page.getByTestId("script-pane")).toHaveCount(0);
});

test("the page keeps its place while the script tab is in front", async ({
  app, project, page,
}) => {
  // Drawn in front of the page rather than instead of it: coming back
  // finds the page where it was, not fetched again and scrolled to the top.
  writeFileSync(
    join(project.root, "main.tex"),
    "\\documentclass{article}\n\\begin{document}\nOne.\\newpage Two.\\newpage Three.\n\\end{document}\n",
  );
  await withScript({ app, project, page });
  await page.locator('[role="tree"] [data-path="main.tex"]').click();
  const scroller = page.getByTestId("page-behind-script").locator(".overflow-auto").first();
  await expect(scroller.locator("canvas").first()).toBeVisible({ timeout: 45_000 });
  // The first layout can run before the pane has its width and fit the
  // page to a guess; the refit that follows keeps the reader's place as a
  // fraction of the page, which moves the offset.  Scroll once the page
  // is fitted to the pane it is actually in.
  await expect
    .poll(() =>
      scroller.evaluate((node) => {
        const sheet = node.querySelector(".nx-page") as HTMLElement | null;
        return sheet ? Math.abs(sheet.offsetWidth - (node.clientWidth - 48)) < 6 : false;
      }),
    )
    .toBe(true);
  await scroller.evaluate((node) => { node.scrollTop = 120; });
  await expect.poll(() => scroller.evaluate((node) => node.scrollTop)).toBe(120);
  await page.locator('[role="tree"] [data-path="scripts/hello.py"]').click();
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-stdout")).toContainText("hello world", { timeout: 20_000 });
  await expect(scroller).toBeHidden();
  await page.locator('[role="tree"] [data-path="main.tex"]').click();
  await expect(scroller).toBeVisible();
  expect(await scroller.evaluate((node) => node.scrollTop)).toBe(120);
});

test("Ctrl-Enter in a script runs it", async ({ app, project, page }) => {
  await withScript({ app, project, page });
  await page.locator(".cm-content").click();
  const lines = await page.locator(".cm-line").count();
  await page.keyboard.press("Control+Enter");
  await expect(page.getByTestId("script-stdout")).toContainText("hello world", { timeout: 20_000 });
  // And only ran it: the editor's own Mod-Enter, a blank line, used to
  // land under the caret with every run.
  expect(await page.locator(".cm-line").count()).toBe(lines);
});

test("a failing run shows the traceback and hands it to the agent on one press", async ({
  app, project, page,
}) => {
  await withScript({ app, project, page }, "x = 1\nraise ValueError('the axis is wrong')\n");
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-outcome")).toHaveText("Exit 1", { timeout: 20_000 });
  await expect(page.getByTestId("script-stderr")).toContainText("ValueError: the axis is wrong");
  await expect(page.getByTestId("script-stderr")).toContainText("line 2");
  // The composer is seeded, never sent: the writer presses Enter on their
  // own message.
  await page.getByTestId("script-ask-agent").click();
  const composer = page.locator("textarea");
  await expect(composer).toHaveValue(/^Fix scripts\/hello\.py\. I ran it from the editor and it failed with exit 1:/);
  await expect(composer).toHaveValue(/ValueError: the axis is wrong/);
  await expect(composer).toHaveValue(/When it runs, say what you changed\.$/);
});

test("a missing package is offered as an install, and only after a second press", async ({
  app, project, page,
}) => {
  await withScript({ app, project, page }, "import seaborn_definitely_absent\n");
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-outcome")).toHaveText("Exit 1", { timeout: 20_000 });
  const install = page.getByTestId("script-install");
  await expect(install).toHaveText("Install seaborn_definitely_absent");
  await install.click();
  // The first press says what it reaches and asks again; nothing has been
  // fetched yet.
  await expect(install).toHaveText("Yes, install seaborn_definitely_absent");
  await expect(page.getByTestId("script-actions")).toContainText("PyPI");
});

test("with no agent, the failure has no agent to go to", async ({ app, project, page }) => {
  await fetch(`${app.base}/api/agent/provider`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ provider: "none" }),
  });
  await withScript({ app, project, page }, "raise SystemExit(2)\n");
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-outcome")).toHaveText("Exit 2", { timeout: 20_000 });
  await expect(page.getByTestId("script-ask-agent")).toHaveCount(0);
});

test("a run can be stopped from the header", async ({ app, project, page }) => {
  await withScript({ app, project, page }, "import time\nprint('started', flush=True)\ntime.sleep(60)\n");
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("stop-script")).toBeVisible();
  await expect(page.getByTestId("script-outcome")).toHaveText("Running");
  await page.getByTestId("stop-script").click();
  await expect(page.getByTestId("script-outcome")).toHaveText("Stopped", { timeout: 10_000 });
  await expect(page.getByTestId("run-script")).toBeVisible();
});

test("Run from the tree's row menu opens the script and runs it", async ({
  app, project, page,
}) => {
  mkdirSync(join(project.root, "scripts"), { recursive: true });
  writeFileSync(join(project.root, "scripts", "hello.py"), HELLO);
  await openWorkspace(page, app);
  await page.getByTestId("project-views").waitFor();
  await openProject(page, project.root);
  await openFolders(page, "scripts/hello.py");
  await page.getByLabel("Actions for hello.py").click();
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.locator(".cm-content")).toContainText("def greet", { timeout: 15_000 });
  await expect(page.getByTestId("script-stdout")).toContainText("hello world", { timeout: 20_000 });
});

test("what a script draws is in the pane", async ({ app, project, page }) => {
  // Needs matplotlib in the server's own interpreter, which the installer
  // provides and a bare checkout may not.  Asked of that interpreter
  // directly, and skipped with a reason rather than failing for the
  // absence of a library the test did not install.
  const probe = spawnSync(
    join(ROOT, ".venv", "bin", "python"), ["-c", "import matplotlib"], { stdio: "ignore" },
  );
  test.skip(probe.status !== 0, "matplotlib is not installed in the server's interpreter");
  await withScript(
    { app, project, page },
    "import matplotlib.pyplot as plt\nplt.plot([1, 2, 3])\nplt.show()\nprint('shown')\n",
  );
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-stdout")).toContainText("shown", { timeout: 60_000 });
  const figure = page.getByTestId("script-figure").first();
  await expect(figure).toBeVisible();
  await expect.poll(async () => figure.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(100);
});

test("what a script prints arrives while it is still running", async ({ app, project, page }) => {
  // A script printing progress for ninety seconds showed nothing until it
  // ended.  The first line is on screen while the sleep is still going,
  // with no flush in the script: the child runs unbuffered.
  await withScript({ app, project, page }, "import time\nprint('one')\ntime.sleep(2)\nprint('two')\n");
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-stdout")).toContainText("one", { timeout: 20_000 });
  await expect(page.getByTestId("script-stdout")).not.toContainText("two");
  await expect(page.getByTestId("script-outcome")).toHaveText("Running");
  await expect(page.getByTestId("script-stdout")).toContainText("two", { timeout: 20_000 });
  await expect(page.getByTestId("script-outcome")).toHaveText(/Ran in/, { timeout: 20_000 });
});

test("the agent can run a script by name, and the pane follows its run", async ({ app, project, page }) => {
  // The pane's Run was the writer's; the agent could only rewrite a script
  // to run it.  The scripted stand-in runs hello.py through the session's
  // runner the way the real tool does, so the tab and the output arrive
  // here as they do for a run from the source pane.
  await withScript({ app, project, page });
  const composer = page.locator("textarea");
  await composer.click();
  await composer.fill("#script:rerun\nDraw it again.");
  await page.getByRole("button", { name: "Send" }).click();
  // The verb is on the transcript's row for the call; the header's working
  // strip says the same words while the turn is still open, and a bare
  // getByText resolves to both when the two overlap.
  await expect(page.locator(".nx-tool-line").getByText("Ran a script")).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByTestId("script-tab-scripts/hello.py")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId("script-stdout")).toContainText("hello world", { timeout: 20_000 });
});

/** Colour for a script.
 *
 *  The Highlighting setting used to reach only the control sequences: a
 *  `.py` stayed near-monochrome whatever it said, on the argument that a
 *  script should read with the prose's weights.  The writer asked for
 *  colour there too.  The five families are reused rather than a second
 *  palette, so what these check is that each kind of token took the family
 *  it maps to, measured on the innermost span, and that with the setting
 *  off nothing did.
 */

const COLOURED = `@decorator
def f(n):
    return "s", 12  # c
`;

const spanColour = (page: import("@playwright/test").Page, text: string) =>
  page.evaluate((wanted) => {
    const all = [...document.querySelectorAll(".cm-content span")];
    const exact = all.filter((el) => el.textContent === wanted && el.children.length === 0);
    const node = exact[exact.length - 1];
    if (!node) return null;
    const style = getComputedStyle(node);
    return { colour: style.color, weight: Number(style.fontWeight) };
  }, text);

/** A family token as the page resolves it, in the `rgb(r, g, b)` form a
 *  computed colour comes back in. */
const familyColour = (page: import("@playwright/test").Page, token: string) =>
  page.evaluate((name) => {
    const hex = getComputedStyle(document.querySelector(".cm-editor")!)
      .getPropertyValue(name).trim();
    const n = parseInt(hex.slice(1), 16);
    return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`;
  }, token);

async function subtleOn(page: import("@playwright/test").Page) {
  await page.getByTestId("appearance").click();
  await page.getByTestId("code-style-subtle").click();
  await page.keyboard.press("Escape");
}

const FAMILIES: [string, string][] = [
  ["def", "--syn-structure"],
  ["f", "--syn-env"],
  ['"s"', "--syn-cite"],
  ["12", "--syn-math"],
  ["@decorator", "--syn-preamble"],
];

test("a script drops to subtle when subtle code style is chosen", async ({ app, project, page }) => {
  await withScript({ app, project, page }, COLOURED);
  const colouredString = (await spanColour(page, '"s"'))?.colour;
  await subtleOn(page);
  const ink = await page.locator(".cm-content").evaluate((el) => getComputedStyle(el).color);
  const keyword = await spanColour(page, "def");
  expect(keyword?.colour).toBe(ink);
  const body = await page.locator(".cm-content").evaluate((el) => Number(getComputedStyle(el).fontWeight));
  expect(keyword?.weight).toBeGreaterThan(body);
  expect((await spanColour(page, '"s"'))?.colour).not.toBe(colouredString);
});

test("colour gives each kind of token its family by default", async ({ app, project, page }) => {
  await withScript({ app, project, page }, COLOURED);
  const seen = new Set<string>();
  for (const [text, token] of FAMILIES) {
    const expected = await familyColour(page, token);
    expect((await spanColour(page, text))?.colour, `${text} is not ${token}`).toBe(expected);
    seen.add(expected);
  }
  expect(seen.size).toBe(5);
});

test("the colours follow the page, on a script as on a chapter", async ({ app, project, page }) => {
  await withScript({ app, project, page }, COLOURED);
  await page.getByTestId("appearance").click();
  await page.getByTestId("theme-dark").click();
  await page.keyboard.press("Escape");
  const before = (await spanColour(page, "def"))!.colour;
  await page.getByTestId("appearance").click();
  await page.getByTestId("settings-group-look").click();
  await page.getByTestId("editor-theme-white").click();
  await page.keyboard.press("Escape");
  expect((await spanColour(page, "def"))!.colour).not.toBe(before);
  for (const [text, token] of FAMILIES) {
    expect((await spanColour(page, text))?.colour, `${text} is not ${token} on the light page`)
      .toBe(await familyColour(page, token));
  }
});

test("a plain subtle script keyword keeps the quiet colour, as a plain command does", async ({ app, project, page }) => {
  await withScript({ app, project, page }, COLOURED);
  await page.getByTestId("appearance").click();
  await page.getByTestId("code-style-subtle").click();
  await page.getByTestId("emphasis-plain").click();
  await page.keyboard.press("Escape");
  const body = await page.locator(".cm-content").evaluate((el) => Number(getComputedStyle(el).fontWeight));
  const keyword = await spanColour(page, "def");
  expect(keyword?.weight).toBe(body);
  expect(keyword?.colour).toBe(await familyColour(page, "--syn-command"));
});

test("a fourth script is not started while three run, and the strip says so", async ({
  app, project, page,
}) => {
  // Q-007's cap: at most three scripts run at once on this computer.
  mkdirSync(join(project.root, "scripts"), { recursive: true });
  for (const n of [1, 2, 3]) {
    writeFileSync(join(project.root, "scripts", `slow${n}.py`), "import time\ntime.sleep(30)\n");
  }
  await withScript({ app, project, page });
  const running = [1, 2, 3].map((n) =>
    fetch(`${app.base}/api/projects/${project.id}/scripts/run`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({ path: `scripts/slow${n}.py` }),
    }).catch(() => undefined),
  );
  await expect.poll(async () => {
    const answers = await Promise.all([1, 2, 3].map((n) =>
      fetch(`${app.base}/api/projects/${project.id}/scripts/last?path=scripts/slow${n}.py`, {
        headers: { "x-nexttex-token": app.token },
      }).then((r) => (r.ok ? r.json() : { running: false }))));
    return answers.filter((a: any) => a.running).length;
  }, { timeout: 20_000 }).toBe(3);

  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-outcome")).toHaveText("Not run: 3 are running", {
    timeout: 10_000,
  });
  for (const n of [1, 2, 3]) {
    await fetch(`${app.base}/api/projects/${project.id}/scripts/stop`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({ path: `scripts/slow${n}.py` }),
    });
  }
  await Promise.all(running);
});

test("a figure whose style sheet is gone is drawn, and the first line says why", async ({
  app, project, page,
}) => {
  // Q-005. The helper and the style sheet are the writer's; deleting the
  // sheet broke every figure script at import with a traceback.
  const helper = spawnSync(join(ROOT, ".venv", "bin", "python"), ["-c", "import matplotlib"]);
  test.skip(helper.status !== 0, "matplotlib is not in the virtual environment");
  const scripts = join(project.root, "scripts");
  mkdirSync(scripts, { recursive: true });
  writeFileSync(join(scripts, "figure.py"), readFileSync(join(ROOT, "nexttex", "figure_helper.py")));
  await withScript({ app, project, page },
    "import figure\nfig, ax = figure.figure()\nax.plot([0, 1], [0, 1])\nprint('Saved', figure.save(fig, 'line'))\n");
  await page.getByTestId("run-script").click();
  await expect(page.getByTestId("script-outcome")).toHaveText(/Ran in/, { timeout: 30_000 });
  await expect(page.getByTestId("script-stderr")).toContainText(
    "scripts/plotstyle.mplstyle is missing, so this figure uses matplotlib's own style.",
  );
  await expect(page.getByTestId("script-stdout")).toContainText("Saved figures/line.pdf");
});
