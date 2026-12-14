import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { connect, createServer } from "node:net";
import { mkdtempSync, mkdirSync, writeFileSync, cpSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

export const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

/** A port nothing is listening on, taken the way the app itself takes one. */
async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      const port = typeof address === "object" && address ? address.port : 0;
      probe.close(() => resolve(port));
    });
  });
}

/** Whether anything is listening on the port yet.
 *
 *  This is the stage a slow start actually spends its time in: the venv's
 *  python starting, the app importing, the port binding.  Told apart from
 *  the route answering because more time helps one of them and not the
 *  other. */
function connected(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = connect({ port, host: "127.0.0.1" });
    const done = (answer: boolean) => {
      socket.destroy();
      resolve(answer);
    };
    socket.once("connect", () => done(true));
    socket.once("error", () => done(false));
    socket.setTimeout(1000, () => done(false));
  });
}

export type Instance = {
  base: string;
  /** Authenticated admin session cookie token (accepted as cookie or x-nexttex-token). */
  token: string;
  adminEmail: string;
  adminPassword: string;
  projects: string;
  /** The temporary directory holding this instance's state, for a test
   *  that needs to put a file where the server can see it. */
  sandbox: string;
  /** Everything the server has printed so far. */
  output(): string;
  /** Whether the server process is still running.  A server shared by a
   *  worker's tests is asked this before each one, and replaced if not. */
  alive(): boolean;
  stop(): Promise<void>;
};

/** A NextTex of its own: its own port, its own state, its own projects.
 *
 *  Nothing here touches the instance the writer has open -- XDG_DATA_HOME
 *  and XDG_CONFIG_HOME are redirected, and the config file is written
 *  before the server starts so the token is known rather than scraped out
 *  of a log line. */
