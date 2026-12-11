import { test as base, expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import {
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { plot } from "../png";
import { ROOT, startServer, type Instance } from "../server";
import { Recorder, glide } from "./recorder";
import {
  FRAMES,
  PYTHON,
  animate,
  atRest,
  caretToEndOf,
  filmedAt,
  line,
  onPage,
  reveal,
  span,
} from "./tour-kit";

/** Reproducible Playwright filming suite for TexBang's README animations.
 *
 *  Every scene runs against the real TexBang server (SQLite WAL + Yjs CRDT +
 *  bubblewrap sandbox + Git over SSH + multi-harness PTY/WebUI) in the default
 *  Simplified Chinese (`zh-CN`) flat 2.5D interface and writes animated WebP
 *  assets directly into `docs/tour/`:
 *
 *      cd e2e && node_modules/.bin/playwright test --config shots.config.ts shots/texbang-tour.spec.ts
 */

const DEMO_HARNESS = join(ROOT, "e2e", "shots", "demo-harness.py");

const ABSTRACT = [
  "  Molecules that absorb light often return to the ground state through a",
  "  conical intersection, a point where two electronic states meet.",
];

const gitAuthorEnv = {
  ...process.env,
  GIT_AUTHOR_NAME: "Lin Zhixing",
  GIT_AUTHOR_EMAIL: "lin@lab.example",
  GIT_COMMITTER_NAME: "Lin Zhixing",
  GIT_COMMITTER_EMAIL: "lin@lab.example",
};

const test = base;
test.use(filmedAt(Number(process.env.NEXTTEX_SHOT_DPR ?? 2)));
test.setTimeout(240_000);

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

function makeTempHome(): string {
  const home = mkdtempSync(join(tmpdir(), "texbang-tour-"));
  mkdirSync(join(home, "papers"), { recursive: true });
  const tiny = join(process.env.HOME ?? "", ".TinyTeX");
  if (process.env.HOME && existsSync(tiny)) {
    symlinkSync(tiny, join(home, ".TinyTeX"));
  }
  return home;
}

function preparePaper(home: string, slug = "nonadiabatic-dynamics-review"): string {
  const root = join(home, "papers", slug);
  cpSync(join(ROOT, "nexttex", "templates", "basic"), root, {
    recursive: true,
    filter: (from) => !from.endsWith("template.toml"),
  });
  mkdirSync(join(root, "figures"), { recursive: true });
  writeFileSync(join(root, "figures", "decay-fit.png"), plot(1200, 800));
  const tex = join(root, "main.tex");
  let source = readFileSync(tex, "utf8");
  const from = source.indexOf("  % Drawn here so this document compiles");
  const to = source.indexOf("  \\caption{What the reader should notice");
  source =
    source.slice(0, from) +
    "  \\includegraphics[width=0.6\\linewidth]{figures/decay-fit.png}\n" +
    source.slice(to);
  source = source
    .replace("\\title{A Working Title}", "\\title{Nonadiabatic Dynamics Near Conical Intersections}")
    .replace("\\author{Your Name}", "\\author{Zhixing Lin}")
    .replace(
      "  One paragraph saying what the work is, what you did, and what you found.\n  Write it last.",
      ABSTRACT.join("\n"),
    );
  writeFileSync(tex, source);
  writeFileSync(
    join(root, "nexttex.toml"),
    `[project]\nname = "Nonadiabatic Dynamics Review"\nbuild_dir = "build"\n`,
  );
  return root;
}

async function registerProject(app: Instance, root: string): Promise<string> {
  const res = await fetch(`${app.base}/api/projects`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ path: root }),
  });
  if (!res.ok) throw new Error(`registerProject failed: ${res.status}`);
  return (await res.json()).id ?? "";
}

