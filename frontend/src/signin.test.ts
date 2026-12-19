import { describe, expect, it } from "vitest";

import { loginRefusal, signInLink } from "./signin";

describe("guided login links", () => {
  it.each([
    ["codex", "https://auth.openai.com/codex/device"],
    ["claude", "https://claude.ai/oauth/authorize?client_id=x&state=abc%2B123"],
    ["claude", "https://console.anthropic.com/oauth/authorize?state=abc"],
    ["claude", "https://platform.claude.com/oauth/authorize?state=abc"],
    ["agy", "https://accounts.google.com/o/oauth2/v2/auth?client_id=test"],
  ])("keeps the complete %s authorization URL %s", (provider, href) => {
    expect(signInLink(provider, href)?.href).toBe(href);
  });

  it.each([
    "http://claude.ai/oauth/authorize",
    "https://claude.ai@example.org/oauth/authorize",
    "https://alice@claude.ai/oauth/authorize",
    "https://claude.ai.example.org/oauth/authorize",
    "https://claude.ai:8443/oauth/authorize",
    "https://claude.ai/redirect?next=example.org",
    "https://accounts.google.com/o/oauth2/v2/auth",
    "https://claude.ai/oauth/authorize?state=a\nb",
    "javascript:alert(1)",
    null,
  ])("rejects a mismatched or unsafe Claude destination %s", (value) => {
    expect(signInLink("claude", value)).toBeNull();
  });
});

describe("a sign-in the server would not start", () => {
  it("is a refusal even though the request succeeded", () => {
    // The regression, reported from Windows: the pane sat on "Starting..."
    // with nothing else on screen. The server had already explained itself,
    // in a 200 response, and the only code that could have shown the
    // sentence was watching for a thrown error that never came.
    expect(
      loginRefusal({
        ok: false,
        error:
          "Signing in from the browser needs a pseudo-terminal, which " +
          "Windows does not have.",
      }),
    ).toContain("pseudo-terminal");
  });

  it("still says something when the server gives no reason", () => {
    expect(loginRefusal({ ok: false })).toBe("The sign-in could not be started.");
    expect(loginRefusal({ ok: false, error: "" })).toBe(
      "The sign-in could not be started.",
    );
  });

  it("lets a real start through", () => {
    expect(loginRefusal({ ok: true })).toBeNull();
    expect(loginRefusal(undefined)).toBeNull();
    expect(loginRefusal(null)).toBeNull();
  });
});
