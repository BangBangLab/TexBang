/** A project file's absolute path, and putting text on the clipboard.
 *
 *  The path is the one on the machine running NextTex, which is where a
 *  terminal or an editor beside it would look: the project's folder, as
 *  the server reports it, joined with the tree's path. The tree speaks in
 *  forward slashes; a folder written with backslashes is a Windows one,
 *  and its paths are given back in its own separator.
 */
export function absolutePath(root: string, path: string): string {
  if (!root) return path;
  const windows = root.includes("\\") && !root.includes("/");
  const sep = windows ? "\\" : "/";
  const base = root.replace(/[\\/]+$/, "");
  const rest = path.replace(/^[\\/]+/, "");
  if (!rest) return base || sep;
  return `${base}${sep}${windows ? rest.replace(/\//g, "\\") : rest}`;
}

/** Put `text` on the clipboard, true when it got there.
 *
 *  The Clipboard API exists only in a secure context, and an install
 *  reached over plain http on a tailnet or LAN address is not one, so a
 *  hidden off-screen textarea + `execCommand("copy")` stays as the fallback,
 *  optionally restoring keyboard focus afterward. */
export async function copyText(
  text: string,
  options?: { restoreFocus?: () => void },
): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Refused or insecure context: try the off-screen textarea fallback below.
  }
  if (typeof document === "undefined" || !document.body) return false;
  const previousFocus =
    document.activeElement instanceof HTMLElement && document.activeElement !== document.body
      ? document.activeElement
      : null;
  const box = document.createElement("textarea");
  box.value = text;
  box.setAttribute("readonly", "");
  box.setAttribute("aria-hidden", "true");
  box.style.position = "fixed";
  box.style.top = "0";
  box.style.left = "-9999px";
  box.style.opacity = "0";
  box.style.pointerEvents = "none";
  document.body.append(box);
  box.focus({ preventScroll: true });
  box.select();
  box.setSelectionRange(0, text.length);
  try {
    return typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    return false;
  } finally {
    box.remove();
    if (options?.restoreFocus) {
      options.restoreFocus();
    } else if (previousFocus && previousFocus.isConnected) {
      previousFocus.focus({ preventScroll: true });
    }
  }
}
