/** The 16 curated TexBang themes (12 light + 4 dark).
 *
 *  Every theme's colour tokens live in `styles.css` as the single source of
 *  truth and are mathematically certified against WCAG 2.1 AA and OKLCh
 *  separation rules in `contrast.test.ts`. This module holds only lightweight
 *  typed metadata and lookup helpers with zero external imports.
 */

export type ThemeMode = "light" | "dark";

export type ThemePresetId =
  | "apricot-celadon"
  | "matcha-oat"
  | "sakura-cream"
  | "lavender-honey"
  | "sunlit-citrus"
  | "rose-sandstone"
  | "mint-sorbet"
  | "coral-peach"
  | "amber-parchment"
  | "wisteria-mist"
  | "jade-porcelain"
  | "berry-macaron"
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

export const DEFAULT_LIGHT_PRESET: ThemePresetId = "apricot-celadon";
export const DEFAULT_DARK_PRESET: ThemePresetId = "obsidian-ember";

export const THEME_PRESETS: readonly ThemeMeta[] = [
  // 12 Light themes (non-blue multi-pastel 2.5D colour-block palettes)
  {
    id: "apricot-celadon",
    mode: "light",
    nameZh: "杏桃青瓷",
    nameEn: "Apricot Celadon",
    tagZh: "默认多浅色",
    tagEn: "Default pastel",
    surround: "#F3E7DD",
  },
  {
    id: "matcha-oat",
    mode: "light",
    nameZh: "抹茶燕麦",
    nameEn: "Matcha Oat",
    tagZh: "森系浅绿",
    tagEn: "Botanical",
    surround: "#E5ECE0",
  },
  {
    id: "sakura-cream",
    mode: "light",
    nameZh: "樱乳绯云",
    nameEn: "Sakura Cream",
    tagZh: "柔粉奶白",
    tagEn: "Blossom",
    surround: "#F4E5EB",
  },
  {
    id: "lavender-honey",
    mode: "light",
    nameZh: "薰衣蜜糖",
    nameEn: "Lavender Honey",
    tagZh: "柔紫蜂蜜",
    tagEn: "Lilac honey",
    surround: "#EAE7F6",
  },
  {
    id: "sunlit-citrus",
    mode: "light",
    nameZh: "向日柑橘",
    nameEn: "Sunlit Citrus",
    tagZh: "明媚浅黄",
    tagEn: "Citrus",
    surround: "#F0E9DA",
  },
  {
    id: "rose-sandstone",
    mode: "light",
    nameZh: "玫瑰砂岩",
    nameEn: "Rose Sandstone",
    tagZh: "陶土暖砂",
    tagEn: "Terracotta",
    surround: "#F6E5E3",
  },
  {
    id: "mint-sorbet",
    mode: "light",
    nameZh: "薄荷雪酪",
    nameEn: "Mint Sorbet",
    tagZh: "清凉薄荷",
    tagEn: "Fresh mint",
    surround: "#DDEEE8",
  },
  {
    id: "coral-peach",
    mode: "light",
    nameZh: "珊瑚白桃",
    nameEn: "Coral Peach",
    tagZh: "活力蜜桃",
    tagEn: "Peach",
    surround: "#F6E5E0",
  },
  {
    id: "amber-parchment",
    mode: "light",
    nameZh: "琥珀羊皮",
    nameEn: "Amber Parchment",
    tagZh: "复古手账",
    tagEn: "Parchment",
    surround: "#F2E8DC",
  },
  {
    id: "wisteria-mist",
    mode: "light",
    nameZh: "紫藤雾露",
    nameEn: "Wisteria Mist",
    tagZh: "优雅浅紫",
    tagEn: "Wisteria",
    surround: "#EEE6F2",
  },
  {
    id: "jade-porcelain",
    mode: "light",
    nameZh: "青釉瓷韵",
    nameEn: "Jade Porcelain",
    tagZh: "东方青瓷",
    tagEn: "Celadon",
    surround: "#DDEDEC",
  },
  {
    id: "berry-macaron",
    mode: "light",
    nameZh: "浆果马卡龙",
    nameEn: "Berry Macaron",
    tagZh: "甜美撞色",
    tagEn: "Macaron",
    surround: "#F1E5EF",
  },
  // 4 Dark themes (high-contrast flat 2.5D colour-block palettes)
  {
    id: "obsidian-ember",
    mode: "dark",
    nameZh: "黑曜余烬",
    nameEn: "Obsidian Ember",
    tagZh: "默认深色",
    tagEn: "Default dark",
    surround: "#1D1512",
  },
  {
    id: "forest-velvet",
    mode: "dark",
    nameZh: "幽林天鹅绒",
    nameEn: "Forest Velvet",
    tagZh: "深邃森绿",
    tagEn: "Deep forest",
    surround: "#101A15",
  },
  {
    id: "plum-nebula",
    mode: "dark",
    nameZh: "绛紫星云",
    nameEn: "Plum Nebula",
    tagZh: "星夜暗紫",
    tagEn: "Plum night",
    surround: "#191520",
  },
  {
    id: "espresso-gold",
    mode: "dark",
    nameZh: "浓缩鎏金",
    nameEn: "Espresso Gold",
    tagZh: "暖咖琥珀",
    tagEn: "Espresso",
    surround: "#1D150F",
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
