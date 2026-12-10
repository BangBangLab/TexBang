/** Reusable flat 2.5D HTML/SVG visual primitives for the interactive SSH tutorials.
 *
 *  All surfaces and accents strictly use theme CSS variables from `styles.css` so
 *  the illustrations harmonize automatically across all 16 light and dark themes.
 */

import { useState, type ReactNode } from "react";
import { usePick } from "../../i18n";
import { Button } from "../../ui/Button";
import type { GuidePlatform, SshGuideMode } from "./commands";

export function StepBadge({ n, tone = "pen" }: { n: number | string; tone?: "pen" | "hint" }) {
  return (
    <span className="nx-ssh-badge" data-tone={tone} aria-hidden="true">
      {n}
    </span>
  );
}

/** Monospace command strip with instant clipboard copy feedback. */
export function CopyCommandBar({
  command,
  label,
  testid,
}: {
  command: string;
  label?: string;
  testid?: string;
}) {
  const t = usePick();
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="nx-ssh-cmd-bar" data-testid={testid}>
      {label ? <div className="nx-ssh-cmd-label">{label}</div> : null}
      <div className="nx-ssh-cmd-row">
        <code className="nx-ssh-cmd-code">{command}</code>
        <Button
          size="sm"
          variant={copied ? "pen" : "ghost"}
          data-testid={testid ? `${testid}-copy` : undefined}
          onClick={() => void handleCopy()}
        >
          {copied ? t("已复制", "Copied") : t("复制命令", "Copy")}
        </Button>
      </div>
    </div>
  );
}

/** 2.5D directional topology banner clarifying who initiates the SSH connection. */
export function TopologyCard({
  mode,
  host,
  port,
}: {
  mode: SshGuideMode;
  host: string;
  port: number;
}) {
  const t = usePick();
  const isGitPush = mode === "git-push";

  return (
    <div className="nx-ssh-topo" data-mode={mode} data-testid="ssh-guide-topology">
      <div className="nx-ssh-topo-nodes">
        <div className="nx-ssh-node" data-role={isGitPush ? "source" : "server"}>
          <span className="nx-ssh-node-tag">
            {isGitPush ? t("你的电脑", "Your laptop") : "TexBang"}
          </span>
          <span className="nx-ssh-node-sub">
            {isGitPush
              ? t("无需固定 IP", "No static IP needed")
              : t("服务端主动连出", "Outbound SFTP sync")}
          </span>
        </div>

        <div className="nx-ssh-arrow" aria-hidden="true">
          <span className="nx-ssh-arrow-pill">
            {isGitPush ? `git push / pull · SSH :${port}` : t("SSH 双向同步", "SSH 3-way sync")}
          </span>
          <svg viewBox="0 0 120 18" className="nx-ssh-arrow-svg">
            <line x1="6" y1="9" x2="106" y2="9" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" />
            <polyline points="99,3 110,9 99,15" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </div>

        <div className="nx-ssh-node" data-role={isGitPush ? "server" : "campus"}>
          <span className="nx-ssh-node-tag">
            {isGitPush ? "TexBang" : t("校园网服务器", "Campus server")}
          </span>
          <span className="nx-ssh-node-sub">
            {isGitPush ? `${host}:${port}` : t("必须有校园网固定 IP", "Fixed campus IP required")}
          </span>
        </div>
      </div>

      {!isGitPush ? (
        <div className="nx-ssh-campus-note" data-testid="ssh-campus-warning">
          <StepBadge n="!" tone="pen" />
          <span>
            {t(
              "仅支持校园网内有固定 IP 且开启 SSH 的服务器。没有固定 IP 的个人笔记本无法被服务器直连，请切换上方「本机 Git 推送」。",
              "Only campus servers with a static IP and running SSH are reachable. For laptops without a static IP, switch to Local Git push above.",
            )}
          </span>
        </div>
      ) : null}
    </div>
  );
}

