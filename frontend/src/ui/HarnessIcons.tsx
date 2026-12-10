import type { Provider } from "../agent-name";

/** Flat geometric brand marks for every supported Coding Agent harness.
 *
 *  Drawn inline as crisp SVGs with zero external network fetches and zero
 *  gradients, matching TexBang's flat 2.5D colour-block aesthetic across
 *  both light and dark themes.
 */

function CodexLogo({ size }: { size: number }) {
  // OpenAI / CodeX interlocking hexagonal 6-petal knot silhouette.
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M22.28 9.82a5.98 5.98 0 0 0-.51-4.91 6.05 6.05 0 0 0-6.51-2.9A6.07 6.07 0 0 0 4.98 4.18a5.98 5.98 0 0 0-4 2.9 6.05 6.05 0 0 0 .74 7.1 5.98 5.98 0 0 0 .51 4.91 6.05 6.05 0 0 0 6.51 2.9A5.98 5.98 0 0 0 13.26 24a6.06 6.06 0 0 0 5.77-4.2 5.99 5.99 0 0 0 4-2.9 6.06 6.06 0 0 0-.75-7.08zM13.26 22.43a4.48 4.48 0 0 1-2.88-1.04l.14-.08 4.78-2.76a.8.8 0 0 0 .39-.68v-6.74l2.02 1.17a.07.07 0 0 1 .04.05v5.58a4.5 4.5 0 0 1-4.49 4.5zM3.6 18.3a4.47 4.47 0 0 1-.54-3.01l.14.09 4.78 2.76a.77.77 0 0 0 .78 0l5.84-3.37v2.33a.08.08 0 0 1-.03.06l-4.84 2.79a4.5 4.5 0 0 1-6.13-1.65zM2.34 7.9a4.49 4.49 0 0 1 2.37-1.97V11.6a.77.77 0 0 0 .39.68l5.81 3.35-2.02 1.17a.08.08 0 0 1-.07 0l-4.83-2.79a4.5 4.5 0 0 1-1.65-6.11zm16.6 3.86-5.83-3.39 2.02-1.16a.08.08 0 0 1 .07 0l4.83 2.79a4.49 4.49 0 0 1-.68 8.1v-5.67a.79.79 0 0 0-.41-.67zm2.01-3.02-.14-.09-4.77-2.78a.78.78 0 0 0-.79 0L9.41 9.23V6.9a.07.07 0 0 1 .03-.06l4.83-2.79a4.5 4.5 0 0 1 6.68 4.66zM8.31 12.86l-2.02-1.16a.08.08 0 0 1-.04-.06V6.07a4.5 4.5 0 0 1 7.38-3.45l-.14.08-4.78 2.76a.8.8 0 0 0-.39.68zm1.1-2.37 2.6-1.5 2.6 1.5v3l-2.6 1.5-2.6-1.5z" />
    </svg>
  );
}

function AgyLogo({ size }: { size: number }) {
  // Google Antigravity ascending levitating A-arch mark in flat colour blocks.
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M4.2 19.6C6.4 13.1 9.0 4.6 12.0 4.6C15.0 4.6 17.6 13.1 19.8 19.6C18.1 19.8 16.4 18.6 15.3 16.6C14.3 14.8 13.3 13.4 12.0 13.4C10.7 13.4 9.7 14.8 8.7 16.6C7.6 18.6 5.9 19.8 4.2 19.6Z"
        fill="#3B82F6"
      />
      <path
        d="M12.0 4.6C14.6 4.6 16.9 10.6 18.8 16.5C17.4 16.1 16.2 14.9 15.1 13.0C14.1 11.2 13.2 9.4 12.0 9.4V4.6Z"
        fill="#22C55E"
      />
      <path
        d="M9.6 12.0C10.4 10.3 11.2 9.4 12.0 9.4C12.8 9.4 13.6 10.3 14.4 12.0C13.6 11.6 12.8 11.4 12.0 11.4C11.2 11.4 10.4 11.6 9.6 12.0Z"
        fill="#F59E0B"
      />
      <circle cx="12" cy="2.6" r="1.35" fill="#EF4444" />
    </svg>
  );
}

