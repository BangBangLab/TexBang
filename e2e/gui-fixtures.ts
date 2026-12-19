import { join } from "node:path";
import { test as base, expect } from "./fixtures";
import { ROOT, startServer } from "./server";

const binary = join(ROOT, "e2e", "gui_harness.py");
export const test = base.extend<{ provider: "codex" | "claude" | "agy" }>({
  provider: ["codex", { option: true }],
  app: async ({ provider }, use) => {
    const app = await startServer({
      NEXTTEX_CODEX_BINARY: binary, NEXTTEX_CLAUDE_BINARY: binary,
      NEXTTEX_AGY_BINARY: binary, NEXTTEX_FAKE_AGY_AUTH: "1",
    });
    try {
      const res = await fetch(app.base + "/api/agent/selection", {
        method: "PUT",
        headers: { "content-type": "application/json", "x-nexttex-token": app.token },
        body: JSON.stringify(provider === "agy"
          ? { provider, authMode: "account" }
          : { provider, authMode: "api_key", apiKey: "sk-offline-test" }),
      });
      expect(res.ok).toBe(true);
      await use(app);
    } finally {
      await app.stop();
    }
  },
});
export { expect };
