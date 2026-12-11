/** Pure OS-aware command builders and host resolvers for Git-over-SSH and remote SSH guides.
 *
 *  Kept free of React/DOM imports so every UI surface (SshKeysSheet, GitSshQuickPanel,
 *  SshGuideSheet) and unit test shares one source of truth.
 */

import type { GitSshInfo } from "../api";

export type GuidePlatform = "windows" | "macos" | "linux";
export type SshGuideMode = "git-push" | "remote-server";

export function detectPlatform(): GuidePlatform {
  if (typeof navigator === "undefined") return "windows";
  const ua = `${navigator.platform ?? ""} ${navigator.userAgent ?? ""}`.toLowerCase();
  if (ua.includes("win")) return "windows";
  if (ua.includes("mac") || ua.includes("iphone") || ua.includes("ipad")) return "macos";
  return "linux";
}

function normalizeHostInput(raw: string): string {
  let text = raw.trim();
  if (!text) return "";
  text = text.replace(/^[a-z][a-z0-9+.-]*:\/\//i, "");
  const at = text.lastIndexOf("@");
  if (at >= 0) text = text.slice(at + 1);
  const slash = text.indexOf("/");
  if (slash >= 0) text = text.slice(0, slash);
  text = text.trim();
  if (!text) return "";
  if (text.startsWith("[")) {
    const end = text.indexOf("]");
    return end > 0 ? text.slice(0, end + 1) : text;
  }
  // Unbracketed IPv6 has two or more colons; a single colon denotes host:port.
  if ((text.match(/:/g)?.length ?? 0) > 1) {
    return `[${text}]`;
  }
  const colon = text.indexOf(":");
  if (colon >= 0) {
    text = text.slice(0, colon);
  }
  return text.trim();
}

/** Resolve the SSH hostname shown in copyable commands.
 *  Honors `TEXBANG_SSH_PUBLIC_HOST` (`info.publicHost`) first, then falls back
 *  to the hostname/IP currently in the browser address bar. */
export function resolveGitSshHost(
  info?: Pick<GitSshInfo, "publicHost"> | null,
  browserHostname?: string,
): string {
  const configured = normalizeHostInput(info?.publicHost ?? "");
  const fallback = normalizeHostInput(
    browserHostname !== undefined
      ? browserHostname
      : typeof window !== "undefined"
        ? window.location.hostname
        : "localhost",
  );
  return configured || fallback || "localhost";
}

export function gitSshProjectUrl(
  host: string,
  port: number,
  projectId: string,
  username = "texbang",
): string {
  const cleanId = projectId.trim() || "<PROJECT_ID>";
  const safePort = port > 0 ? port : 2222;
  return `ssh://${username}@${host}:${safePort}/${cleanId}.git`;
}

/** Ready-to-run command on the user's laptop to generate an Ed25519 key if absent
 *  and copy/print its public key for pasting into TexBang. */
export function localKeygenAndCopyCommand(platform: GuidePlatform): string {
  if (platform === "windows") {
    return 'New-Item -ItemType Directory -Force "$HOME\\.ssh" | Out-Null; if (!(Test-Path "$HOME\\.ssh\\id_ed25519.pub")) { ssh-keygen -t ed25519 -f "$HOME\\.ssh\\id_ed25519" }; Get-Content "$HOME\\.ssh\\id_ed25519.pub" | Set-Clipboard; Get-Content "$HOME\\.ssh\\id_ed25519.pub"';
  }
  if (platform === "macos") {
    return 'mkdir -p ~/.ssh && chmod 700 ~/.ssh && ([ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519); pbcopy < ~/.ssh/id_ed25519.pub && cat ~/.ssh/id_ed25519.pub';
  }
  return 'mkdir -p ~/.ssh && chmod 700 ~/.ssh && ([ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519); cat ~/.ssh/id_ed25519.pub';
}

export function gitCloneCommand(
  host: string,
  port: number,
  projectId: string,
  username = "texbang",
): string {
  return `git clone ${gitSshProjectUrl(host, port, projectId, username)}`;
}

/** Ready-to-run local commit + push command compatible with Windows PowerShell 5.1 (`;`)
 *  as well as macOS/Linux POSIX shells (`&&`). */
export function gitCommitAndPushCommand(platform: GuidePlatform): string {
  if (platform === "windows") {
    return 'git add .; git commit -m "update paper"; git push';
  }
  return 'git add . && git commit -m "update paper" && git push';
}

/** Ready-to-run command sequence to pull latest web edits before pushing. */
export function gitPullCommand(): string {
  return "git pull";
}

/** Ready-to-run command to attach an existing local folder to a TexBang project and push. */
export function gitAttachExistingCommand(
  platform: GuidePlatform,
  host: string,
  port: number,
  projectId: string,
  username = "texbang",
): string {
  const url = gitSshProjectUrl(host, port, projectId, username);
  if (platform === "windows") {
    return `git init -b main; git remote add texbang ${url}; git pull texbang main --allow-unrelated-histories; git add .; git commit -m "sync paper"; git push texbang HEAD:main`;
  }
  return `git init -b main && git remote add texbang ${url} && git pull texbang main --allow-unrelated-histories && git add . && git commit -m "sync paper" && git push texbang HEAD:main`;
}

export function campusServerLoginCommand(userHint = "your_user", ipHint = "10.x.x.x"): string {
  return `ssh ${userHint}@${ipHint}`;
}

function shellSingleQuote(value: string): string {
  return `'${value.replace(/'/g, "'\\''")}'`;
}

/** Ready-to-run command pasted inside the campus Linux server shell after SSH login.
 *  When the user already generated an outbound Ed25519 key in TexBang, embeds the real
 *  public key directly so the copied command executes with zero manual edits. */
export function campusServerAuthorizeAndProbeCommand(publicKey?: string): string {
  const cleanKey = (publicKey ?? "").trim();
  const keyArg = cleanKey ? shellSingleQuote(cleanKey) : "'<PASTE_TEXBANG_PUBLIC_KEY_HERE>'";
  return `mkdir -p ~/.ssh && chmod 700 ~/.ssh && printf '%s\\n' ${keyArg} >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && echo "USER=$(whoami) IP=$(hostname -I | awk '{print $1}')"`;
}
