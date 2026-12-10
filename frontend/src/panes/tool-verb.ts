import { currentLocale, pick, type Locale } from "../i18n";

/** What the panel calls a tool call, and when it may use the past tense.
 *
 *  Every verb in this table is past tense, and the tool row is drawn when
 *  the call arrives, not when it is permitted. So a command still sitting
 *  behind a card that asked "Run a shell command?" already had `Ran` above
 *  it, and if the writer said no, the transcript kept both: `Ran`, then
 *  `Denied`, the same command twice, nothing having run.
 *
 *  The transcript is the account of what was done to somebody's document.
 *  It is allowed to say a thing is being asked about; it is not allowed to
 *  say a thing happened that did not.
 */

export function decisionWords(decision: string | undefined, locale?: Locale): string {
  return decision === "expired"
    ? pick("未响应", "Not answered", locale)
    : decision === "deny"
      ? pick("已拒绝", "Denied", locale)
      : decision === "auto"
        ? pick("已自动允许", "Allowed automatically", locale)
        : decision === "conversation"
          ? pick("已在本次对话中允许", "Allowed for this conversation", locale)
          : decision === "always"
            ? pick("已始终允许", "Allowed from now on", locale)
            : pick("已允许", "Allowed", locale);
}

/** Past tense, for a call that has been allowed. */
export const VERBS: Record<string, string> = {
  Read: "Read",
  Edit: "Edited",
  MultiEdit: "Edited",
  Write: "Wrote",
  Bash: "Ran",
  Glob: "Searched",
  Grep: "Searched",
  mcp__nexttex__editor_state: "Checked where you are",
  mcp__nexttex__compile_diagnostics: "Read the errors",
  mcp__nexttex__compile: "Rebuilt the document",
  mcp__nexttex__insert_at_cursor: "Inserted at your cursor",
  mcp__nexttex__insert_figure: "Inserted a figure",
  mcp__nexttex__insert_table: "Inserted a table",
  // Not "what you selected". The tool takes a line range and the model
  // chooses it; a selection is the usual way one gets chosen, and a
  // row saying otherwise had the agent rewriting a paragraph the
  // writer had never touched under the words "what you selected".
  mcp__nexttex__replace_range: "Rewrote lines",
  mcp__nexttex__goto: "Moved your editor",
  mcp__nexttex__show_page: "Turned the preview to a page",
  mcp__nexttex__list_comments: "Read the comments",
  mcp__nexttex__reply_to_comment: "Replied to a comment",
  mcp__nexttex__run_plot_script: "Drew a figure",
  mcp__nexttex__run_script: "Ran a script",
  mcp__nexttex__install_package: "Installed a package",
  mcp__nexttex__find_papers: "Searched the literature",
  mcp__nexttex__add_reference: "Added a reference",
  mcp__nexttex__check_references: "Checked the bibliography",
  mcp__nexttex__search_library: "Searched your papers",
  mcp__nexttex__remember: "Remembered",
  mcp__nexttex__revise_memory: "Changed the memory",
  mcp__nexttex__publish_page: "Published a page",
  mcp__nexttex__read_page: "Read a page",
  mcp__nexttex__edit_page: "Changed a page",
};

/** The same actions, before anybody has said yes. Only the ones whose past
 *  tense would be a false statement need one: `Read` is already both, and
 *  the app's own tools that read rather than change are harmless either
 *  way. What must never appear over an open card is `Ran`, `Wrote`,
 *  `Edited`. */
const ASKING: Record<string, string> = {
  Read: "Reading",
  Edit: "Editing",
  MultiEdit: "Editing",
  Write: "Writing",
  Bash: "Running",
  Glob: "Searching",
  Grep: "Searching",
  mcp__nexttex__compile: "Rebuilding the document",
  mcp__nexttex__insert_at_cursor: "Inserting at your cursor",
  mcp__nexttex__insert_figure: "Inserting a figure",
  mcp__nexttex__insert_table: "Inserting a table",
  mcp__nexttex__replace_range: "Rewriting lines",
  mcp__nexttex__goto: "Moving your editor",
  mcp__nexttex__show_page: "Turning the preview to a page",
  mcp__nexttex__reply_to_comment: "Replying to a comment",
  mcp__nexttex__run_plot_script: "Drawing a figure",
  mcp__nexttex__run_script: "Running a script",
  mcp__nexttex__install_package: "Installing a package",
  mcp__nexttex__find_papers: "Searching the literature",
  mcp__nexttex__add_reference: "Adding a reference",
  mcp__nexttex__check_references: "Checking the bibliography",
  mcp__nexttex__search_library: "Searching your papers",
  mcp__nexttex__remember: "Remembering",
  mcp__nexttex__revise_memory: "Changing the memory",
  mcp__nexttex__publish_page: "Publishing a page",
  mcp__nexttex__edit_page: "Changing a page",
};

