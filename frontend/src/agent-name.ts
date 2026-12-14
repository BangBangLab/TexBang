import { pick } from "./i18n";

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

const PROVIDER_SET: ReadonlySet<string> = new Set(PROVIDER_ORDER);

export function isProvider(value: unknown): value is Provider {
  return typeof value === "string" && PROVIDER_SET.has(value);
}

export function agentName(provider: Provider | undefined | null): string {
  if (provider === "codex") return "CodeX";
  if (provider === "agy") return "Agy";
  if (provider === "claude") return "Claude Code";
  if (provider === "dsh") return "DSH";
  if (provider === "none") return "the agent";
  return "Claude Code";
}

/** Display name localized for the current UI locale (translating `"none"`). */
export function displayAgentName(provider: Provider | undefined | null): string {
  const name = agentName(provider);
  return name === "the agent" ? pick("助手", name) : name;
}
