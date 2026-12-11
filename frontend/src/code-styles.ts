/** Editor code display strategies and per-theme strategy policies.
 *
 *  Each UI theme preset (and the standalone white editor page) declares:
 *  - its recommended default code colour strategy (`defaultStyle`), tuned for
 *    that ground's luminance and tint;
 *  - its curated `available` strategy group, every member of which is
 *    verified against WCAG 2.1 AA (>= 4.5:1) on that ground in
 *    `contrast.test.ts`.
 *
 *  All actual hex colour tokens live in `styles.css` under
 *  `[data-code-mode="light|dark"][data-code-style="<id>"]` as the single
 *  source of truth. This module holds only typed metadata and pure resolvers.
 */

import { themeModeOf, type ThemeMode, type ThemePresetId } from "./themes";

export type CodeStyleId =
  | "classic-moss"
  | "academic-ink"
  | "mineral-cool"
  | "high-contrast"
  | "subtle";

export type CodeStyleChoice = "auto" | CodeStyleId;

export type EditorGroundId = ThemePresetId | "white";

export type CodeStyleMeta = {
  id: CodeStyleId;
  nameZh: string;
  nameEn: string;
  descZh: string;
  descEn: string;
  /** Whether the strategy applies multi-family syntax colour (false for subtle). */
  colourful: boolean;
};

export type ThemeCodeStylePolicy = {
  defaultStyle: CodeStyleId;
  available: readonly CodeStyleId[];
};

export const CODE_STYLES: readonly CodeStyleMeta[] = [
  {
    id: "classic-moss",
    nameZh: "经典苔藓",
    nameEn: "Classic Moss",
    descZh: "柔和苔藓绿注释与均衡语义配色，亮暗底均耐看清晰",
    descEn: "Soft moss-green comments with balanced semantic hues",
    colourful: true,
  },
  {
    id: "academic-ink",
    nameZh: "学术暖墨",
    nameEn: "Academic Ink",
    descZh: "橄榄苔绿注释配暖调学术色板，适配暖纸与深焙底色",
    descEn: "Olive-moss comments and warm editorial hues for paper grounds",
    colourful: true,
  },
  {
    id: "mineral-cool",
    nameZh: "清冷矿石",
    nameEn: "Mineral Cool",
    descZh: "清润青灰注释配钴蓝海青公式，利落冷静高辨识",
    descEn: "Sage-moss comments with cool cobalt and seafoam accents",
    colourful: true,
  },
  {
    id: "high-contrast",
    nameZh: "鲜明高对比",
    nameEn: "High Contrast",
    descZh: "强化注释、命令与公式反差，适合强光环境与密集排错",
    descEn: "Heightened separation for bright rooms and dense formulas",
    colourful: true,
  },
  {
    id: "subtle",
    nameZh: "柔和单色",
    nameEn: "Subtle",
    descZh: "极简低彩排布，仅保留苔绿注释与柔和公式提示",
    descEn: "Quiet near-monochrome text with moss comments and subtle maths",
    colourful: false,
  },
];

export const CODE_STYLE_IDS: readonly CodeStyleId[] = CODE_STYLES.map((s) => s.id);

const BY_ID = new Map<string, CodeStyleMeta>(CODE_STYLES.map((s) => [s.id, s]));

const WHITE_NEUTRAL_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "classic-moss",
  available: ["classic-moss", "academic-ink", "mineral-cool", "high-contrast", "subtle"],
};

const WHITE_WARM_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "academic-ink",
  available: ["academic-ink", "classic-moss", "high-contrast", "subtle"],
};

const WHITE_COOL_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "mineral-cool",
  available: ["mineral-cool", "classic-moss", "high-contrast", "subtle"],
};

const WARM_PAPER_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "academic-ink",
  available: ["academic-ink", "classic-moss", "high-contrast", "subtle"],
};

const DARK_NEUTRAL_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "classic-moss",
  available: ["classic-moss", "mineral-cool", "academic-ink", "high-contrast", "subtle"],
};

const DARK_COOL_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "mineral-cool",
  available: ["mineral-cool", "classic-moss", "high-contrast", "subtle"],
};

const DARK_WARM_POLICY: ThemeCodeStylePolicy = {
  defaultStyle: "academic-ink",
  available: ["academic-ink", "classic-moss", "high-contrast", "subtle"],
};

/** Per-ground code display policy covering all 16 UI presets plus the white page. */
export const GROUND_CODE_POLICIES: Record<EditorGroundId, ThemeCodeStylePolicy> = {
  // Standalone pure-white editor ground
  white: WHITE_NEUTRAL_POLICY,

  // 8 white-base light themes
  "tangerine-cloud": WHITE_NEUTRAL_POLICY,
  "vermilion-paper": WHITE_NEUTRAL_POLICY,
  "crimson-porcelain": WHITE_NEUTRAL_POLICY,
  "amber-ivory": WHITE_WARM_POLICY,
  "celadon-white": WHITE_COOL_POLICY,
  "graphite-coral": WHITE_NEUTRAL_POLICY,
  "plum-ink-white": WHITE_COOL_POLICY,
  "chestnut-white": WHITE_WARM_POLICY,

  // 4 warm-paper light themes
  "apricot-celadon": WARM_PAPER_POLICY,
  "amber-parchment": WARM_PAPER_POLICY,
  "linen-terracotta": WARM_PAPER_POLICY,
  "oat-latte": WARM_PAPER_POLICY,

  // 4 neutral-charcoal dark themes
  "obsidian-ember": DARK_NEUTRAL_POLICY,
  "forest-velvet": DARK_NEUTRAL_POLICY,
  "plum-nebula": DARK_COOL_POLICY,
  "espresso-gold": DARK_WARM_POLICY,
};

export function isCodeStyleId(value: string | null | undefined): value is CodeStyleId {
  return Boolean(value && BY_ID.has(value));
}

export function isCodeStyleChoice(value: string | null | undefined): value is CodeStyleChoice {
  return value === "auto" || isCodeStyleId(value);
}

export function codeStyleMetaOf(id: CodeStyleId): CodeStyleMeta {
  return BY_ID.get(id) ?? CODE_STYLES[0];
}

export function editorGroundOf(
  preset: ThemePresetId,
  editorTheme: "match" | "white",
): EditorGroundId {
  return editorTheme === "white" ? "white" : preset;
}

export function editorGroundModeOf(
  preset: ThemePresetId,
  editorTheme: "match" | "white",
): ThemeMode {
  return editorTheme === "white" ? "light" : themeModeOf(preset);
}

export function codeStylePolicyOf(
  preset: ThemePresetId,
  editorTheme: "match" | "white",
): ThemeCodeStylePolicy {
  return GROUND_CODE_POLICIES[editorGroundOf(preset, editorTheme)];
}

export function resolveCodeStyle(
  choice: CodeStyleChoice,
  preset: ThemePresetId,
  editorTheme: "match" | "white",
): CodeStyleId {
  const policy = codeStylePolicyOf(preset, editorTheme);
  if (choice === "auto") return policy.defaultStyle;
  return policy.available.includes(choice) ? choice : policy.defaultStyle;
}
