/** What to call the agent on screen.
 *
 *  TexBang supports four external CLI harnesses in fixed display order
 *  (CodeX, Agy, Claude Code, DSH), and running with no agent at all (`none`).
 */
export type Provider = "codex" | "agy" | "claude" | "dsh" | "none";

export const PROVIDER_ORDER: readonly Provider[] = [
  "codex",
  "agy",
  "claude",
  "dsh",
  "none",
];

export function agentName(provider: Provider | undefined | null): string {
  if (provider === "codex") return "CodeX";
  if (provider === "agy") return "Agy";
  if (provider === "claude") return "Claude Code";
  if (provider === "dsh") return "DSH";
  if (provider === "none") return "the agent";
  return "Claude Code";
}
