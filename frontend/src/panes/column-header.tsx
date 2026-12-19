import type { ReactNode } from "react";
import { usePick } from "../i18n";
import { IconButton } from "../ui/Button";
import { Heading, Pressable } from "../ui/controls";
import { ChevronDownIcon, ChevronLeftIcon, ChevronRightIcon } from "../ui/icons";

/** The Agent terminal pane header row: title (with optional brand mark) at the
 *  left, actions in the middle/right, and fold + optional top-right controls at
 *  the far right. */
export function ColumnHeader({
  title,
  titleIcon,
  leading,
  onBack,
  backLabel,
  backTestid,
  onFold,
  foldDirection = "right",
  children,
  trailing,
  testid,
  onClick,
  onTitle,
  titleLabel,
}: {
  title?: string;
  /** Optional brand icon rendered inside the agent title button. */
  titleIcon?: ReactNode;
  /** Optional custom leading strip (used by Chat's multi-window AgentTabBar). */
  leading?: ReactNode;
  /** The title is a control: inside a project it is how the sheet that
   *  chooses the writing agent is reached. */
  onTitle?: () => void;
  titleLabel?: string;
  onBack?: () => void;
  backLabel?: string;
  backTestid?: string;
  onFold?: () => void;
  /** Direction the fold chevron points (`right` when docked right, `down` when docked bottom). */
  foldDirection?: "right" | "down";
  /** What sits between the title and the buttons. */
  children?: ReactNode;
  /** Top-right controls mounted at the far end of the column header. */
  trailing?: ReactNode;
  testid?: string;
  onClick?: (event: React.MouseEvent<HTMLDivElement>) => void;
}) {
  const t = usePick();
  return (
    <div className="nx-column-head" data-testid={testid} onClick={onClick}>
      {onBack ? (
        <IconButton label={backLabel ?? t("返回", "Back")} data-testid={backTestid} onClick={onBack}>
          <ChevronLeftIcon />
        </IconButton>
      ) : null}
      {leading ? (
        leading
      ) : onTitle ? (
        <Heading level={2} className="shrink-0">
          <Pressable
            type="button"
            className="nx-column-agent"
            aria-label={titleLabel}
            title={titleLabel}
            data-testid="agent-open"
            onClick={onTitle}
          >
            {titleIcon}
            <span>{title}</span>
            <ChevronDownIcon size={11} />
          </Pressable>
        </Heading>
      ) : (
        <Heading level={2} className="mr-2 min-w-0 truncate" title={title}>{title}</Heading>
      )}
      <div className="nx-column-actions">
        {children}
        {onFold ? (
          <IconButton label={t("收起此面板", "Fold this panel away")} onClick={onFold}>
            {foldDirection === "down" ? <ChevronDownIcon /> : <ChevronRightIcon />}
          </IconButton>
        ) : null}
      </div>
      {trailing}
    </div>
  );
}