async function setAuthAndPrefs(
  page: Page,
  app: Instance,
  opts: { preset?: string; theme?: "light" | "dark"; locale?: "zh-CN" | "en" } = {},
) {
  const parsed = new URL(app.base);
  await page.context().addCookies([
    {
      name: "nexttex_token",
      value: app.token,
      domain: parsed.hostname,
      path: "/",
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const theme = opts.theme ?? "light";
  const preset = opts.preset ?? (theme === "dark" ? "obsidian-ember" : "tangerine-cloud");
  const locale = opts.locale ?? "zh-CN";
  await page.addInitScript(
    ({ t, p, l }) => {
      window.localStorage.setItem("nexttex.theme", t);
      window.localStorage.setItem("texbang.preset", p);
      window.localStorage.setItem("texbang.locale", l);
      window.localStorage.setItem("texbang.terminal.position", "right");
    },
    { t: theme, p: preset, l: locale },
  );
  await page.setViewportSize({ width: 1440, height: 900 });
}

async function openProjectById(page: Page, projectId: string): Promise<void> {
  const row = page.locator(`[data-project-id="${projectId}"]`).first();
  await row.waitFor({ timeout: 20_000 });
  await row.click();
  await page.locator(".cm-editor").waitFor({ timeout: 25_000 });
}

async function selectHarness(app: Instance, provider: "codex" | "agy" | "claude" | "dsh" | "none") {
  const res = await fetch(`${app.base}/api/agent/selection`, {
    method: "PUT",
    headers: { "content-type": "application/json", "x-nexttex-token": app.token },
    body: JSON.stringify({ provider, authMode: provider === "dsh" ? "api_key" : "account", scope: "personal" }),
  });
  if (!res.ok) throw new Error(`selectHarness(${provider}) failed: ${res.status}`);
}

async function waitClean(page: Page) {
  const status = page.getByTestId("status");
  await expect
    .poll(async () => status.getAttribute("data-state"), { timeout: 60_000 })
    .toMatch(/built|ready|stale/);
  if ((await status.getAttribute("data-state")) === "stale") {
    await page.locator(".cm-content").click().catch(() => undefined);
    await page.keyboard.press("Control+s");
    await expect
      .poll(async () => status.getAttribute("data-state"), { timeout: 60_000 })
      .toMatch(/built|ready/);
  }
  await page.waitForTimeout(700);
}

async function foldAgent(page: Page) {
  if (await page.getByTestId("chat").isVisible().catch(() => false)) {
    const fold = page.getByTestId("chat-header").getByRole("button", { name: /收起此面板|Hide/ }).first();
    if (await fold.isVisible().catch(() => false)) {
      await fold.click();
    } else {
      await page.getByTestId("chat-header").click();
    }
    await expect(page.getByTestId("chat")).toBeHidden({ timeout: 5_000 });
  }
}

async function openWorkbench(
  page: Page,
  app: Instance,
  projectId: string,
  opts: { preset?: string; theme?: "light" | "dark"; keepAgent?: boolean } = {},
) {
  await setAuthAndPrefs(page, app, opts);
  await page.goto(`${app.base}/`);
  await page.getByTestId("project-views").waitFor({ timeout: 20_000 });
  await openProjectById(page, projectId);
  await Recorder.install(page);
  await expect(page.locator(".cm-editor")).toBeVisible({ timeout: 30_000 });
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 60_000 });
  if (!opts.keepAgent) {
    await foldAgent(page);
  }
  await waitClean(page);
}

async function startTourServer(overrides: Record<string, string> = {}): Promise<Instance> {
  return startServer({
    NEXTTEX_CODEX_BINARY: DEMO_HARNESS,
    NEXTTEX_CLAUDE_BINARY: DEMO_HARNESS,
    NEXTTEX_FAKE_CODEX_AUTH: "1",
    NEXTTEX_FAKE_CLAUDE_AUTH: "1",
    NEXTTEX_FAKE_AGY_AUTH: "1",
    ...overrides,
  });
}

// --- 1. Hero: light & dark (2.5D UI + live SyncTeX + sandboxed Agent) --------

for (const theme of ["light", "dark"] as const) {
  test(`1. hero-${theme}`, async ({ page }) => {
    const home = makeTempHome();
    const app = await startTourServer({ HOME: home });
    try {
      const root = preparePaper(home);
      const projectId = await registerProject(app, root);
      await selectHarness(app, "codex");

      await openWorkbench(page, app, projectId, {
        theme,
        preset: theme === "dark" ? "obsidian-ember" : "tangerine-cloud",
        keepAgent: true,
      });
      await expect(page.getByTestId("chat-cli-terminal")).toBeVisible({ timeout: 15_000 });
      await page.waitForTimeout(1000);
      await page.mouse.move(700, 450);

      const rec = new Recorder(page, `hero-${theme}`, FRAMES);
      await rec.start();
      await rec.hold(900);

      await caretToEndOf(page, "conical intersection, a point");
      await rec.focus(
        await span(line(page, "Molecules that absorb"), line(page, "conical intersection, a point")),
        { pad: 70 },
      );
      await rec.hold(550);
      await page.keyboard.type(" We follow the wavepacket through it, femtosecond by femtosecond.", {
        delay: 75,
      });
      await rec.hold(350);

      const abstract = await span(onPage(page, "Abstract"), onPage(page, "Molecules"), onPage(page, "meet."));
      await rec.focus({ ...abstract, height: abstract.height * 1.55 }, { pad: 24, zoom: 3.8, ease: 0.75 });
      await rec.hold(700);
      const status = page.getByTestId("status");
      await rec.quickly(async () => {
        await expect(status).toHaveAttribute("data-state", /compiling|stale/, { timeout: 6_000 }).catch(() => undefined);
        await expect(status).toHaveAttribute("data-state", /built|ready/, { timeout: 45_000 });
      }, 2);
      await expect.poll(async () => onPage(page, "femtosecond").count(), { timeout: 15_000 }).toBeGreaterThan(0);
      await rec.hold(2200);

      rec.wide();
      await rec.hold(800);
      const word = onPage(page, "dollars");
      await glide(page, word, 20);
      await rec.hold(300);
      await word.dblclick();
      await expect(page.locator(".cm-activeLine")).toContainText("dollars", { timeout: 10_000 });
      await rec.focus(page.locator(".cm-activeLine"), { pad: 90 });
      await rec.hold(1500);
      rec.wide();
      await rec.hold(1000);
      await rec.stop();
      animate(`hero-${theme}`, `hero-${theme}.webp`, ["--width", "1160", "--fps", "20", "--quality", "74"]);
    } finally {
      await app.stop();
      rmSync(home, { recursive: true, force: true });
    }
  });
}

// --- 2. Built-in 4 Sandboxed CLI Harnesses + Right/Bottom Dock --------------

test("2. agent-harnesses", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await selectHarness(app, "codex");

    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: true });
    await expect(page.getByTestId("chat-cli-terminal")).toBeVisible({ timeout: 15_000 });
    await page.waitForTimeout(900);
    await page.mouse.move(720, 450);

    const rec = new Recorder(page, "agent-harnesses", FRAMES);
    await rec.start();
    await rec.hold(700);

    // Open AgentSheet to show all 4 harnesses + per-user auth options.
    const agentBtn = page.getByTestId("agent-open");
    await glide(page, agentBtn);
    await agentBtn.click();
    const sheet = page.getByTestId("agent-sheet");
    await expect(sheet).toBeVisible({ timeout: 10_000 });
    await rec.focus(sheet, { pad: 24 });
    await rec.hold(1100);

    // Inspect CodeX API Key / Base URL mode briefly, then Agy, Claude Code, DSH, and back to CodeX Account.
    const codexRadio = sheet.getByTestId("agent-codex");
    await glide(page, codexRadio);
    await codexRadio.click();
    const codexApi = sheet.getByTestId("codex-mode-apikey");
    if (await codexApi.isVisible().catch(() => false)) {
      await glide(page, codexApi);
      await codexApi.click();
      await rec.hold(950);
      const codexAcct = sheet.getByTestId("codex-mode-account");
      if (await codexAcct.isVisible().catch(() => false)) {
        await glide(page, codexAcct);
        await codexAcct.click();
        await rec.hold(550);
      }
    }

    for (const id of ["agy", "claude", "dsh"] as const) {
      const item = sheet.getByTestId(`agent-${id}`);
      await glide(page, item, 12);
      await item.click();
      await rec.hold(650);
    }

    await glide(page, codexRadio, 12);
    await codexRadio.click();
    await rec.hold(450);
    const cancel = sheet.getByTestId("agent-cancel");
    await glide(page, cancel, 12);
    await cancel.click();
    await expect(sheet).toHaveCount(0);

    // Type an instruction directly into the live sandboxed CodeX CLI terminal.
    rec.wide();
    await rec.hold(500);
    const term = page.getByTestId("chat-cli-terminal");
    await rec.focus(term, { pad: 24 });
    await glide(page, term);
    await term.click();
    await rec.hold(350);
    await page.keyboard.type("Add ultrafast wavepacket precision to the abstract.", { delay: 48 });
    await page.keyboard.press("Enter");
    await rec.hold(1400);

    // Pull back to see main.tex & PDF update live from the sandbox edit.
    rec.wide();
    await rec.quickly(async () => {
      await expect(page.locator(".cm-content")).toContainText("sub-10 fs precision", { timeout: 20_000 });
      await expect(page.getByTestId("status")).toHaveAttribute("data-state", /built|ready/, { timeout: 45_000 });
    }, 2);
    await rec.focus(line(page, "sub-10 fs precision"), { pad: 80 });
    await rec.hold(1300);

    // Switch terminal seamlessly from Right dock to VS Code-style Bottom dock without restarting.
    rec.wide();
    const posToggle = page.getByTestId("terminal-position-toggle");
    await glide(page, posToggle);
    await posToggle.click();
    await expect(page.getByTestId("chat-panel")).toHaveAttribute("data-terminal-position", "bottom");
    await rec.hold(1800);
    await rec.stop();
    animate("agent-harnesses", "agent-harnesses.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 3. Context Sync (AGENTS.md / CLAUDE.md / Skills) + DSH Native WebUI -----

test("3. agent-dsh-context", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await selectHarness(app, "codex");

    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: true });
    await expect(page.getByTestId("chat-cli-terminal")).toBeVisible({ timeout: 15_000 });
    await page.waitForTimeout(700);
    await page.mouse.move(720, 450);

    const rec = new Recorder(page, "agent-dsh-context", FRAMES);
    await rec.start();
    await rec.hold(600);

    // Open ContextPanel inside the Agent column, save project memory -> auto-creates AGENTS.md & CLAUDE.md.
    const ctxBtn = page.getByTestId("context-open");
    await glide(page, ctxBtn);
    await ctxBtn.click();
    const panel = page.getByTestId("context-panel");
    await expect(panel).toBeVisible({ timeout: 10_000 });
    await rec.focus(page.getByTestId("chat-panel"), { pad: 18 });
    await rec.hold(600);

    const memEdit = page.getByTestId("memory-edit");
    await glide(page, memEdit);
    await memEdit.click();
    const memEditor = page.getByTestId("memory-editor");
    await memEditor.click();
    await memEditor.pressSequentially(
      "- Use SI units and booktabs three-line tables\n- Keep abstract concise (<180 words)",
      { delay: 25 },
    );
    await rec.hold(400);
    const memSave = page.getByTestId("memory-save");
    await glide(page, memSave);
    await memSave.click();
    await expect(page.getByTestId("memory-text")).toContainText("booktabs", { timeout: 10_000 });
    await rec.hold(700);

    // Sync slash commands into .agents/skills/ and .claude/commands/.
    const syncBtn = page.getByTestId("harness-sync-now");
    await glide(page, syncBtn);
    await syncBtn.click();
    await expect(page.getByTestId("context-notice")).toBeVisible({ timeout: 10_000 });
    await rec.hold(900);

    // Open the generated AGENTS.md file in the editor to show unified multi-harness instructions.
    rec.wide();
    const agentsRow = page.locator('[role="tree"] [data-path="AGENTS.md"]');
    await expect(agentsRow).toBeVisible({ timeout: 10_000 });
    await glide(page, agentsRow);
    await agentsRow.click();
    await expect(page.locator(".cm-content")).toContainText("booktabs", { timeout: 10_000 });
    await rec.hold(1300);

    // Switch back to Agent surface and choose DSH -> embedded native DSH WebUI!
    const backBtn = page.getByTestId("reads-back");
    await glide(page, backBtn);
    await backBtn.click();
    await rec.hold(350);

    const agentBtn = page.getByTestId("agent-open");
    await glide(page, agentBtn);
    await agentBtn.click();
    const sheet = page.getByTestId("agent-sheet");
    await expect(sheet).toBeVisible({ timeout: 10_000 });
    const dshRadio = sheet.getByTestId("agent-dsh");
    await glide(page, dshRadio);
    await dshRadio.click();
    const dshKey = sheet.getByTestId("dsh-key");
    if (await dshKey.isVisible({ timeout: 4_000 }).catch(() => false)) {
      await glide(page, dshKey);
      await dshKey.fill("sk-dsh-demo-workspace-key");
      await rec.hold(450);
    }
    const confirm = sheet.getByTestId("agent-confirm");
    await glide(page, confirm);
    await confirm.click();
    await expect(sheet).toHaveCount(0);

    const iframeEl = page.getByTestId("dsh-web-iframe");
    await rec.quickly(async () => {
      await expect(iframeEl).toBeVisible({ timeout: 35_000 });
      const frame = page.frameLocator('[data-testid="dsh-web-iframe"]');
      await expect(frame.locator("#root")).not.toBeEmpty({ timeout: 25_000 });
      const contBtn = frame.getByRole("button", { name: "Continue" });
      try {
        await contBtn.waitFor({ state: "visible", timeout: 12_000 });
        await contBtn.click();
        await expect(contBtn).toBeHidden({ timeout: 8_000 }).catch(() => undefined);
      } catch {
        // Preview notice already dismissed or not shown.
      }
      await page.waitForTimeout(1000);
    }, 4);

    // Switch editor tab back to main.tex so both paper and native DSH WebUI shine side by side.
    const mainRow = page.locator('[role="tree"] [data-path="main.tex"]');
    await glide(page, mainRow);
    await mainRow.click();
    await rec.hold(600);
    await rec.focus(page.getByTestId("chat-panel"), { pad: 24 });
    await rec.hold(1700);
    rec.wide();
    await rec.hold(1400);
    await rec.stop();
    animate("agent-dsh-context", "agent-dsh-context.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 4. External Coding Agents via MCP / REST + Live CRDT Presence -----------

test("4. agent-mcp", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });
    await page.mouse.move(720, 450);

    const rec = new Recorder(page, "agent-mcp", FRAMES);
    await rec.start();
    await rec.hold(600);

    // Open People/Share drawer -> Connect SSH / Coding Agent.
    const peopleBtn = page.getByTestId("bar-people");
    await glide(page, peopleBtn);
    await peopleBtn.click();
    const connectBtn = page.getByTestId("open-agent-connect");
    await expect(connectBtn).toBeVisible({ timeout: 10_000 });
    await glide(page, connectBtn);
    await connectBtn.click();

    const sheet = page.getByTestId("agent-connect-sheet");
    await expect(sheet).toBeVisible({ timeout: 10_000 });
    await rec.focus(sheet, { pad: 24 });
    await rec.hold(500);

    const nameField = sheet.getByTestId("agent-token-name");
    await glide(page, nameField);
    await nameField.fill("Claude Code on gpu01");
    await rec.hold(350);
    const createBtn = sheet.getByTestId("agent-token-create");
    await glide(page, createBtn);
    await createBtn.click();

    const createdBox = sheet.getByTestId("agent-token-created");
    await expect(createdBox).toBeVisible({ timeout: 10_000 });
    const mcpVal = await createdBox.locator("textarea").first().inputValue();
    const tokenMatch = mcpVal.match(/tb_agt_[A-Za-z0-9_-]+/);
    if (!tokenMatch) throw new Error(`Could not extract agent token from: ${mcpVal}`);
    const agentToken = tokenMatch[0];
    await rec.focus(createdBox, { pad: 28 });
    await rec.hold(2200);

    // Close modal back to workbench (People drawer stays open to show live Agent Presence).
    rec.wide();
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);
    await rec.hold(500);

    // External GPU-node agent reports presence and applies a live CRDT edit via REST/MCP!
    await fetch(`${app.base}/api/agent-api/v1/projects/${projectId}/presence`, {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${agentToken}` },
      body: JSON.stringify({ path: "main.tex", line: 24, action: "editing Abstract" }),
    });
    const presenceBox = page.getByTestId("active-agents-section");
    await expect(presenceBox).toBeVisible({ timeout: 10_000 });
    await rec.focus(presenceBox, { pad: 40 });
    await rec.hold(1100);

    rec.wide();
    await rec.hold(350);
    await fetch(`${app.base}/api/agent-api/v1/projects/${projectId}/edit`, {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${agentToken}` },
      body: JSON.stringify({
        path: "main.tex",
        old_text: "conical intersection, a point where two electronic states meet.",
        new_text:
          "conical intersection, a point where two electronic states meet. GPU-node simulations confirm sub-15 fs coherent transfer.",
        why: "Add simulation result from gpu01",
      }),
    });

    await expect(page.locator(".cm-content")).toContainText("sub-15 fs coherent transfer", { timeout: 15_000 });
    await rec.focus(line(page, "sub-15 fs coherent transfer"), { pad: 80 });
    await rec.hold(1400);

    const status = page.getByTestId("status");
    const abstract = await span(onPage(page, "Abstract"), onPage(page, "Molecules"), onPage(page, "meet."));
    await rec.focus({ ...abstract, height: abstract.height * 1.55 }, { pad: 22, zoom: 3.6 });
    await rec.quickly(async () => {
      await expect(status).toHaveAttribute("data-state", /built|ready/, { timeout: 45_000 });
      await expect.poll(async () => onPage(page, "coherent").count(), { timeout: 15_000 }).toBeGreaterThan(0);
    }, 2);
    await rec.hold(1700);
    rec.wide();
    await rec.hold(900);
    await rec.stop();
    animate("agent-mcp", "agent-mcp.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 5. Dual-Mode Isolated SSH: Keys + Visual Guide + Live Git Push ----------

test("5. ssh-workflow", async ({ page }) => {
  const home = makeTempHome();
  const sshPort = await freePort();
  const app = await startTourServer({
    HOME: home,
    TEXBANG_SSH_PORT: String(sshPort),
    TEXBANG_SSH_HOST: "127.0.0.1",
  });
  const keyDir = mkdtempSync(join(tmpdir(), "texbang-ssh-demo-"));
  try {
    const clientKey = join(keyDir, "id_ed25519");
    execFileSync("ssh-keygen", ["-t", "ed25519", "-N", "", "-C", "laptop@lab", "-f", clientKey]);
    const clientPub = readFileSync(`${clientKey}.pub`, "utf8").trim();

    const root = preparePaper(home);
    const projectId = await registerProject(app, root);

    await setAuthAndPrefs(page, app, { theme: "light" });
    await page.goto(`${app.base}/`);
    await page.getByTestId("project-views").waitFor({ timeout: 20_000 });
    await Recorder.install(page);
    await page.mouse.move(720, 380);

    const rec = new Recorder(page, "ssh-workflow", FRAMES);
    await rec.start();
    await rec.hold(650);

    // 1. Open Other ways -> Open SSH folder -> Manage SSH keys & hosts.
    const waysBtn = page.getByTestId("ways-open");
    await glide(page, waysBtn);
    await waysBtn.click();
    const sshItem = page.getByTestId("ways-menu").getByRole("menuitem", { name: /打开 SSH 文件夹/ });
    await glide(page, sshItem);
    await sshItem.click();
    const manageBtn = page.getByTestId("manage-ssh-keys");
    await expect(manageBtn).toBeVisible({ timeout: 10_000 });
    await glide(page, manageBtn);
    await manageBtn.click();

    const keysSheet = page.getByTestId("ssh-keys-sheet");
    await expect(keysSheet).toBeVisible({ timeout: 10_000 });
    await rec.focus(keysSheet, { pad: 24 });
    await rec.hold(500);

    // Generate an isolated campus-server Ed25519 key first.
    const keyNameInput = keysSheet.getByTestId("ssh-key-name");
    await glide(page, keyNameInput);
    await keyNameInput.fill("campus-gpu01");
    const genBtn = keysSheet.getByTestId("ssh-key-generate");
    await glide(page, genBtn);
    await genBtn.click();
    await expect(keysSheet.getByTestId("ssh-key-list")).toContainText("campus-gpu01", { timeout: 10_000 });
    await rec.hold(750);

    // Switch to Local Git push tab and register our laptop public key.
    const gitTab = keysSheet.getByTestId("ssh-tab-git-push");
    await glide(page, gitTab);
    await gitTab.click();
    await expect(keysSheet.getByTestId("ssh-git-push-panel")).toBeVisible();
    await rec.hold(450);

    await keysSheet.getByTestId("client-ssh-key-name").fill("My Laptop");
    await keysSheet.getByTestId("client-ssh-key-pub").fill(clientPub);
    const addClientBtn = keysSheet.getByTestId("client-ssh-key-add");
    await glide(page, addClientBtn);
    await addClientBtn.click();
    await expect(keysSheet.getByTestId("client-ssh-key-list")).toContainText("My Laptop", { timeout: 10_000 });
    await rec.hold(800);

    // 2. Open the 2.5D HTML Visual Guide and switch OS tabs & workflows.
    const guideBtn = keysSheet.getByTestId("open-ssh-guide");
    await glide(page, guideBtn);
    await guideBtn.click();
    const guide = page.getByTestId("ssh-guide-sheet");
    await expect(guide).toBeVisible({ timeout: 10_000 });
    await rec.focus(guide, { pad: 20 });
    await rec.hold(1100);

    for (const osId of ["ssh-guide-os-windows", "ssh-guide-os-macos", "ssh-guide-os-linux"] as const) {
      const btn = guide.getByTestId(osId);
      await glide(page, btn, 10);
      await btn.click();
      await rec.hold(750);
    }
    const remoteMode = guide.getByTestId("ssh-guide-mode-remote");
    await glide(page, remoteMode, 10);
    await remoteMode.click();
    await rec.hold(1100);

    // Close guide + keys sheet and open the project workbench.
    rec.wide();
    await page.keyboard.press("Escape");
    await expect(guide).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(keysSheet).toHaveCount(0);
    await page.keyboard.press("Escape").catch(() => undefined);

    await openProjectById(page, projectId);
    await expect(page.locator(".cm-editor")).toBeVisible({ timeout: 30_000 });
    await foldAgent(page);
    await rec.quickly(() => waitClean(page), 4);

    // 3. Open People/Share drawer showing Git over SSH quick panel, then execute a REAL git push!
    const peopleBtn = page.getByTestId("bar-people");
    await glide(page, peopleBtn);
    await peopleBtn.click();
    const quickPanel = page.getByTestId("git-ssh-quick-panel");
    await expect(quickPanel).toBeVisible({ timeout: 10_000 });
    await rec.focus(quickPanel, { pad: 34 });
    await rec.hold(1200);

    rec.wide();
    const cloneDir = join(keyDir, "laptop-repo");
    const sshCmd = `ssh -i "${clientKey}" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o IdentitiesOnly=yes`;
    const repoUrl = `ssh://texbang@127.0.0.1:${sshPort}/${projectId}.git`;
    execFileSync("git", ["-c", `core.sshCommand=${sshCmd}`, "clone", repoUrl, cloneDir], { env: gitAuthorEnv });
    const localTex = join(cloneDir, "main.tex");
    writeFileSync(
      localTex,
      readFileSync(localTex, "utf8").replace(
        "conical intersection, a point where two electronic states meet.",
        "conical intersection, a point where two electronic states meet. Pushed live from laptop via Git over SSH.",
      ),
    );
    execFileSync("git", ["add", "main.tex"], { cwd: cloneDir, env: gitAuthorEnv });
    execFileSync("git", ["commit", "-m", "Sync draft from laptop over SSH"], { cwd: cloneDir, env: gitAuthorEnv });
    execFileSync("git", ["-c", `core.sshCommand=${sshCmd}`, "push", "origin", "main"], {
      cwd: cloneDir,
      env: gitAuthorEnv,
    });

    await expect(page.locator(".cm-content")).toContainText("Pushed live from laptop via Git over SSH.", {
      timeout: 20_000,
    });
    await rec.focus(line(page, "Pushed live from laptop"), { pad: 80 });
    await rec.hold(1300);

    const status = page.getByTestId("status");
    const abstract = await span(onPage(page, "Abstract"), onPage(page, "Molecules"), onPage(page, "meet."));
    await rec.focus({ ...abstract, height: abstract.height * 1.55 }, { pad: 22, zoom: 3.6 });
    await rec.quickly(async () => {
      await expect(status).toHaveAttribute("data-state", /built|ready/, { timeout: 45_000 });
      await expect.poll(async () => onPage(page, "laptop").count(), { timeout: 15_000 }).toBeGreaterThan(0);
    }, 2);
    await rec.hold(1600);
    rec.wide();
    await rec.hold(900);
    await rec.stop();
    animate("ssh-workflow", "ssh-workflow.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
    rmSync(keyDir, { recursive: true, force: true });
  }
});

// --- 6. 16 Flat 2.5D Themes, Bilingual Toggle, Code Styles & BangTex (Beta) --

test("6. themes-code", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });
    await page.mouse.move(720, 450);

    const rec = new Recorder(page, "themes-code", FRAMES);
    await rec.start();
    await rec.hold(600);

    // Open top-right 16-theme gallery with pure-HTML abstract WebUI thumbnails.
    const switcher = page.getByTestId("theme-switcher");
    await glide(page, switcher);
    await switcher.click();
    const popover = page.getByTestId("theme-popover");
    await expect(popover).toBeVisible({ timeout: 10_000 });
    await rec.focus(popover, { pad: 26 });
    await rec.hold(1100);

    for (const preset of ["celadon-white", "apricot-celadon", "obsidian-ember", "forest-velvet", "tangerine-cloud"]) {
      const card = popover.getByTestId(`theme-card-${preset}`);
      await glide(page, card, 10);
      await card.click();
      await rec.hold(700);
    }
    rec.wide();
    await page.keyboard.press("Escape");
    await expect(popover).toHaveCount(0);
    await rec.hold(450);

    // Instant zh-CN <-> EN language switcher in the top-right corner.
    const langBtn = page.getByTestId("lang-switcher");
    await glide(page, langBtn);
    await langBtn.click();
    await rec.hold(850);
    await langBtn.click();
    await rec.hold(500);

    // Open Settings -> Code display strategy switcher + BangTex (Beta) engine.
    const settingsBtn = page.getByTestId("appearance").first();
    await glide(page, settingsBtn);
    await settingsBtn.click();
    const settings = page.getByTestId("settings-sheet");
    await expect(settings).toBeVisible({ timeout: 10_000 });
    await rec.focus(settings, { pad: 22 });
    await rec.hold(650);

    for (const style of ["mineral-cool", "high-contrast", "classic-moss"]) {
      const btn = settings.getByTestId(`code-style-${style}`);
      if (await btn.isVisible().catch(() => false)) {
        await glide(page, btn, 10);
        await btn.click();
        await rec.hold(600);
      }
    }

    // Switch to Compile group and highlight BangTex (Beta) engine!
    const compileTab = settings.getByTestId("settings-group-compile");
    if (await compileTab.isVisible().catch(() => false)) {
      await glide(page, compileTab);
      await compileTab.click();
      await rec.hold(450);
    }
    const bangtex = settings.getByTestId("engine-bangtex");
    if (await bangtex.isVisible().catch(() => false)) {
      await glide(page, bangtex);
      await bangtex.click();
      await rec.hold(1400);
    }

    rec.wide();
    await settings.getByTestId("settings-close").click();
    await rec.hold(900);
    await rec.stop();
    animate("themes-code", "themes-code.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 7. Starter Templates Browser (XJTU / CCF-A / Publishers, Light & Dark) --

for (const theme of ["light", "dark"] as const) {
  test(`7. templates-${theme}`, async ({ page }) => {
    const home = makeTempHome();
    const app = await startTourServer({ HOME: home });
    try {
      await setAuthAndPrefs(page, app, {
        theme,
        preset: theme === "dark" ? "obsidian-ember" : "tangerine-cloud",
      });
      await page.goto(`${app.base}/`);
      await page.getByTestId("project-views").waitFor({ timeout: 20_000 });
      await Recorder.install(page);
      await page.mouse.move(720, 380);

      const rec = new Recorder(page, `templates-${theme}`, FRAMES);
      await rec.start();
      await rec.hold(550);

      const newBtn = page.getByTestId("new-project");
      await glide(page, newBtn);
      await newBtn.click();
      const changeBtn = page.getByTestId("template-change");
      await expect(changeBtn).toBeVisible({ timeout: 10_000 });
      await rec.focus(page.getByTestId("way-form"), { pad: 24 });
      await rec.hold(850);

      await glide(page, changeBtn);
      await changeBtn.click();
      const browser = page.getByTestId("template-browser");
      await expect(browser).toBeVisible({ timeout: 10_000 });
      await rec.focus(browser, { pad: 24 });
      await rec.hold(1200);

      // Walk through XJTU -> Conference (CCF-A) -> Journal/Publisher chips.
      for (const kind of ["xjtu", "conference", "journal"] as const) {
        const chip = browser.getByTestId(`template-kind-${kind}`);
        if (await chip.isVisible().catch(() => false)) {
          await glide(page, chip, 10);
          await chip.click();
          await rec.hold(1050);
        }
      }

      const neurips = browser.getByTestId("template-neurips");
      if (await neurips.isVisible().catch(() => false)) {
        await glide(page, neurips, 12);
        await neurips.click();
        await rec.hold(1000);
      } else {
        const chip = browser.getByTestId("template-kind-conference");
        if (await chip.isVisible().catch(() => false)) {
          await chip.click();
          await rec.hold(400);
        }
        const acm = browser.getByTestId("template-acm");
        if (await acm.isVisible().catch(() => false)) {
          await glide(page, acm, 12);
          await acm.click();
          await rec.hold(1000);
        }
      }

      rec.wide();
      await rec.hold(750);
      await rec.stop();
      animate(`templates-${theme}`, `templates-${theme}.webp`, ["--width", "920", "--fps", "18", "--quality", "74"]);
    } finally {
      await app.stop();
      rmSync(home, { recursive: true, force: true });
    }
  });
}

// --- 8. Real-Time Multi-User Yjs Collaboration -------------------------------

test("8. together", async ({ page, browser }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await fetch(`${app.base}/api/auth/name`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-nexttex-token": app.token },
      body: JSON.stringify({ display_name: "林知行" }),
    });

    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });

    const otherCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const other = await otherCtx.newPage();
    await setAuthAndPrefs(other, app, { theme: "light" });
    await other.route("**/api/auth", async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      await route.fulfill({ response, json: { ...json, displayName: "陈思远" } });
    });
    await other.goto(`${app.base}/`);
    await other.getByTestId("project-views").waitFor({ timeout: 20_000 });
    await openProjectById(other, projectId);
    await expect(other.locator(".cm-content")).toContainText("documentclass", { timeout: 20_000 });

    await page.mouse.move(700, 450);
    const rec = new Recorder(page, "together", FRAMES);
    await rec.start();
    await rec.hold(750);

    const target = await reveal(other, "the minus signs");
    await target.click();
    await other.keyboard.press("End");
    const caret = page.locator(".cm-ySelectionCaret").first();
    await reveal(page, "Inline maths sits");
    await rec.focus(await span(line(page, "Inline maths sits"), line(page, "the minus signs")), { pad: 95 });
    const typing = other.keyboard.type(" At the crossing the gap closes, and the populations swap.", { delay: 65 });
    await expect(caret).toBeVisible({ timeout: 15_000 });
    await typing;
    await rec.hold(550);

    await caretToEndOf(page, "Section~\\ref{sec:results}");
    await page.keyboard.type(" Two states, one point.", { delay: 65 });
    await rec.hold(750);
    await other.keyboard.press("ArrowUp");
    await rec.hold(1300);

    rec.wide();
    await rec.quickly(
      () => expect.poll(async () => onPage(page, "populations").count(), { timeout: 30_000 }).toBeGreaterThan(0),
      2,
    );
    await rec.focus(await span(onPage(page, "one point"), onPage(page, "populations")), { pad: 80 });
    await rec.hold(1700);
    rec.wide();
    await rec.hold(800);
    await rec.stop();
    await otherCtx.close();
    animate("together", "together.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 9. Plain-Language Diagnostics & Instant Fix -----------------------------

test("9. errors", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });
    await page.mouse.move(700, 450);

    const rec = new Recorder(page, "errors", FRAMES);
    await rec.start();
    await rec.hold(650);

    const maths = line(page, "the energy gap");
    await caretToEndOf(page, "the energy gap");
    await rec.focus(maths, { pad: 80 });
    await rec.hold(450);
    for (let i = 0; i < " between two states.".length; i += 1) await page.keyboard.press("ArrowLeft");
    await rec.hold(250);
    await page.keyboard.press("Backspace");
    await rec.hold(450);

    const status = page.getByTestId("status");
    await rec.quickly(() => expect(status).toHaveAttribute("data-state", "errors", { timeout: 45_000 }));
    await rec.focus(status, { pad: 60 });
    await rec.hold(1100);

    await glide(page, status);
    await status.click();
    const drawer = page.getByTestId("diagnostics");
    await drawer.waitFor();
    const row = drawer.getByRole("button").filter({ hasText: /Missing \$|数学|公式|maths/i }).first();
    await rec.hold(450);
    await glide(page, row);
    await row.click();
    await rec.focus(drawer, { pad: 24 });
    await rec.hold(2200);

    rec.wide();
    await page.locator(".cm-content").focus();
    await page.keyboard.press("Control+z");
    await rec.quickly(() => expect(status).toHaveAttribute("data-state", /built|ready/, { timeout: 45_000 }));
    await rec.focus(status, { pad: 60 });
    await rec.hold(1200);
    rec.wide();
    await rec.hold(800);
    await rec.stop();
    animate("errors", "errors.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 10. Verified Citations (Crossref DOI + \cite{} Completion) --------------

const TULLY = {
  doi: "10.1063/1.459170",
  title: "Molecular dynamics with electronic transitions",
  first: "Tully",
  authors: 1,
  year: "1990",
  journal: "The Journal of Chemical Physics",
  names: ["John C. Tully"],
  abstract:
    "A method is proposed for carrying out molecular dynamics simulations of processes that involve electronic transitions.",
};

test("10. citations", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const projectId = await registerProject(app, root);
    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });

    await page.route("**/library/search?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          source: "crossref",
          results: [
            TULLY,
            {
              doi: "10.1063/1.1471245",
              title: "Nonadiabatic dynamics near conical intersections",
              first: "Worth",
              authors: 2,
              year: "2002",
              journal: "The Journal of Chemical Physics",
              names: ["Graham A. Worth", "Lorenz S. Cederbaum"],
              abstract: "",
            },
          ],
        }),
      }),
    );
    await page.route("**/library/add", async (route) => {
      const bib = join(root, "references.bib");
      writeFileSync(
        bib,
        readFileSync(bib, "utf8") +
          `
@article{Tully1990molecular,
  author  = {Tully, John C.},
  title   = {Molecular dynamics with electronic transitions},
  journal = {The Journal of Chemical Physics},
  volume  = {93},
  number  = {2},
  pages   = {1061--1069},
  year    = {1990},
  doi     = {10.1063/1.459170},
}
`,
      );
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          added: true,
          key: "Tully1990molecular",
          title: TULLY.title,
          author: "Tully",
          year: "1990",
        }),
      });
    });

    await page.mouse.move(700, 450);
    const rec = new Recorder(page, "citations", FRAMES);
    await rec.start();
    await rec.hold(550);

    await glide(page, page.getByTestId("bar-papers"));
    await page.getByTestId("bar-papers").click();
    const panel = page.getByTestId("papers-panel");
    const search = panel.getByTestId("papers-search");
    await search.waitFor();
    const head = (await search.boundingBox())!;
    await rec.focus({ ...head, height: 240 }, { pad: 18 });
    await glide(page, search);
    await search.click();
    await search.pressSequentially("surface hopping electronic transitions", { delay: 42 });
    await search.press("Enter");
    const result = panel.getByTestId("papers-result").first();
    await result.waitFor();
    await rec.hold(1100);
    const add = result.getByTestId("papers-result-add");
    await glide(page, add);
    await add.click();
    await expect(result.getByTestId("papers-result-added")).toContainText("Tully1990molecular");
    await rec.focus(result, { pad: 24, zoom: 3.2 });
    await rec.hold(1300);

    rec.wide();
    await caretToEndOf(page, "conical intersection, a point");
    await page.keyboard.press("ArrowLeft");
    await rec.focus(
      await span(line(page, "Molecules that absorb"), line(page, "conical intersection, a point")),
      { pad: 85 },
    );
    await page.keyboard.type("~", { delay: 80 });
    const status = page.getByTestId("status");
    const built = async () => {
      await expect(status).toHaveAttribute("data-state", /compiling|stale/, { timeout: 15_000 }).catch(() => undefined);
      await expect(status).toHaveAttribute("data-state", /built|ready/, { timeout: 60_000 });
    };
    await rec.quickly(async () => {
      await built();
      await page.waitForTimeout(700);
    });
    await page.keyboard.type("\\cite{Tul", { delay: 80 });
    const list = page.locator(".cm-tooltip-autocomplete");
    await rec.quickly(() => expect(list).toContainText("Tully1990molecular", { timeout: 10_000 }), 3);
    await rec.hold(1000);
    await page.keyboard.press("Enter");
    await rec.hold(1000);

    const abstract = await span(onPage(page, "Abstract"), onPage(page, "Molecules"), onPage(page, "meet"));
    await rec.focus({ ...abstract, height: abstract.height * 1.3 }, { pad: 20, zoom: 3.4, ease: 0.75 });
    await rec.hold(700);
    await rec.quickly(built, 2);
    await expect.poll(async () => onPage(page, "Tully").count(), { timeout: 30_000 }).toBeGreaterThan(0);
    await rec.hold(1600);
    rec.wide(0.6);
    const entry = onPage(page, "Tully");
    await entry.evaluate((el) => el.scrollIntoView({ block: "center", behavior: "smooth" }));
    await rec.hold(800);
    await rec.focus(await span(entry, onPage(page, "1061")), { pad: 24, zoom: 3.4, ease: 0.75 });
    await rec.hold(2000);
    rec.wide();
    await rec.hold(800);
    await rec.stop();
    animate("citations", "citations.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 11. Automatic Version History + Built-in Git Drawer ---------------------

test("11. history-git", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const git = (...args: string[]) => execFileSync("git", args, { cwd: root, env: gitAuthorEnv });
    writeFileSync(join(root, ".gitignore"), "build/\n.nexttex/\n");
    git("init", "-q", "-b", "main");
    git("config", "user.name", "Lin Zhixing");
    git("config", "user.email", "lin@lab.example");
    git("add", "-A");
    git("commit", "-q", "-m", "First draft");
    const tex = join(root, "main.tex");
    writeFileSync(
      tex,
      readFileSync(tex, "utf8").replace(
        "Start here.  A sentence",
        "Ultrafast spectroscopy now resolves these crossings directly.\n\nStart here.  A sentence",
      ),
    );
    const projectId = await registerProject(app, root);
    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });

    // Dismiss one-time GitHub backup banner cleanly before filming.
    await page.getByTestId("bar-git").click();
    const notNow = page.getByRole("button", { name: /暂不|Not now/ });
    try {
      await notNow.waitFor({ state: "visible", timeout: 10_000 });
      await notNow.click();
      await expect(notNow).toBeHidden({ timeout: 5_000 });
    } catch {
      // Banner already dismissed.
    }
    await page.getByTestId("bar-files").click();
    await page.mouse.move(700, 450);

    const rec = new Recorder(page, "history-git", FRAMES);
    await rec.start();
    await rec.hold(650);

    const first = await reveal(page, "Start here.");
    await glide(page, first);
    await first.click({ position: { x: 3, y: 5 } });
    await page.keyboard.press("Home");
    const last = await reveal(page, "Section~\\ref{sec:results}");
    await rec.focus(await span(first, last), { pad: 70 });
    await rec.hold(450);
    await glide(page, last);
    await page.keyboard.down("Shift");
    await last.click();
    await page.keyboard.press("End");
    await page.keyboard.up("Shift");
    await rec.hold(500);
    await page.keyboard.press("Backspace");
    await rec.hold(1100);

    rec.wide();
    await glide(page, page.getByTestId("bar-history"));
    await expect
      .poll(
        async () => {
          if ((await page.getByTestId("drawer").getAttribute("data-drawer")) !== "history") {
            await page.getByTestId("bar-history").click();
          }
          return page.getByTestId("version").count();
        },
        { timeout: 20_000 },
      )
      .toBeGreaterThan(1);
    const before = page.getByTestId("version").last();
    await rec.focus(await span(page.getByTestId("history-header"), before), { pad: 30 });
    await rec.hold(750);
    await glide(page, before);
    await before.click();
    await rec.hold(800);
    const restoreThis = page.getByRole("button", { name: /恢复此版本|Restore this/ }).first();
    await glide(page, restoreThis);
    await restoreThis.click();
    const restore = page.getByRole("button", { name: /^(恢复|Restore)$/ }).first();
    await glide(page, restore);
    await restore.click();
    await rec.quickly(
      () => expect.poll(() => readFileSync(tex, "utf8"), { timeout: 15_000 }).toContain("this~\\cite{knuth1984}, and"),
    );
    await expect(page.getByTestId("viewing-banner")).toHaveCount(0, { timeout: 10_000 });
    await reveal(page, "Start here.");
    await rec.focus(await span(line(page, "Start here."), await reveal(page, "Section~\\ref{sec:results}")), {
      pad: 70,
    });
    await rec.hold(1000);
    rec.wide();
    await rec.hold(900);

    await glide(page, page.getByTestId("bar-git"));
    await page.getByTestId("bar-git").click();
    await expect(page.getByTestId("drawer")).toHaveAttribute("data-drawer", "git");
    const changed = page.getByText(/个文件已更改|file(s)? changed/).first();
    const change = page.getByTestId("git-change").filter({ hasText: "main.tex" }).first();
    try {
      await changed.waitFor({ state: "visible", timeout: 8_000 });
      if (!(await change.isVisible().catch(() => false))) {
        await changed.click();
      }
    } catch {
      // Already expanded.
    }
    await change.waitFor({ timeout: 15_000 });
    await page.mouse.move(700, 450, { steps: 8 });
    await expect(page.getByTestId("drawer-peek")).toHaveCount(0);
    await rec.focus(page.getByTestId("drawer"), { pad: 12 });
    await rec.hold(550);
    await glide(page, change.getByTestId("git-change-toggle"));
    await change.getByTestId("git-change-toggle").click();
    await page.getByTestId("git-patch").first().waitFor();
    await rec.focus(await span(change, page.getByTestId("git-patch").first()), { pad: 36 });
    await rec.hold(1500);
    const message = page.getByPlaceholder(/填写本次改动说明|What changed/);
    rec.wide();
    await glide(page, message);
    await message.click();
    await message.pressSequentially("Open introduction with spectroscopy results", { delay: 36 });
    await rec.hold(300);
    await message.press("Enter");
    await expect(page.getByTestId("git-history").getByTestId("git-commit")).toHaveCount(2, { timeout: 15_000 });
    await rec.focus(page.getByTestId("git-history"), { pad: 40 });
    await rec.hold(1500);
    rec.wide();
    await rec.hold(800);
    await rec.stop();
    animate("history-git", "history-git.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});

// --- 12. Sandboxed Python Figure Scripts (Ctrl-Enter) ------------------------

const DECAY_SCRIPT = `"""The excited state's decay, and the fit to it."""
import matplotlib.pyplot as plt
import numpy as np

from figure import figure, save

t = np.linspace(0, 5, 40)  # ps
rng = np.random.default_rng(7)
signal = np.exp(-t / 1.2) + rng.normal(0, 0.025, t.size)
fit = np.exp(-t / 1.2)

fit_colour = "0.6"

fig, ax = figure(aspect=0.5)
ax.plot(t, signal, "o", color="0.25", markersize=3, label="measured")
ax.plot(t, fit, color=fit_colour, linewidth=2.5, label="fit, 1.2 ps")
ax.set_xlabel("time (ps)")
ax.set_ylabel("signal")
ax.legend(frameon=False)
plt.show()
save(fig, "decay-fit.png")
`;

test("12. script", async ({ page }) => {
  const home = makeTempHome();
  const app = await startTourServer({ HOME: home });
  try {
    const root = preparePaper(home);
    const scripts = join(root, "scripts");
    mkdirSync(scripts, { recursive: true });
    copyFileSync(join(ROOT, "nexttex", "figure_helper.py"), join(scripts, "figure.py"));
    copyFileSync(join(ROOT, "nexttex", "plotstyle.mplstyle"), join(scripts, "plotstyle.mplstyle"));
    writeFileSync(join(scripts, "decay.py"), DECAY_SCRIPT);
    execFileSync(PYTHON, [join(scripts, "decay.py")], {
      cwd: root,
      env: { ...process.env, MPLBACKEND: "Agg", MPLCONFIGDIR: join(root, ".nexttex", "matplotlib") },
    });

    const projectId = await registerProject(app, root);
    await openWorkbench(page, app, projectId, { theme: "light", keepAgent: false });
    await page.getByTestId("status-strip").getByRole("button", { name: /重新编译|Rebuild/ }).click();
    await atRest(page);
    await expect
      .poll(
        async () => {
          const resolved = await page.locator(".nx-text-layer span").filter({ hasText: "Equation (1)" }).count();
          const pending = await page.locator(".nx-text-layer span").filter({ hasText: "??" }).count();
          return resolved > 0 && pending === 0;
        },
        { timeout: 60_000 },
      )
      .toBe(true);
    await page.mouse.move(700, 450);

    const caption = onPage(page, "What the reader should notice");
    const onFigure = async () => {
      await expect(caption).toHaveCount(1, { timeout: 30_000 });
      await caption.evaluate((el) => el.scrollIntoView({ block: "center", behavior: "smooth" }));
      await page.waitForTimeout(700);
      await expect(caption).toBeVisible({ timeout: 15_000 });
      const under = (await caption.boundingBox())!;
      const tall = under.width * 0.5;
      return { x: under.x, y: under.y - tall, width: under.width, height: tall + under.height };
    };
    const before = await onFigure();

    const rec = new Recorder(page, "script", FRAMES);
    await rec.start();
    await rec.hold(500);
    await rec.focus(before, { pad: 16, zoom: 2.8, ease: 0.75 });
    await rec.hold(1600);
    rec.wide();
    await rec.hold(450);

    const folder = page.locator('[role="tree"] [data-path="scripts"]');
    await glide(page, folder);
    if ((await folder.getAttribute("aria-expanded")) !== "true") await folder.click();
    const row = page.locator('[role="tree"] [data-path="scripts/decay.py"]');
    await row.waitFor();
    await glide(page, row);
    await row.click();
    await expect(page.locator(".cm-content")).toContainText("fit_colour", { timeout: 15_000 });
    await rec.hold(450);

    const colour = line(page, 'fit_colour = "0.6"');
    await rec.focus(await span(line(page, "fit = np.exp"), line(page, "ax.plot(t, fit")), { pad: 70 });
    await glide(page, colour);
    await colour.click();
    await page.keyboard.press("End");
    await page.keyboard.press("ArrowLeft");
    for (let i = 0; i < "0.6".length; i += 1) await page.keyboard.press("Shift+ArrowLeft");
    await rec.hold(450);
    await page.keyboard.type("crimson", { delay: 80 });
    await rec.hold(600);

    await page.keyboard.press("Control+Enter");
    const figure = page.getByTestId("script-figure").first();
    await rec.quickly(() => expect(figure).toBeVisible({ timeout: 60_000 }), 3);
    await expect(page.getByTestId("script-outcome")).toHaveText(/运行完成|Ran in/, { timeout: 30_000 });
    await rec.focus(figure, { pad: 16, zoom: 2.8 });
    await rec.hold(1900);

    rec.wide();
    const main = page.locator('[role="tree"] [data-path="main.tex"]');
    await glide(page, main);
    await main.click();
    await rec.focus(await onFigure(), { pad: 16, zoom: 2.8, ease: 0.75 });
    const status = page.getByTestId("status");
    await rec.quickly(() => expect(status).toHaveAttribute("data-state", /built|ready/, { timeout: 60_000 }), 2);
    await rec.hold(2200);
    rec.wide();
    await rec.hold(800);
    await rec.stop();
    animate("script", "script.webp", ["--width", "920", "--fps", "20", "--quality", "74"]);
  } finally {
    await app.stop();
    rmSync(home, { recursive: true, force: true });
  }
});
