import { useStore } from "../store";
import { agentName, type Provider } from "../agent-name";
import { usePick } from "../i18n";
import { shortcut } from "../keys";
import { Pressable } from "../ui/controls";
import { HarnessIcon } from "../ui/HarnessIcons";

/** The way to the agent while the column is an overlay and parked.
 *
 *  Below the `narrow` breakpoint the column slides in over the page, and
 *  when it is slid away nothing on screen stands for it: no strip, no
 *  header, no tab.  This pill is that thing, in the same corner whatever
 *  the panes are doing, floating over whichever of them is open.
 *
 *  It is not shown in the other two states.  While the column is open, in
 *  either form, the column's own fold control closes it and a second
 *  control for the same act is one more thing to hold in mind.  While the
 *  column is docked and folded, the `Collapsed` strip labelled with the agent's name
 *  stands in for it, as the Source and Preview strips stand in for theirs,
 *  and the strip carries the same state dot.  It used to float in all
 *  three, which is what the three screenshots under `docs/` show; the
 *  overhaul's direction is that the pill goes while the column is docked.
 */

/** The agent's state as a dot: waiting for an answer, or working.
 *
 *  "The agent is waiting for you to allow something" was invisible whenever
 *  the column was closed, which is exactly when it needed saying, so the
 *  dot sits on whatever stands for the closed column: the pill's mark on
 *  the overlay, the folded strip when the column is docked.  Nothing while
 *  the agent is idle; a dot that is always there says nothing. */
export function AgentStateDot({ className = "" }: { className?: string }) {
  const thinking = useStore((s) => s.thinking);
  const waiting = useStore((s) => s.awaitingPermission);
  if (waiting) {
    return (
      <span
        data-testid="agent-state"
        data-state="waiting"
        className={`h-2 w-2 rounded-full border-2 border-surface-2 bg-warn ${className}`}
      />
    );
  }
  if (thinking) {
    return (
      <span
        data-testid="agent-state"
        data-state="working"
        className={`nx-agent-working h-2 w-2 rounded-full border-2 border-surface-2 bg-hint ${className}`}
      />
    );
  }
  return null;
}

export default function AgentButton({ onShow }: { onShow: () => void }) {
  const t = usePick();
  const provider = useStore((s) => s.agent?.provider) as Provider | undefined;
  const name = agentName(provider);
  const displayName = name === "the agent" ? t("助手", name) : name;
  const label = t(
    `显示 ${displayName} (${shortcut("Mod-Alt-A").both})`,
    `Show ${name} (${shortcut("Mod-Alt-A").both})`,
  );

  // The kit's card, as the direction page redrew it and the writer chose
  // (20 September): the provider's mark in the pen colour with the state
  // dot on it, and the name, nothing else on its face.  The shortcut, in
  // both its forms, is the tooltip the title gives on hover and what a
  // screen reader hears, not a hint drawn on the button.
  return (
    <Pressable
      className="nx-agent-button fixed z-[35]"
      style={{ right: 14, bottom: 34 }}
      data-testid={`agent-button-${provider ?? "claude"}`}
      // Only ever rendered while the column it opens is parked.
      aria-expanded={false}
      aria-label={label}
      title={label}
      onClick={onShow}
    >
      <span className="relative flex items-center text-pen">
        <HarnessIcon provider={provider} size={15} />
        <AgentStateDot className="absolute -bottom-0.5 -right-0.75" />
      </span>
      <span className="t-ui">{displayName}</span>
    </Pressable>
  );
}
