/** Whether the server refused to start a sign-in, and what it said.
 *
 * `POST /api/claude/login/start` answers 200 with `{ok: false, error}` when
 * it will not start one, so nothing throws and a caller that only catches
 * exceptions reads a refusal as a success. On Windows that is the normal
 * answer rather than an edge case: there is no pseudo-terminal to drive
 * `claude auth login` under, the server says so in the body, and the sign-in
 * screen showed "Starting..." for ever while streaming a login that had
 * never begun.
 *
 * Returns the sentence to show, or null when the sign-in really did start.
 */
export function loginRefusal(started: unknown): string | null {
  if (!started || typeof started !== "object") return null;
  const answer = started as { ok?: unknown; error?: unknown };
  if (answer.ok !== false) return null;
  return typeof answer.error === "string" && answer.error
    ? answer.error
    : "The sign-in could not be started.";
}

/** Only present the provider's authorization page. A CLI may also print
 * docs, support links, or an endpoint configured by the local operator. */
const signInHosts: Record<string, readonly string[]> = {
  codex: ["auth.openai.com", "chatgpt.com"],
  claude: ["claude.ai", "console.anthropic.com", "platform.claude.com"],
  agy: ["accounts.google.com", "antigravity.google"],
};

export function signInLink(provider: string, raw: unknown): URL | null {
  if (typeof raw !== "string" || !raw.startsWith("https://") || /[\s\\]/.test(raw)) return null;
  try {
    const url = new URL(raw);
    if (!signInHosts[provider]?.includes(url.hostname) || url.port || url.username || url.password) return null;
    if (provider === "codex" && !/^\/(?:codex\/)?device\/?$/.test(url.pathname)) return null;
    if (provider === "claude" && !/^\/oauth\/authorize\/?$/.test(url.pathname)) return null;
    if (provider === "agy" && !/^\/(?:o\/oauth2\/|oauth|auth)/.test(url.pathname)) return null;
    return url;
  } catch {
    return null;
  }
}
