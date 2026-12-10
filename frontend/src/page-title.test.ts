import { describe, expect, it } from "vitest";

import { pageTitle } from "./page-title";

describe("what the browser tab says", () => {
  it("names the project while it is open, before the app", () => {
    expect(pageTitle("editor", "Thesis", "")).toBe("Thesis · TexBang");
  });

  it("is the app alone on every other screen, even with a project remembered", () => {
    // The store keeps the last project's name while the list shows, so the
    // screen decides, not the name.
    expect(pageTitle("projects", "Thesis", "")).toBe("TexBang");
    expect(pageTitle("offline", "Thesis", "")).toBe("TexBang");
    expect(pageTitle("loading", "", "")).toBe("TexBang");
  });

  it("keeps a named install's name at the end", () => {
    expect(pageTitle("projects", "", "dev")).toBe("TexBang · dev");
    expect(pageTitle("editor", "Thesis", "dev")).toBe("Thesis · TexBang · dev");
  });

  it("does not show a blank name", () => {
    expect(pageTitle("editor", "  ", "")).toBe("TexBang");
  });
});