/** Abstract recognizable TexBang sheet mockup preserving real control positions. */
export function MiniTexBangFrame({
  title,
  activeTab,
  children,
}: {
  title: string;
  activeTab?: SshGuideMode;
  children: ReactNode;
}) {
  const t = usePick();
  return (
    <div className="nx-ssh-mini-win nx-ssh-mini-texbang">
      <div className="nx-ssh-mini-chrome">
        <span className="nx-ssh-mini-brand">
          <span className="nx-ssh-mini-star" aria-hidden="true" />
          <span>TexBang</span>
        </span>
        <span className="nx-ssh-mini-title">{title}</span>
      </div>
      {activeTab ? (
        <div className="nx-ssh-mini-tabs" aria-hidden="true">
          <span className="nx-ssh-mini-tab" data-active={activeTab === "git-push" ? "true" : undefined}>
            {t("本机 Git 推送", "Local Git push")}
          </span>
          <span className="nx-ssh-mini-tab" data-active={activeTab === "remote-server" ? "true" : undefined}>
            {t("校园网服务器", "Campus server")}
          </span>
        </div>
      ) : null}
      <div className="nx-ssh-mini-body">{children}</div>
    </div>
  );
}

/** Abstract recognizable OS terminal window adapting visually to Windows / macOS / Linux. */
export function MiniTerminalFrame({
  platform,
  prompt,
  children,
}: {
  platform: GuidePlatform;
  prompt?: string;
  children: ReactNode;
}) {
  const defaultPrompt =
    platform === "windows"
      ? "PS C:\\Users\\you>"
      : platform === "macos"
        ? "you@MacBook ~ %"
        : "you@linux:~$";

  const title =
    platform === "windows"
      ? "Windows PowerShell"
      : platform === "macos"
        ? "Terminal (zsh)"
        : "Terminal (bash)";

  return (
    <div className="nx-ssh-mini-win nx-ssh-mini-term" data-platform={platform} data-testid={`mini-terminal-${platform}`}>
      <div className="nx-ssh-mini-term-bar">
        {platform === "macos" ? (
          <span className="nx-ssh-mini-dots" aria-hidden="true">
            <span className="nx-ssh-mini-dot" data-dot="close" />
            <span className="nx-ssh-mini-dot" data-dot="min" />
            <span className="nx-ssh-mini-dot" data-dot="max" />
          </span>
        ) : null}
        <span className="nx-ssh-mini-term-title">
          {platform === "windows" ? ">_ " : ""}
          {title}
        </span>
        {platform === "windows" ? (
          <span className="nx-ssh-mini-win-ctrls" aria-hidden="true">
            <span>_</span>
            <span>□</span>
            <span>×</span>
          </span>
        ) : platform === "linux" ? (
          <span className="nx-ssh-mini-linux-ctrl" aria-hidden="true">×</span>
        ) : (
          <span className="nx-ssh-mini-dots-spacer" aria-hidden="true" />
        )}
      </div>
      <div className="nx-ssh-mini-term-body">
        <div className="nx-ssh-mini-prompt">{prompt ?? defaultPrompt}</div>
        {children}
      </div>
    </div>
  );
}

/** Abstract highlighted field slot inside a MiniTexBangFrame. */
export function MiniSlot({
  label,
  value,
  badge,
  tone = "pen",
  highlight = false,
  multiline = false,
}: {
  label: string;
  value: string;
  badge?: number | string;
  tone?: "pen" | "hint";
  highlight?: boolean;
  multiline?: boolean;
}) {
  return (
    <div
      className="nx-ssh-mini-slot"
      data-highlight={highlight ? tone : undefined}
      data-multiline={multiline ? "true" : undefined}
    >
      <div className="nx-ssh-mini-slot-head">
        <span>{label}</span>
        {badge !== undefined ? <StepBadge n={badge} tone={tone} /> : null}
      </div>
      <div className="nx-ssh-mini-slot-val">{value}</div>
    </div>
  );
}

/** Abstract highlighted action pill inside a MiniTexBangFrame. */
export function MiniAction({
  label,
  badge,
  tone = "pen",
}: {
  label: string;
  badge?: number | string;
  tone?: "pen" | "hint";
}) {
  return (
    <span className="nx-ssh-mini-action" data-tone={tone}>
      {badge !== undefined ? <StepBadge n={badge} tone={tone} /> : null}
      <span>{label}</span>
    </span>
  );
}
