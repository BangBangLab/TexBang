/** What the command palette lists besides the actions: every setting the
 *  sheet has as a thing to type, and every file in the project.
 *
 *  A setting is one row per value, "Ground: warm", "Editor size: 15",
 *  "Spelling: on", so choosing one is one press and the row says what it
 *  will do; the row that is the current value is marked.  Built from the
 *  same tables the sheet reads, so a ground added there is here.  Pure,
 *  so a vitest can count them.
 */

import {
  EDITOR_GROUNDS, EDITOR_SIZES, EDITOR_WEIGHTS, SCALES, WEIGHT_NAMES,
  type Appearance, type EditorTheme, type Keymap, type SpellingVariety,
} from "./appearance";
import type { TreeNode } from "./api";
import { pick } from "./i18n";

export type SettingItem = {
  id: string;
  label: string;
  /** Whether the appearance already says this. */
  current: (look: Appearance) => boolean;
  apply: (look: Appearance) => Appearance;
};

const GROUND_NAMES: Record<EditorTheme, string> = {
  match: "follow the theme", white: "white",
};

const GROUND_NAMES_ZH: Record<EditorTheme, string> = {
  match: "跟随主题", white: "纯白",
};

const WEIGHT_NAMES_ZH: Record<number, string> = {
  300: "细体",
  400: "常规",
  500: "较粗",
};

export function settingItems(): SettingItem[] {
  const items: SettingItem[] = [];
  for (const theme of ["light", "dark"] as const) {
    items.push({
      id: `theme:${theme}`,
      label: pick(`主题：${theme === "light" ? "浅色" : "深色"}`, `Theme: ${theme}`),
      current: (look) => look.theme === theme,
      apply: (look) => ({ ...look, theme }),
    });
  }
  for (const ground of EDITOR_GROUNDS) {
    items.push({
      id: `ground:${ground}`,
      label: pick(`编辑器背景：${GROUND_NAMES_ZH[ground]}`, `Editor ground: ${GROUND_NAMES[ground]}`),
      current: (look) => look.editorTheme === ground,
      apply: (look) => ({ ...look, editorTheme: ground }),
    });
  }
  for (const size of EDITOR_SIZES) {
    items.push({
      id: `editor:${size}`,
      label: pick(`编辑器字号：${size}`, `Editor size: ${size}`),
      current: (look) => look.editor === size,
      apply: (look) => ({ ...look, editor: size }),
    });
  }
  for (const scale of SCALES) {
    items.push({
      id: `scale:${scale}`,
      label: pick(`界面缩放：${scale}%`, `Interface size: ${scale}%`),
      current: (look) => look.scale === scale,
      apply: (look) => ({ ...look, scale }),
    });
  }
  for (const weight of EDITOR_WEIGHTS) {
    items.push({
      id: `weight:${weight}`,
      label: pick(
        `编辑器字重：${WEIGHT_NAMES_ZH[weight] ?? WEIGHT_NAMES[weight].toLowerCase()}`,
        `Editor weight: ${WEIGHT_NAMES[weight].toLowerCase()}`,
      ),
      current: (look) => look.weight === weight,
      apply: (look) => ({ ...look, weight }),
    });
  }
  for (const syntax of ["subtle", "colour"] as const) {
    items.push({
      id: `syntax:${syntax}`,
      label: pick(`语法高亮：${syntax === "subtle" ? "素雅" : "彩色"}`, `Syntax: ${syntax}`),
      current: (look) => look.syntax === syntax,
      apply: (look) => ({
        ...look,
        syntax,
        codeStyle: syntax === "subtle"
          ? "subtle"
          : (look.codeStyle === "subtle" ? "auto" : look.codeStyle),
      }),
    });
  }
  for (const on of [true, false]) {
    items.push({
      id: `spelling:${on ? "on" : "off"}`,
      label: pick(`拼写检查：${on ? "开" : "关"}`, `Spelling: ${on ? "on" : "off"}`),
      current: (look) => look.spelling === on,
      apply: (look) => ({ ...look, spelling: on }),
    });
  }
  for (const variety of ["follow", "british", "american"] as SpellingVariety[]) {
    items.push({
      id: `variety:${variety}`,
      label: pick(
        `拼写变体：${variety === "follow" ? "跟随文档" : variety === "british" ? "英式英语" : "美式英语"}`,
        `Spelling variety: ${variety === "follow" ? "follow the document" : variety}`,
      ),
      current: (look) => look.spellingVariety === variety,
      apply: (look) => ({ ...look, spellingVariety: variety }),
    });
  }
  for (const on of [true, false]) {
    items.push({
      id: `science:${on ? "on" : "off"}`,
      label: pick(`科技术语词库：${on ? "开" : "关"}`, `Science terms: ${on ? "on" : "off"}`),
      current: (look) => look.spellingScience === on,
      apply: (look) => ({ ...look, spellingScience: on }),
    });
  }
  for (const on of [true, false]) {
    items.push({
      id: `hover:${on ? "on" : "off"}`,
      label: pick(`悬停提示卡片：${on ? "开" : "关"}`, `Hover cards: ${on ? "on" : "off"}`),
      current: (look) => look.hover === on,
      apply: (look) => ({ ...look, hover: on }),
    });
  }
  for (const keymap of ["default", "vim", "emacs"] as Keymap[]) {
    items.push({
      id: `keymap:${keymap}`,
      label: pick(
        `快捷键方案：${keymap === "default" ? "默认" : keymap === "vim" ? "Vim" : "Emacs"}`,
        `Keymap: ${keymap === "default" ? "default" : keymap === "vim" ? "Vim" : "Emacs"}`,
      ),
      current: (look) => look.keymap === keymap,
      apply: (look) => ({ ...look, keymap }),
    });
  }
  return items;
}

/** Every file in the tree, by path, in the tree's order. */
export function fileItems(tree: TreeNode | null): string[] {
  const out: string[] = [];
  const walk = (node: TreeNode) => {
    for (const child of node.children ?? []) {
      if (child.type === "dir") walk(child);
      else out.push(child.path);
    }
  };
  if (tree) walk(tree);
  return out;
}
