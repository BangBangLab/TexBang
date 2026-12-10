import type { ReactNode } from "react";
import { ChevronLeftIcon, ChevronRightIcon, ChevronUpIcon } from "../ui/icons";
import { Pressable } from "../ui/controls";
import { foldTransition, type Fold } from "../motion";
import { usePick } from "../i18n";

/** Where a folded vertical pane's strip sits in the row, sized by the pane's fold. */
export function StripSlot({ fold, name, children }: { fold: Fold; name: string; children: ReactNode }) {
  const wide = fold === "closing" || fold === "closed" || fold === "entering";
  return (
    <div
      data-testid={`strip-slot-${name}`}
      className={`flex shrink-0 overflow-hidden ${wide ? "w-7" : "w-0"}`}
      style={{ transition: foldTransition(fold, "width") }}
      inert={fold !== "closed"}
      aria-hidden={fold !== "closed" || undefined}
    >
      {fold === "open" ? null : children}
    </div>
  );
}

/** Where a folded bottom-docked terminal's horizontal strip sits (VS Code-style). */
export function BottomStripSlot({ fold, name, children }: { fold: Fold; name: string; children: ReactNode }) {
  const tall = fold === "closing" || fold === "closed" || fold === "entering";
  return (
    <div
      data-testid={`strip-slot-${name}`}
      className={`flex w-full shrink-0 overflow-hidden ${tall ? "h-7" : "h-0"}`}
      style={{ transition: foldTransition(fold, "height") }}
      inert={fold !== "closed"}
      aria-hidden={fold !== "closed" || undefined}
    >
      {fold === "open" ? null : children}
    </div>
  );
}

/** A collapsed pane leaves a strip behind, so it is obvious that something
 *  is folded away and obvious how to get it back. */
export default function Collapsed({
  label,
  side,
  onExpand,
  mark,
  shows = label.toLowerCase(),
  testid,
}: {
  label: string;
  side: "left" | "right" | "bottom";
  onExpand: () => void;
  shows?: string;
  mark?: ReactNode;
  testid?: string;
}) {
  const t = usePick();
  const actionLabel = t(`展开${shows}`, `Show ${shows}`);
  if (side === "bottom") {
    return (
      <Pressable
        className="nx-arrive group flex h-7 w-full shrink-0 items-center gap-2 border-t border-line bg-surface-2 px-3 transition-colors duration-[var(--dur-quick)] hover:bg-surface-3"
        onClick={onExpand}
        data-testid={testid ?? `collapsed-${label.toLowerCase()}`}
        title={actionLabel}
        aria-label={actionLabel}
      >
        <span className="text-ink-3 group-hover:text-ink">
          <ChevronUpIcon size={14} />
        </span>
        {mark}
        <span className="t-meta whitespace-nowrap text-ink-3 group-hover:text-ink">
          {label}
        </span>
      </Pressable>
    );
  }
  return (
    <Pressable
      className="nx-arrive group flex w-7 shrink-0 flex-col items-center gap-2 bg-surface-2 pt-2.5 transition-colors duration-[var(--dur-quick)] hover:bg-surface-3"
      onClick={onExpand}
      data-testid={testid ?? `collapsed-${label.toLowerCase()}`}
      title={actionLabel}
      aria-label={actionLabel}
    >
      <span className="text-ink-3 group-hover:text-ink">
        {side === "left" ? <ChevronRightIcon size={14} /> : <ChevronLeftIcon size={14} />}
      </span>
      {mark}
      <span
        className="t-meta whitespace-nowrap text-ink-3 group-hover:text-ink"
        style={{ writingMode: "vertical-rl" }}
      >
        {label}
      </span>
    </Pressable>
  );
}
