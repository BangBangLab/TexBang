import type { RefObject } from "react";
import { matchesChord } from "./actions";

export const readerBuildHint = {
  title: "Recompile this document (Ctrl+B)",
  "aria-keyshortcuts": "Control+B",
};

/** The reader and its sandboxed, same-origin paper have separate keyboard event paths. */
export function bindReaderBuildShortcut(doc: Document, button: RefObject<HTMLButtonElement | null>) {
  const onKey = (event: KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        !event.ctrlKey || event.metaKey || !matchesChord(event, "Mod-B")) return;
    // An element inside the paper belongs to a different window's HTMLElement class.
    const target = event.target as HTMLElement | null;
    if (target?.isContentEditable || target?.closest?.("input, textarea, select, [contenteditable]:not([contenteditable=false]), [role=textbox]")) return;
    const build = button.current;
    if (!build) return;
    event.preventDefault();
    if (!event.repeat && !build.disabled) build.click();
  };
  doc.addEventListener("keydown", onKey);
  return () => doc.removeEventListener("keydown", onKey);
}
