/** What to call the agent on screen.
 *
 *  TexBang supports four external CLI harnesses in fixed display order
 *  (CodeX, Agy, Claude Code, DSH), the built-in Bang Harness (`openai`),
 *  and running with no agent at all (`none`).
 */
export type Provider = "codex" | "agy" | "claude" | "dsh" | "openai" | "none";

export const PROVIDER_ORDER: readonly Provider[] = [
  "codex",
  "agy",
  "claude",
  "dsh",
  "openai",
  "none",
];

export function agentName(provider: Provider | undefined | null): string {
  if (provider === "codex") return "CodeX";
  if (provider === "agy") return "Agy";
  if (provider === "claude") return "Claude Code";
  if (provider === "dsh") return "DSH";
  if (provider === "openai") return "Bang Harness";
  if (provider === "none") return "the agent";
  return "Claude Code";
}

/** How the running total should be described. */
export function usageNote(provider: Provider | undefined | null): string {
  if (provider === "openai" || provider === "dsh") {
    return "Estimated from the tokens this project has used. Your provider invoice is the one that counts.";
  }
  if (provider === "codex" || provider === "agy") {
    return "Usage recorded across turns in this project.";
  }
  return "On a subscription this is what the same work would have cost through the API, not a bill.";
}
