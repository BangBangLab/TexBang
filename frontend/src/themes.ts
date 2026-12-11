/** The 16 curated TexBang themes (12 light + 4 dark).
 *
 *  Eight of the light themes use a crisp white base (`#FFFFFF` surfaces with
 *  near-white surrounds and neutral drafting stages), four use gentle warm
 *  paper grounds (including the preserved Apricot Celadon palette), and four
 *  use balanced neutral-graphite dark grounds.
 *
 *  Every theme's colour tokens live in `styles.css` as the single source of
 *  truth and are mathematically certified against WCAG 2.1 AA and OKLCh
 *  separation rules in `contrast.test.ts`. This module holds only lightweight
 *  typed metadata and lookup helpers with zero external imports.
 */

export type ThemeMode = "light" | "dark";

export type ThemePresetId =
  | "tangerine-cloud"
  | "vermilion-paper"
  | "crimson-porcelain"
  | "amber-ivory"
  | "celadon-white"
  | "graphite-coral"
  | "plum-ink-white"
  | "chestnut-white"
  | "apricot-celadon"
  | "amber-parchment"
  | "linen-terracotta"
  | "oat-latte"
  | "obsidian-ember"
  | "forest-velvet"
  | "plum-nebula"
  | "espresso-gold";

export type ThemeMeta = {
  id: ThemePresetId;
  mode: ThemeMode;
  nameZh: string;
  nameEn: string;
  tagZh: string;
  tagEn: string;
  /** Outermost ground (`--surround`) for browser `theme-color` meta sync. */
  surround: string;
};

export const DEFAULT_LIGHT_PRESET: ThemePresetId = "tangerine-cloud";
export const DEFAULT_DARK_PRESET: ThemePresetId = "obsidian-ember";

export const THEME_PRESETS: readonly ThemeMeta[] = [
  // 8 Pure white-base light themes (50% of all 16 themes, crisp flat 2.5D)
  {
    id: "tangerine-cloud",
    mode: "light",
    nameZh: "暖橙云白",
    nameEn: "Tangerine Cloud",
    tagZh: "默认白底",
    tagEn: "Default white",
    surround: "#F7F7F8",
  },
  {
    id: "vermilion-paper",
    mode: "light",
    nameZh: "朱砂素纸",
    nameEn: "Vermilion Paper",
    tagZh: "白底朱砂",
    tagEn: "White vermilion",
    surround: "#F7F7F6",
  },
  {
    id: "crimson-porcelain",
    mode: "light",
    nameZh: "绯红白瓷",
    nameEn: "Crimson Porcelain",
    tagZh: "白底绯红",
    tagEn: "White crimson",
    surround: "#F7F6F7",
  },
  {
    id: "amber-ivory",
    mode: "light",
    nameZh: "琥珀白宣",
    nameEn: "Amber Ivory",
    tagZh: "白底琥珀",
    tagEn: "White amber",
    surround: "#F8F7F4",
  },
  {
    id: "celadon-white",
    mode: "light",
    nameZh: "青瓷素白",
    nameEn: "Celadon White",
    tagZh: "白底青瓷",
    tagEn: "White celadon",
    surround: "#F6F7F7",
  },
  {
    id: "graphite-coral",
    mode: "light",
    nameZh: "墨韵珊瑚",
    nameEn: "Graphite Coral",
    tagZh: "极简纯白",
    tagEn: "Minimal white",
    surround: "#F6F7F8",
  },
  {
    id: "plum-ink-white",
    mode: "light",
    nameZh: "梅墨素白",
    nameEn: "Plum Ink White",
    tagZh: "白底梅墨",
    tagEn: "White plum",
    surround: "#F7F7F8",
  },
  {
    id: "chestnut-white",
    mode: "light",
    nameZh: "栗棕白纸",
    nameEn: "Chestnut White",
    tagZh: "白底焙咖",
    tagEn: "White chestnut",
    surround: "#F8F6F4",
  },
  // 4 Gentle warm-paper light themes (soft cream/apricot/linen, no glare)
  {
    id: "apricot-celadon",
    mode: "light",
    nameZh: "杏桃青瓷",
    nameEn: "Apricot Celadon",
    tagZh: "温柔暖杏",
    tagEn: "Warm apricot",
    surround: "#F3E7DD",
  },
  {
    id: "amber-parchment",
    mode: "light",
    nameZh: "琥珀羊皮",
    nameEn: "Amber Parchment",
    tagZh: "复古暖纸",
    tagEn: "Parchment",
    surround: "#F2E9DC",
  },
  {
    id: "linen-terracotta",
    mode: "light",
    nameZh: "暖砂亚麻",
    nameEn: "Linen Terracotta",
    tagZh: "亚麻陶红",
    tagEn: "Warm linen",
    surround: "#F1ECE6",
  },
  {
    id: "oat-latte",
    mode: "light",
    nameZh: "燕麦奶霜",
    nameEn: "Oat Latte",
    tagZh: "燕麦松青",
    tagEn: "Oat paper",
    surround: "#F2EFE9",
  },
  // 4 Calm achromatic neutral-charcoal dark themes (zero background/ink hue cast)
  {
    id: "obsidian-ember",
    mode: "dark",
    nameZh: "黑曜余烬",
    nameEn: "Obsidian Ember",
    tagZh: "默认深色",
    tagEn: "Default dark",
    surround: "#151515",
  },
  {
    id: "forest-velvet",
    mode: "dark",
    nameZh: "青松炭墨",
    nameEn: "Forest Velvet",
    tagZh: "中性炭黑",
    tagEn: "Pine charcoal",
    surround: "#151515",
  },
  {
    id: "plum-nebula",
    mode: "dark",
    nameZh: "星夜石墨",
    nameEn: "Plum Nebula",
    tagZh: "灰紫点缀",
    tagEn: "Lavender charcoal",
    surround: "#151515",
  },
  {
    id: "espresso-gold",
    mode: "dark",
    nameZh: "深焙鎏金",
    nameEn: "Espresso Gold",
    tagZh: "鎏金点缀",
    tagEn: "Gold charcoal",
    surround: "#151515",
  },
];

export const LIGHT_PRESETS: readonly ThemeMeta[] = THEME_PRESETS.filter(
  (preset) => preset.mode === "light",
);

export const DARK_PRESETS: readonly ThemeMeta[] = THEME_PRESETS.filter(
  (preset) => preset.mode === "dark",
);

const BY_ID = new Map<string, ThemeMeta>(
  THEME_PRESETS.map((preset) => [preset.id, preset]),
);

export function isThemePreset(value: string | null | undefined): value is ThemePresetId {
  return Boolean(value && BY_ID.has(value));
}

export function themeMetaOf(preset: ThemePresetId): ThemeMeta {
  return BY_ID.get(preset) ?? THEME_PRESETS[0];
}

export function themeModeOf(preset: ThemePresetId): ThemeMode {
  return themeMetaOf(preset).mode;
}

export function defaultPresetFor(mode: ThemeMode): ThemePresetId {
  return mode === "dark" ? DEFAULT_DARK_PRESET : DEFAULT_LIGHT_PRESET;
}

export function presetClassOf(preset: ThemePresetId): string {
  return `nx-preset-${preset}`;
}
