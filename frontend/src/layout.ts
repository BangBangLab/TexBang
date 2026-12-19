/** Pane widths are measured in shell pixels, including at non-default UI zoom. */

/** Rail and chat are pixel widths; `editor` is a fraction of the pair. */
export type Widths = { rail: number; editor: number; chat: number };

/** The pane minimums, in shell pixels.  The panes carry these in CSS too,
 *  and the drag has to know them or it computes ratios the layout cannot
 *  honour. */
export const MIN_EDITOR = 420;
export const MIN_PDF = 320;
export const MIN_RAIL = 180;
/** The activity bar, always on screen at the left. */
export const BAR = 44;
export const MIN_CHAT = 320;
export const MAX_CHAT_PERCENT = 80;

export function chatBounds(viewport: number) {
  const max = Math.max(0, viewport * MAX_CHAT_PERCENT / 100);
  return { min: Math.min(MIN_CHAT, max), max };
}

/** A narrow overlay uses the visible space beside the bar. Keep the stored
 * desktop width so returning to a larger window restores the same drawer. */
export function drawerWidth(saved: number, viewport: number): number {
  return Math.min(saved, Math.max(0, viewport - BAR));
}

/** The narrowest shell this layout claims to be.
 *
 *  Below it the panes stop being arranged and start being crushed: this is a
 *  two pane editor with a third pane for an agent, and there is a width at
 *  which that is not a layout but a concession.  Saying the number out loud
 *  is what lets the frame scroll instead of clip, so a narrow window is
 *  awkward rather than broken.
 */
export const MIN_SHELL = 720;

/** The widths at which the arrangement changes.
 *
 *  Shell units rather than viewport pixels: the interface size is a `zoom`,
 *  so at 150 per cent a 1600 pixel window is a 1067 pixel shell and reaches
 *  these the way a smaller window would.
 */
export const BREAKPOINTS = {
  /** Below this the chat stops being a docked column and overlays instead. */
  narrow: 1400,
  /** Below this the drawer overlays the panes instead of taking a column;
   *  the activity bar stays. */
  rail: 1100,
  /** Below this the source and the preview take turns rather than splitting
   *  a space too small for either. */
  tight: 900,
  /** Below this the projects screen is a phone: its rail becomes a strip
   *  and the ways in open as a drawer.  The same number as `MIN_SHELL`,
   *  and deliberately so: the width at which the editor stops claiming to
   *  be a layout is the width at which the screen before it stops being
   *  two columns. */
  phone: MIN_SHELL,
};

export function breakpoints(width: number): {
  narrow: boolean;
  tight: boolean;
  phone: boolean;
} {
  return {
    narrow: width < BREAKPOINTS.narrow,
    tight: width < BREAKPOINTS.tight,
    phone: width < BREAKPOINTS.phone,
  };
}

export function minPairFor(folded: { editor: boolean; pdf: boolean }): number {
  return (folded.editor ? 0 : MIN_EDITOR) + (folded.pdf ? 0 : MIN_PDF);
}

/** Reserve the folded strip or the source/preview divider as well as the panes. */
export function workspaceMinimum(folded: { editor: boolean; pdf: boolean }): number {
  return minPairFor(folded) + (folded.editor || folded.pdf ? 28 : 1);
}

/** Fit a stored preference without overwriting it on a resize or a zoom.
 *  The right column can cover the workspace once the middle panes have
 *  reached their minimums. The left drawer still stops at that limit. */
export function clampWidths(current: Widths, viewport: number, workspace: number): Widths {
  const { min, max } = chatBounds(viewport);
  const chat = Math.min(max, Math.max(min, current.chat));
  const rail = viewport < BREAKPOINTS.rail
    ? current.rail
    : Math.min(current.rail, Math.max(MIN_RAIL, viewport - BAR - 1 - workspace));
  return { ...current, rail, chat };
}

export type Divider = "rail" | "split" | "chat";

export function dragBounds(
  which: Divider,
  room: { pair: number; anchorWidth: number; minPair: number; viewport: number },
): { min: number; max: number } {
  if (which === "chat") return chatBounds(room.viewport);
  if (which === "split") {
    return {
      min: MIN_EDITOR,
      max: Math.max(room.pair - MIN_PDF, MIN_EDITOR),
    };
  }
  const slack = Math.max(room.pair - room.minPair, 0);
  return {
    min: MIN_RAIL,
    max: Math.max(Math.min(400, room.anchorWidth + slack), MIN_RAIL),
  };
}

export type Folded = { rail: boolean; editor: boolean; pdf: boolean; chat: boolean };

/** Folding a pane, with the rule that one of the two middle panes stays open.
 *
 *  Otherwise a writer can fold the source and then the preview and be left
 *  looking at the shell's own background, with no obvious way back.
 */
export function nextFolded(current: Folded, pane: keyof Folded): Folded {
  const next = { ...current, [pane]: !current[pane] };
  if (pane === "editor" && next.editor) next.pdf = false;
  if (pane === "pdf" && next.pdf) next.editor = false;
  return next;
}
