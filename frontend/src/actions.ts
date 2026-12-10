/** Every action the app answers from anywhere, in one list.
 *
 *  The chords were literal `if` blocks in two keydown effects in `App`,
 *  the Tutorial's Keyboard section was a second list typed by hand, and
 *  the README's table a third; the three drifted, and the README said the
 *  settings sheet held the list when it was the Tutorial.  This is the one
 *  list.  `App` builds a handler per id and its keydown effect walks this
 *  table with `matchesChord`; the Tutorial renders the rows that carry a
 *  chord; `actions.test.ts` reads the README's table and asserts the two
 *  agree; and the command palette lists everything here, chord or not.
 *
 *  No handlers in this file, so vitest can walk it without React.  A spec
 *  is written the way `keys.ts` reads one: `Mod-Alt-Shift-T`, `F8`.  The
 *  letter of a chord with Alt held is matched on `event.code`, because
 *  with Alt held macOS reports the character the combination would type,
 *  `å` for `Alt-A`, in `event.key`.
 */

import { pick } from "./i18n";

export type Group = "Build" | "Navigate" | "Editor" | "Agent" | "View" | "Project" | "Settings";

export function groupLabel(group: Group): string {
  switch (group) {
    case "Build": return pick("编译", "Build");
    case "Navigate": return pick("导航", "Navigate");
    case "Editor": return pick("编辑器", "Editor");
    case "Agent": return pick("助手", "Agent");
    case "View": return pick("视图", "View");
    case "Project": return pick("项目", "Project");
    case "Settings": return pick("设置", "Settings");
  }
}

export type Action = {
  id: string;
  /** What the palette shows and the Tutorial's row says. */
  label: string;
  group: Group;
  chord?: string;
  /** The Tutorial's wording where it differs from the palette's label. */
  does?: string;
  /** Where the README's table lists the chord: it answers from anywhere,
   *  but a chord that acts on the caret reads better beside the source's
   *  own keys. */
  where?: "source";
};

function defineAction(spec: {
  id: string;
  zh: string;
  en: string;
  group: Group;
  chord?: string;
  doesZh?: string;
  doesEn?: string;
  where?: "source";
}): Action {
  const entry: Action = {
    id: spec.id,
    get label() {
      return pick(spec.zh, spec.en);
    },
    group: spec.group,
    ...(spec.chord ? { chord: spec.chord } : {}),
    ...(spec.where ? { where: spec.where } : {}),
  };
  if (spec.doesZh !== undefined && spec.doesEn !== undefined) {
    Object.defineProperty(entry, "does", {
      enumerable: true,
      get() {
        return pick(spec.doesZh!, spec.doesEn!);
      },
    });
  }
  return entry;
}

export const ACTIONS: readonly Action[] = [
  defineAction({
    id: "save", zh: "保存并立即编译", en: "Save and compile now", group: "Build", chord: "Mod-S",
    doesZh: "保存未保存的更改并立即编译文档", doesEn: "Save pending edits and compile the document now",
  }),
  defineAction({ id: "build", zh: "编译文档", en: "Build the document", group: "Build" }),
  defineAction({ id: "build-full", zh: "含参考文献完整编译", en: "Build with the bibliography", group: "Build" }),
  defineAction({
    id: "reveal", zh: "将预览滚动到当前行，或运行脚本", en: "Scroll the page to this line, or run the script",
    group: "Navigate", chord: "Mod-Enter",
    doesZh: "将预览滚动到当前光标所在行；若在脚本中则运行脚本",
    doesEn: "Scroll the page to the line you are on; in a script, run it", where: "source",
  }),
  defineAction({
    id: "rail", zh: "隐藏或显示左侧栏", en: "Hide or show the left column", group: "View", chord: "Mod-B",
    doesZh: "隐藏左侧栏", doesEn: "Hide the left column",
  }),
  defineAction({
    id: "agent", zh: "显示或隐藏写作助手", en: "Show or hide the agent", group: "Agent", chord: "Mod-Alt-A",
    doesZh: "显示或隐藏写作助手并准备输入", doesEn: "Show or hide the agent, ready to type",
  }),
  defineAction({ id: "next-preview", zh: "切换预览的文档", en: "Move between the previewed documents", group: "Navigate", chord: "Mod-Alt-P" }),
  defineAction({ id: "search", zh: "在全部文件中查找和替换", en: "Find and replace across every file", group: "Navigate", chord: "Mod-Shift-F" }),
  defineAction({ id: "quick-open", zh: "按文件名快速打开文件", en: "Open a file by typing its name", group: "Navigate", chord: "Mod-Alt-O" }),
  defineAction({ id: "next-tab", zh: "下一个标签页", en: "Next tab", group: "Navigate", chord: "Mod-Alt-]" }),
  defineAction({ id: "previous-tab", zh: "上一个标签页", en: "Previous tab", group: "Navigate", chord: "Mod-Alt-[" }),
  defineAction({ id: "close-tab", zh: "关闭当前标签页", en: "Close the tab in front", group: "Navigate", chord: "Mod-Alt-W" }),
  defineAction({ id: "reopen-tab", zh: "重新打开刚关闭的标签页", en: "Reopen the tab you just closed", group: "Navigate", chord: "Mod-Alt-Shift-T" }),
  defineAction({
    id: "reading", zh: "切换阅读模式或恢复原布局", en: "Reading mode, or the layout back", group: "View", chord: "Mod-Alt-R",
    doesZh: "进入阅读模式，再按一次恢复原布局", doesEn: "Reading mode; again puts your layout back",
  }),
  defineAction({
    id: "writing", zh: "切换专注写作模式或恢复原布局", en: "Writing mode, or the layout back", group: "View", chord: "Mod-Alt-E",
    doesZh: "进入专注写作模式，再按一次恢复原布局", doesEn: "Writing mode; again puts it back",
  }),
  defineAction({ id: "next-error", zh: "下一个错误", en: "Next error", group: "Navigate", chord: "F8" }),
  defineAction({ id: "previous-error", zh: "上一个错误", en: "Previous error", group: "Navigate", chord: "Shift-F8" }),
  defineAction({
    id: "palette", zh: "通过输入查找命令、设置和文件", en: "Every action, setting and file, by typing", group: "View", chord: "Mod-K",
    doesZh: "命令面板：通过输入快速查找操作、设置和文件", doesEn: "This list, every setting and every file, found by typing",
  }),
  defineAction({ id: "settings", zh: "打开设置面板", en: "Open the settings sheet", group: "Settings" }),
  defineAction({ id: "tutorial", zh: "打开使用教程", en: "Open the tutorial", group: "View" }),
  // The count at any width: the strip drops it on a narrow pane, and a
  // writer with a word limit had no other way to read it (Q-064).
  defineAction({ id: "word-count", zh: "字数统计", en: "Word count", group: "View" }),
  defineAction({ id: "history", zh: "显示或隐藏版本历史", en: "Show or hide the version history", group: "View" }),
  defineAction({ id: "share", zh: "共享此项目", en: "Share this project", group: "Project" }),
  defineAction({ id: "download-zip", zh: "将整个项目打包为 ZIP 下载", en: "Download the whole project as a zip", group: "Project" }),
  defineAction({ id: "download-pdf", zh: "下载 PDF", en: "Download the PDF", group: "Project" }),
  defineAction({ id: "projects", zh: "返回项目列表", en: "Back to the projects", group: "Project" }),
];