export async function startServer(
  /** Overrides for the server's environment.  An empty value unsets the
   *  variable, which is how the sign-in spec gets a server that has *not*
   *  been told to pretend somebody is already signed in. */
  overrides: Record<string, string> = {},
  /** Upgrade tests run successive checkouts against one isolated data home. */
  options: { checkout?: string; existingAdmin?: boolean } = {},
): Promise<Instance> {
  const checkout = options.checkout ?? ROOT;
  const sandbox = mkdtempSync(join(tmpdir(), "nexttex-e2e-"));
  const data = join(sandbox, "data");
  const config = join(sandbox, "config");
  const projects = join(sandbox, "projects");
  for (const dir of [data, config, projects]) mkdirSync(dir, { recursive: true });

  const port = await freePort();
  const adminEmail = "admin@lab.example";
  const adminPassword = "LabAdminPass123!";
  const skipBootstrap = overrides.TEXBANG_SKIP_BOOTSTRAP === "1";
  const stateDir = join(
    data,
    overrides.NEXTTEX_INSTANCE ? `nexttex-${overrides.NEXTTEX_INSTANCE}` : "nexttex",
  );
  mkdirSync(stateDir, { recursive: true });
  writeFileSync(
    join(stateDir, "config.json"),
    JSON.stringify({
      port, localhost: true, tailscale: false, model: "",
      provider: "claude", openai_key: "",
    }),
  );

  const env: Record<string, string> = {
    ...(process.env as Record<string, string>),
    OMNITEX_ROOT: sandbox,
    TEXBANG_LOCAL_TEMPLATES_DIR: join(sandbox, "local-templates"),
    XDG_DATA_HOME: data,
    XDG_CONFIG_HOME: config,
    // Deterministic, offline, instant.  The real agent needs an account
    // and answers differently every time.
    NEXTTEX_SCRIPTED_AGENT: "reply",
    // The embedded PTY resolves a separate binary from the scripted agent.
    NEXTTEX_CLAUDE_BINARY: join(ROOT, "e2e", "terminal.py"),
    NEXTTEX_CODEX_BINARY: join(ROOT, "e2e", "terminal.py"),
    NEXTTEX_AGY_BINARY: join(ROOT, "e2e", "terminal.py"),
    NEXTTEX_DSH_BINARY: join(sandbox, "no-dsh"),
    // A word list is never fetched from the network here: a spec plants
    // the files where the server keeps its copy, and anything else finds
    // nothing listening.
    NEXTTEX_DICTIONARY_BASE: "http://127.0.0.1:9/npm",
    NEXTTEX_GITHUB_API: "http://127.0.0.1:9",
    NEXTTEX_FAKE_CLAUDE_AUTH: "1",
    ...overrides,
  };
  for (const [key, value] of Object.entries(overrides)) {
    if (value === "") delete env[key];
  }
  delete env.TEXBANG_SKIP_BOOTSTRAP;
  delete env.NEXTTEX_LIVE;

  const python = join(ROOT, ".venv", "bin", "python");
  if (!skipBootstrap && !options.existingAdmin) {
    const init = spawnSync(
      python,
      [
        join(checkout, "texbang_cli.py"),
        "init-admin",
        "--email",
        adminEmail,
        "--name",
        "Lab Admin",
        "--password",
        adminPassword,
      ],
      { cwd: checkout, env, encoding: "utf-8" },
    );
    if (init.status !== 0) {
      throw new Error(`failed to bootstrap e2e admin:\n${init.stdout}\n${init.stderr}`);
    }
  }

  const child: ChildProcess = spawn(
    python,
    ["-m", "server.run", "--host", "127.0.0.1", "--port", String(port)],
    { cwd: checkout, env, stdio: ["ignore", "pipe", "pipe"], detached: true },
  );
  let log = "";
  child.stdout?.on("data", (chunk) => (log += chunk));
  child.stderr?.on("data", (chunk) => (log += chunk));
  // `exit` rather than `close`: close waits on the stdio streams, and what
  // is wanted here is the moment the process is gone.
  let died = "";
  child.on("exit", (code, signal) => {
    died = signal ? `killed by ${signal}` : `exited with ${code}`;
  });

  const base = `http://127.0.0.1:${port}`;
  // Three stages against one budget, so a failure says which one ran out.
  // This was a single wait on the route, and its whole vocabulary was "the
  // server never answered": a server that died at import, a port already
  // taken and a token the server refused all spent the full thirty seconds
  // and then reported the same sentence, which is why one sighting of a
  // slow start in `tab-strips.spec.ts` could not be acted on. Two workers
  // each boot a real server beside a real LaTeX build, so the slow case is
  // real; it is now told apart from the three that are not slow at all.
  const started = Date.now();
  const deadline = started + 30_000;
  const took: string[] = [];
  let stage = "the process to stay up";
  let refusal = "";
  const mark = (next: string) => {
    took.push(`${stage}: ${Date.now() - started}ms`);
    stage = next;
  };
  const giveUp = (): never => {
    child.kill("SIGKILL");
    const where = died ? `the server ${died}` : `waiting for ${stage}`;
    const passed = took.length ? `\npast: ${took.join(", ")}` : "";
    const said = refusal ? `\nlast answer: ${refusal}` : "";
    throw new Error(
      `the server did not start on ${base}: ${where}${passed}${said}\n${log}`,
    );
  };

  // 1. Alive. A child that is already gone will never bind anything, and
  //    waiting thirty seconds to say so hides the reason, which is in the
  //    log this throws with.
  stage = "the port to be bound";
  for (;;) {
    if (died || Date.now() > deadline) giveUp();
    const bound = await connected(port);
    if (bound) break;
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  mark("the route to answer");

  // 2. Answering & signing in as the bootstrapped admin.
  let token = "";
  for (;;) {
    if (died || Date.now() > deadline) giveUp();
    try {
      if (skipBootstrap) {
        const probe = await fetch(`${base}/api/bootstrap/status`);
        if (probe.ok) break;
        refusal = `${probe.status} ${probe.statusText}`;
      } else {
        const login = await fetch(`${base}/api/login`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ email: adminEmail, password: adminPassword }),
        });
        if (login.ok) {
          const rawCookie = login.headers.get("set-cookie") || "";
          const match = rawCookie.match(/nexttex_token=([^;]+)/);
          if (match) {
            token = match[1];
            break;
          }
          refusal = "login succeeded without nexttex_token cookie";
        } else {
          refusal = `${login.status} ${login.statusText}`;
        }
      }
    } catch {
      /* not up yet */
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  mark("");

  // A run that ends without reaching `stop()` -- an interrupt, a crash in a
  // fixture, a killed terminal -- used to leave the server behind, still
  // listening, for as long as the machine stayed up. Four of them were once
  // found six hours later. `exit` fires for all of those, and may only do
  // synchronous work, which `kill` is.
  /** Signal the whole group, and do not care if it has already gone. */
  const endGroup = (signal: NodeJS.Signals) => {
    if (child.pid === undefined) return;
    try {
      process.kill(-child.pid, signal);
    } catch {
      /* already reaped, or never started */
    }
  };

  /** The builds, which run in a session of their own, so no signal to the
   *  server's group reaches them; every one names this sandbox on its
   *  command line. Synchronous, so the `exit` guard can use it too. */
  const endBuilds = () => {
    if (process.platform === "win32") return;
    spawnSync("pkill", ["-KILL", "-f", sandbox], { stdio: "ignore" });
  };

  const orphanGuard = () => {
    endGroup("SIGKILL");
    endBuilds();
  };
  process.on("exit", orphanGuard);

  return {
    base,
    token,
    adminEmail,
    adminPassword,
    projects,
    sandbox,
    /** Everything the server has printed so far, for a spec that needs to
     *  see a traceback the page never shows. */
    output: () => log,
    alive: () => !died && child.exitCode === null,
    async stop() {
      process.off("exit", orphanGuard);
      endGroup("SIGTERM");
      // Time for the server's own shutdown, which ends every build it is
      // running. It had 400 ms, and a SIGKILL that landed while it was
      // ending a build's tree caught `end_tree` between freezing the
      // engine and signalling it: 1366 latexmk and pdflatex were found on
      // the development machine on 28 September 2026, 830 of them frozen.
      for (let waited = 0; child.exitCode === null && waited < 8000; waited += 100) {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      if (child.exitCode === null) endGroup("SIGKILL");
      endBuilds();

      // Even with the group gone, a build's last write can still be settling,
      // and a recursive delete that races one raises ENOTEMPTY from a
      // directory it has just emptied. Retried rather than trusted once: this
      // is teardown, and failing here fails a test that has already passed.
      for (let attempt = 0; ; attempt += 1) {
        try {
          rmSync(sandbox, { recursive: true, force: true });
          return;
        } catch (problem) {
          if (attempt >= 5) throw problem;
          await new Promise((resolve) => setTimeout(resolve, 100));
        }
      }
    },
  };
}

/** A project on disk, registered and ready to open. */
export async function seedProject(
  instance: Instance,
  name: string,
): Promise<{ id: string; root: string }> {
  const root = join(instance.projects, name);
  cpSync(join(ROOT, "nexttex", "templates", "basic"), root, {
    recursive: true,
    filter: (from) => !from.endsWith("template.toml"),
  });
  mkdirSync(join(root, "figures"), { recursive: true });
  const response = await fetch(`${instance.base}/api/projects`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-nexttex-token": instance.token,
    },
    body: JSON.stringify({ path: root }),
  });
  if (!response.ok) throw new Error(`Could not seed project (${response.status}): ${await response.text()}`);
  const body = await response.json();
  return { id: body.id, root };
}
