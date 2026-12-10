import { ago } from "./when";
import type { ProjectSummary } from "./api";
import { pick } from "./i18n";

/** What a row of the project list says beyond the name.  Pure, so the
 *  words are tested without a browser and the row only lays them out. */

/** The path as a person writes it: the home directory folded to `~`.
 *
 *  Every project a writer has tends to live under the same few folders, so
 *  twelve rows each began with the same forty characters of prefix and the
 *  part that differed was the part the truncation cut.  The full path is
 *  still on the row, as its title. */
export function shortPath(path: string, home: string): string {
  const root = home.replace(/\/+$/, "");
  if (!root || !path) return path;
  if (path === root) return "~";
  if (path.startsWith(root + "/")) return "~" + path.slice(root.length);
  return path;
}

export function projectLocation(project: Pick<ProjectSummary, "path" | "source">, home = ""): string {
  return project.source?.kind === "ssh"
    ? `SSH ${project.source.alias}:${project.source.path}`
    : shortPath(project.path, home);
}

/** When the project was last opened, in the row's words.  The registry
 *  records 0 for one that was added and never opened. */
export function openedWords(lastOpened: number, now: number = Date.now()): string {
  return ago(lastOpened, now) || pick("尚未打开", "not opened yet");
}

export function stateWords(state: string | undefined, at: number | undefined, now: number = Date.now()): string {
  if (state !== "archived" && state !== "trashed") return "";
  const when = dayWords(at ?? 0, now);
  if (state === "archived") {
    return when ? pick(`归档于 ${when}`, `archived ${when}`) : pick("已归档", "archived");
  }
  return when ? pick(`移入回收站于 ${when}`, `in the trash since ${when}`) : pick("在回收站中", "in the trash");
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

export function dayWords(at: number, now: number = Date.now()): string {
  if (!at) return "";
  const then = new Date(at * 1000);
  const today = new Date(now);
  const day = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((day(today) - day(then)) / 86_400_000);
  if (days === 0) return pick("今天", "today");
  if (days === 1) return pick("昨天", "yesterday");
  const zhDate = `${then.getMonth() + 1} 月 ${then.getDate()} 日`;
  const enDate = `${then.getDate()} ${MONTHS[then.getMonth()]}`;
  if (then.getFullYear() === today.getFullYear()) return pick(zhDate, enDate);
  return pick(`${then.getFullYear()} 年 ${zhDate}`, `${enDate} ${then.getFullYear()}`);
}

export function rowMarks(project: {
  shared: boolean;
  removed: boolean;
  open?: boolean;
  /** The others in the share; a share nobody has joined yet is "shared". */
  people?: number;
}): string[] {
  const marks: string[] = [];
  if (project.open) marks.push(pick("已在其他窗口打开", "open in another window"));
  if (project.shared) {
    marks.push(
      project.removed
        ? pick("已移出共享", "removed from the share")
        : project.people
          ? pick(`与 ${peopleWords(project.people)}共享`, `shared with ${peopleWords(project.people)}`)
          : pick("已共享", "shared"),
    );
  }
  return marks;
}

const SMALL = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];

export function peopleWords(count: number): string {
  const number = count < SMALL.length ? SMALL[count] : String(count);
  return pick(`${count} 人`, `${number} ${count === 1 ? "person" : "people"}`);
}

/** Where an arrow key takes the focus in the list: the id of the row to
 *  land on, or null when the key is not one of the four or there is
 *  nowhere to go.  `order` is every row that can take focus, top to
 *  bottom, and `at` the one that has it.  Pure, like the rest of this
 *  file, so the arithmetic is tested without a browser; the list is
 *  short enough that the ends do not wrap, which is the file tree's rule
 *  too. */
export function rowAfterKey(
  order: string[],
  at: string,
  key: string,
): string | null {
  if (!order.length) return null;
  const index = order.indexOf(at);
  switch (key) {
    case "ArrowDown":
      return order[index + 1] ?? null;
    case "ArrowUp":
      return index > 0 ? order[index - 1] : null;
    case "Home":
      return order[0];
    case "End":
      return order[order.length - 1];
    default:
      return null;
  }
}
