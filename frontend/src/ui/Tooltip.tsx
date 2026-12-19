/** Place inside a control with aria-describedby pointing at this id.
 * Header controls point down. Settings and in-pane controls point up. */
export function Tooltip({ id, below, children }: { id: string; below?: boolean; children: string }) {
  return (
    <span id={id} className="nx-tip" role="tooltip" popover="manual" data-below={below || undefined}>
      <span>{children}</span>
    </span>
  );
}