function ClaudeLogo({ size }: { size: number }) {
  // Anthropic / Claude iconic radial terracotta starburst.
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <g stroke="#D97757" strokeWidth="2.15" strokeLinecap="round">
        <path d="M12 2.2v6.1" />
        <path d="M12 15.7v6.1" />
        <path d="M2.2 12h6.1" />
        <path d="M15.7 12h6.1" />
        <path d="M5.1 5.1l4.3 4.3" />
        <path d="M14.6 14.6l4.3 4.3" />
        <path d="M18.9 5.1l-4.3 4.3" />
        <path d="M9.4 14.6l-4.3 4.3" />
        <path d="M7.1 3.5l2.5 5.1" />
        <path d="M14.4 15.4l2.5 5.1" />
        <path d="M20.5 7.1l-5.1 2.5" />
        <path d="M8.6 14.4l-5.1 2.5" />
      </g>
      <circle cx="12" cy="12" r="2.2" fill="#D97757" />
    </svg>
  );
}

function DshLogo({ size }: { size: number }) {
  // DeepSeek stylized cobalt whale silhouette with raised tail fluke.
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M20.8 11.6c-.4-2.8-2.9-4.9-6.1-4.9-2.2 0-4.1 1-5.3 2.5-.6-.2-1.4-.3-2.1-.1-.9.2-1.5.8-2.2 1.6-.5-.9-1.3-1.6-2.4-1.8-.3-.1-.5.2-.4.5.4 1 .4 2 .1 3-.2.7-.6 1.2-1.1 1.6-.2.2-.1.6.2.7 1.1.2 2.3-.1 3.2-.8 1.2 2.6 4.1 4.4 7.7 4.4 4.8 0 8.5-2.7 8.4-6.7z"
        fill="#4D6BFE"
      />
      <path
        d="M11.6 14.2c1.2.4 2.5.4 3.7 0 .3-.1.6.2.4.5-.8 1.1-2.4 1.6-3.9 1.1-.4-.1-.6-.6-.2-1.6z"
        fill="#93B4FF"
      />
      <circle cx="16.4" cy="11.1" r="1.15" fill="#FFFFFF" />
      <circle cx="16.7" cy="11.0" r="0.5" fill="#1E293B" />
    </svg>
  );
}

function BangHarnessLogo({ size }: { size: number }) {
  // Custom flat 2.5D TexBang Harness mark: asymmetric burst inside geometric harness brackets.
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      {/* Offset 2.5D shadow plate */}
      <rect x="4" y="4.5" width="17.5" height="17.5" rx="4.5" fill="var(--ink)" opacity="0.22" />
      {/* Front flat tile */}
      <rect x="2.5" y="2.5" width="17.5" height="17.5" rx="4.5" fill="var(--surface)" stroke="var(--ink)" strokeWidth="1.4" />
      {/* Harness brackets [ ] */}
      <path d="M6.8 6.8H5.3v8.9h1.5" stroke="var(--ink)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M15.7 6.8h1.5v8.9h-1.5" stroke="var(--ink)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      {/* TexBang flat starburst core */}
      <polygon
        points="11.25,5.8 12.5,9.3 15.6,8.1 13.4,11.1 15.8,13.6 12.2,13.1 11.25,16.6 10.1,13.0 6.8,13.9 9.1,11.0 7.1,8.2 10.1,9.3"
        fill="var(--pen)"
      />
      <circle cx="11.25" cy="11.2" r="1.6" fill="var(--hint)" />
    </svg>
  );
}

function NoAgentLogo({ size }: { size: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
      <circle cx="12" cy="12" r="8" />
      <path d="M6.4 17.6 17.6 6.4" />
    </svg>
  );
}

export function HarnessIcon({
  provider,
  size = 18,
  className = "",
}: {
  provider: Provider | undefined | null;
  size?: number;
  className?: string;
}) {
  return (
    <span className={`nx-harness-icon ${className}`} data-harness={provider ?? "claude"} aria-hidden="true">
      {provider === "codex" ? (
        <CodexLogo size={size} />
      ) : provider === "agy" ? (
        <AgyLogo size={size} />
      ) : provider === "dsh" ? (
        <DshLogo size={size} />
      ) : provider === "openai" ? (
        <BangHarnessLogo size={size} />
      ) : provider === "none" ? (
        <NoAgentLogo size={size} />
      ) : (
        <ClaudeLogo size={size} />
      )}
    </span>
  );
}
