/** The three positions of the permission control, in words.
 *
 *  Apart from `ComposerMenus` because the always-visible bolt reads the
 *  current position's title for its aria-label, and the menu that lists
 *  all three is fetched only when somebody opens it: the words are the
 *  one thing both sides of that split need.
 *
 *  Named for what happens, not for how much is switched off: "Run the work
 *  without asking" says what the middle position does, where "everything
 *  inside the project" would be a claim the code cannot keep. A piped
 *  command or a script can leave the project without the fence seeing it,
 *  because what the fence inspects is the tool call and not what the
 *  command then does, and section 28 says so where a reader will find it.
 */
import { pick, type Locale } from "../i18n";

export type Mode = "ask" | "project" | "all";

/** One name per position, the same on the chip, in the menu and in the
 *  header's mark: four vocabularies had grown for three positions. */
export const MODE_TITLES: Record<Mode, string> = {
  ask: "Asks first",
  project: "Auto",
  all: "Auto, all",
};

export const MODE_NOTES: Record<Mode, string> = {
  ask: "A card for every command, every fetch and every write that leaves this project.",
  project:
    "Commands and edits run without asking. Still asked about: a write outside this project, and anything reaching the internet.",
  // The providers differ here, and the words say so (Q-004): Claude asks
  // about nothing at all, while the OpenAI provider's own tools refuse a
  // path outside the project in every position.
  all:
    "Nothing is asked about. Everything is still recorded here. With ChatGPT or a local model, a write outside this project is still refused.",
};

const MODE_TITLES_ZH: Record<Mode, string> = {
  ask: "先询问",
  project: "自动执行",
  all: "全部自动",
};

const MODE_NOTES_ZH: Record<Mode, string> = {
  ask: "每次执行命令、联网请求或写入项目外文件前都会弹出确认卡片。",
  project: "项目内的命令与编辑将自动执行；写入项目外文件或访问互联网仍会先询问。",
  all: "所有操作都不再询问，但仍会完整记录在此对话中。使用 ChatGPT 或本地模型时，写入项目外文件仍会被拒绝。",
};

export function modeTitle(mode: Mode, locale?: Locale): string {
  return pick(MODE_TITLES_ZH[mode], MODE_TITLES[mode], locale);
}

export function modeNote(mode: Mode, locale?: Locale): string {
  return pick(MODE_NOTES_ZH[mode], MODE_NOTES[mode], locale);
}
