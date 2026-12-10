/** Which reusable prompts or harness slash commands a draft starting with `/` could mean.
 *
 *  The menu is drawn while the draft is one line beginning with a slash,
 *  and lists both TexBang's LaTeX prompts and the active Coding Harness's
 *  slash commands whose name starts with what has been typed (hyphens and
 *  spaces match equivalently, case folded). Choosing one completes the name
 *  into the draft and the writer sends on their own.
 */

export type PromptEntry = {
  name: string;
  /** The name as typed: hyphens as spaces for prose prompts, exact command for harness commands. */
  said: string;
  source: "builtin" | "project" | "harness";
  hint: string;
  text: string;
};

const fold = (text: string) => text.trim().toLowerCase().replace(/[\s-]+/g, " ");

/** Merge project/built-in prompts with harness slash commands without duplicates. */
export function mergeSlashPrompts(
  prompts: PromptEntry[],
  commands: PromptEntry[] = [],
): PromptEntry[] {
  const seen = new Set<string>();
  const out: PromptEntry[] = [];
  for (const item of [...prompts, ...commands]) {
    const key = fold(item.said);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}

/** The typed head after the slash, or null when the draft is not a
 *  slash command being typed: no slash, or a second line already. */
export function slashHead(draft: string): string | null {
  if (!draft.startsWith("/") || draft.includes("\n")) return null;
  return draft.slice(1);
}

/** The prompts/commands the draft could still mean, in the list's order. */
export function matching(draft: string, prompts: PromptEntry[]): PromptEntry[] {
  const head = slashHead(draft);
  if (head === null) return [];
  const typed = fold(head);
  return prompts.filter((prompt) => fold(prompt.said).startsWith(typed));
}

/** The draft once a prompt or command is chosen: the name and a space, ready for a note. */
export function completed(prompt: PromptEntry): string {
  return `/${prompt.said} `;
}

/** Whether the draft already is one of the offered prompts' names, so
 *  Enter should send it rather than fill it in again. */
export function alreadyNamed(draft: string, offered: PromptEntry[]): boolean {
  const typed = fold(draft);
  return offered.some((prompt) => fold(completed(prompt)) === typed);
}