/** The chords, for the Tutorial's Anywhere group: the actions that have
 *  one and are not listed with the source's own keys. */
export const CHORDED: readonly Action[] = ACTIONS.filter((action) => action.chord && !action.where);

const CODE_FOR: Record<string, string> = {
  "[": "BracketLeft", "]": "BracketRight", ".": "Period", ",": "Comma",
  "/": "Slash", "\\": "Backslash", "'": "Quote", ";": "Semicolon",
  "-": "Minus", "=": "Equal", "`": "Backquote",
};

/** The shape of a keydown this reads, so a test can hand in a literal. */
export type KeyLike = {
  key: string;
  code: string;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  /** Present on a real event; a literal in a test may leave it out. */
  getModifierState?: (key: string) => boolean;
};

/** Whether this keydown is the chord.  `Mod` is Meta or Ctrl, as every
 *  handler in the app reads it; the letter is compared on `code` so Alt
 *  on a Mac cannot hide it, and a chord that names no Shift refuses a
 *  press with Shift held, so `Mod-Alt-T` and `Mod-Alt-Shift-T` are two. */
export function matchesChord(event: KeyLike, spec: string): boolean {
  const parts = spec.split("-").filter(Boolean);
  const key = parts[parts.length - 1];
  const wantMod = parts.includes("Mod");
  const wantAlt = parts.includes("Alt");
  const wantShift = parts.includes("Shift");
  // AltGr is how German, French, Nordic and Polish layouts type @, €, [,
  // ] and letters such as ą, ę and ó, and on Windows it reaches the
  // browser as Ctrl and Alt held together, so the Polish ą was the chord
  // that shows the Claude column (Q-030). A press with AltGraph held is
  // never a chord.
  if (event.getModifierState?.("AltGraph")) return false;
  if ((event.metaKey || event.ctrlKey) !== wantMod) return false;
  if (event.altKey !== wantAlt) return false;
  if (event.shiftKey !== wantShift) return false;
  if (/^F\d+$/.test(key) || key === "Enter" || key === "Escape" || key.startsWith("Arrow")) {
    return event.key === key;
  }
  if (key.length === 1 && /[A-Za-z]/.test(key)) {
    // Ctrl and Alt without Meta, and the key made a character that is not
    // this letter: that is AltGr typing, whether or not the browser says
    // AltGraph. On a Mac the app's chords hold Cmd, so Option's own
    // characters there are left to the chord.
    if (event.ctrlKey && event.altKey && !event.metaKey
        && event.key.length === 1 && event.key.toLowerCase() !== key.toLowerCase()) {
      return false;
    }
    return event.code === `Key${key.toUpperCase()}`;
  }
  if (key.length === 1 && /[0-9]/.test(key)) {
    return event.code === `Digit${key}`;
  }
  const code = CODE_FOR[key];
  return code ? event.code === code : event.key === key;
}

/** The action a keydown asks for, or null. */
export function actionFor(event: KeyLike): Action | null {
  for (const action of ACTIONS) {
    if (action.chord && matchesChord(event, action.chord)) return action;
  }
  return null;
}
