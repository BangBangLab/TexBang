import type { Change, Row, Tool } from "./state";

export type Activity = (Tool | Change)[];
type Message = Exclude<Row, Tool | Change>;

/** The reducer has already merged updates by id. Keep patches in display
 * order beside the calls that produced them, without counting them again. */
export function groupRows(rows: Row[]): (Message | Activity)[] {
  const groups: (Message | Activity)[] = [];
  for (const row of rows) {
    if (row.type === "text" && !row.text.trim()) continue;
    if (row.type === "tool" || row.type === "diff") {
      const last = groups.at(-1);
      if (Array.isArray(last)) last.push(row);
      else groups.push([row]);
    } else {
      groups.push(row);
    }
  }
  return groups;
}

// The three CLIs use different names for the same action. Unknown tools
// still count as calls, even when they happen to have a file argument.
const commands = new Set(["command", "bash", "powershell", "execute", "run_command", "execute_command", "shell"]);
const edits = new Set([
  "edit", "multiedit", "write", "notebookedit", "write_file", "write_to_file",
  "replace_file_content", "multi_replace_file_content", "apply_patch",
]);

export function summarizeRun(items: Activity) {
  // Some ACP results first name the file in the patch. A Codex turn diff
  // has no call id and cannot tell us which files belong to this run.
  const patches = new Map<string, string>();
  for (const row of items) {
    if (row.type === "diff" && row.id && row.path) patches.set(row.id, row.path);
  }
  const files = new Set<string>();
  let count = 0, commandCount = 0, editCount = 0, other = 0, failed = 0;
  let editing = false, executing = false, calling = false, unknownPath = false;
  for (const row of items) {
    if (row.type === "diff") continue;
    count++;
    if (row.status === "failed") failed++;
    const running = row.status === "running";
    const name = row.name.toLowerCase();
    const patch = patches.get(row.id);
    if (commands.has(name)) {
      commandCount++;
      executing ||= running;
    } else if (edits.has(name) || patch) {
      editCount++;
      editing ||= running;
      if (row.status === "failed" || row.paths?.length === 0) unknownPath = true;
      else if (row.paths) row.paths.forEach((path) => files.add(path));
      else if (patch) files.add(patch);
      else if (row.path) files.add(row.path);
      else unknownPath = true;
    } else {
      other++;
      calling ||= running;
    }
  }
  return {
    count, failed, commandCount, editCount, other, editing, executing, calling,
    fileCount: unknownPath ? 0 : files.size,
  };
}
