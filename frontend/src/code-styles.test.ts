import { describe, expect, it } from "vitest";
import {
  CODE_STYLE_IDS,
  GROUND_CODE_POLICIES,
  codeStyleMetaOf,
  codeStylePolicyOf,
  editorGroundModeOf,
  resolveCodeStyle,
} from "./code-styles";
import { DARK_PRESETS, LIGHT_PRESETS, THEME_PRESETS } from "./themes";

describe("code display strategy policies", () => {
  it("defines a default inside each ground's available strategy group", () => {
    for (const preset of THEME_PRESETS) {
      const policy = codeStylePolicyOf(preset.id, "match");
      expect(policy.available.length).toBeGreaterThanOrEqual(3);
      expect(policy.available).toContain(policy.defaultStyle);
      for (const id of policy.available) {
        expect(CODE_STYLE_IDS).toContain(id);
      }
    }
    const whitePolicy = GROUND_CODE_POLICIES.white;
    expect(whitePolicy.available).toContain(whitePolicy.defaultStyle);
  });

  it("pairs warm-paper themes with academic-ink and cool themes with mineral-cool", () => {
    expect(resolveCodeStyle("auto", "tangerine-cloud", "match")).toBe("classic-moss");
    expect(resolveCodeStyle("auto", "apricot-celadon", "match")).toBe("academic-ink");
    expect(resolveCodeStyle("auto", "celadon-white", "match")).toBe("mineral-cool");
    expect(resolveCodeStyle("auto", "obsidian-ember", "match")).toBe("classic-moss");
    expect(resolveCodeStyle("auto", "plum-nebula", "match")).toBe("mineral-cool");
    expect(resolveCodeStyle("auto", "espresso-gold", "match")).toBe("academic-ink");
  });

  it("falls back to the ground's default when a stored choice is outside its available group", () => {
    // Warm-paper themes exclude mineral-cool to avoid clashing with warm parchment.
    expect(resolveCodeStyle("mineral-cool", "apricot-celadon", "match")).toBe("academic-ink");
    // Explicit choices inside the available group are preserved.
    expect(resolveCodeStyle("high-contrast", "apricot-celadon", "match")).toBe("high-contrast");
    expect(resolveCodeStyle("subtle", "obsidian-ember", "match")).toBe("subtle");
  });

  it("resolves the white editor ground in light polarity even inside a dark shell", () => {
    for (const preset of DARK_PRESETS) {
      expect(editorGroundModeOf(preset.id, "match")).toBe("dark");
      expect(editorGroundModeOf(preset.id, "white")).toBe("light");
      expect(resolveCodeStyle("auto", preset.id, "white")).toBe("classic-moss");
    }
    for (const preset of LIGHT_PRESETS) {
      expect(editorGroundModeOf(preset.id, "match")).toBe("light");
    }
    expect(codeStyleMetaOf("subtle").colourful).toBe(false);
    expect(codeStyleMetaOf("classic-moss").colourful).toBe(true);
  });
});