const VERBS_ZH: Record<string, string> = {
  Read: "已读取",
  Edit: "已编辑",
  MultiEdit: "已编辑",
  Write: "已写入",
  Bash: "已运行",
  Glob: "已搜索",
  Grep: "已搜索",
  mcp__nexttex__editor_state: "已查看当前位置",
  mcp__nexttex__compile_diagnostics: "已读取编译报错",
  mcp__nexttex__compile: "已重新编译文档",
  mcp__nexttex__insert_at_cursor: "已在光标处插入",
  mcp__nexttex__insert_figure: "已插入插图",
  mcp__nexttex__insert_table: "已插入表格",
  mcp__nexttex__replace_range: "已改写行",
  mcp__nexttex__goto: "已跳转编辑器位置",
  mcp__nexttex__show_page: "已切换预览页码",
  mcp__nexttex__list_comments: "已查看批注",
  mcp__nexttex__reply_to_comment: "已回复批注",
  mcp__nexttex__run_plot_script: "已绘制图表",
  mcp__nexttex__run_script: "已运行脚本",
  mcp__nexttex__install_package: "已安装宏包",
  mcp__nexttex__find_papers: "已检索文献",
  mcp__nexttex__add_reference: "已添加参考文献",
  mcp__nexttex__check_references: "已检查参考文献",
  mcp__nexttex__search_library: "已搜索文献库",
  mcp__nexttex__remember: "已记住",
  mcp__nexttex__revise_memory: "已更新记忆",
  mcp__nexttex__publish_page: "已发布页面",
  mcp__nexttex__read_page: "已读取页面",
  mcp__nexttex__edit_page: "已修改页面",
};

const ASKING_ZH: Record<string, string> = {
  Read: "正在读取",
  Edit: "正在编辑",
  MultiEdit: "正在编辑",
  Write: "正在写入",
  Bash: "正在运行",
  Glob: "正在搜索",
  Grep: "正在搜索",
  mcp__nexttex__compile: "正在重新编译文档",
  mcp__nexttex__insert_at_cursor: "正在光标处插入",
  mcp__nexttex__insert_figure: "正在插入插图",
  mcp__nexttex__insert_table: "正在插入表格",
  mcp__nexttex__replace_range: "正在改写行",
  mcp__nexttex__goto: "正在跳转编辑器位置",
  mcp__nexttex__show_page: "正在切换预览页码",
  mcp__nexttex__reply_to_comment: "正在回复批注",
  mcp__nexttex__run_plot_script: "正在绘制图表",
  mcp__nexttex__run_script: "正在运行脚本",
  mcp__nexttex__install_package: "正在安装宏包",
  mcp__nexttex__find_papers: "正在检索文献",
  mcp__nexttex__add_reference: "正在添加参考文献",
  mcp__nexttex__check_references: "正在检查参考文献",
  mcp__nexttex__search_library: "正在搜索文献库",
  mcp__nexttex__remember: "正在记录",
  mcp__nexttex__revise_memory: "正在更新记忆",
  mcp__nexttex__publish_page: "正在发布页面",
  mcp__nexttex__edit_page: "正在修改页面",
};

/** Where a tool call has got to, from the panel's point of view. */
export type CallState = "asking" | "done" | "refused";

function plainly(name: string): string {
  return name.replace(/^mcp__[a-z]+__/, "").replace(/_/g, " ");
}

/**
 * The word above a tool row.
 *
 * `asking` while a card for this call is open and unanswered, `refused`
 * when it was answered with no, and `done` otherwise, which is every call
 * that was allowed and every call at a position that asks nothing.
 */
export function verbFor(name: string, state: CallState = "done", locale: Locale = currentLocale()): string {
  if (state === "refused") return pick("未运行", "Did not run", locale);
  // The OpenAI provider names the app's own tools bare, `show_page` for
  // `mcp__nexttex__show_page`, so each of its rows read as the tool's name
  // with the underscores taken out. The same word under either provider.
  const own = `mcp__nexttex__${name}`;
  const known = name in VERBS || name in ASKING ? name : own in VERBS ? own : name;
  const verbs = locale === "zh-CN" ? VERBS_ZH : VERBS;
  const asking = locale === "zh-CN" ? ASKING_ZH : ASKING;
  if (state === "asking") return asking[known] ?? plainly(known);
  return verbs[known] ?? plainly(known);
}
