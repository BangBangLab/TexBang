/** Clipboard & OSC 52 helpers for interactive sandboxed CLI terminals (`HarnessTerminal`).
 *
 *  Solves two browser-vs-TUI mismatches cleanly:
 *  1. Outbound copy: modern TUIs (CodeX, Claude Code, Agy) copy text by emitting
 *     OSC 52 (`ESC ] 52 ; c ; <base64> BEL/ST`), which xterm.js ignores unless
 *     an OSC 52 parser handler is registered. We decode UTF-8 base64 safely and
 *     write to the browser clipboard (with execCommand fallback and focus restore).
 *  2. Inbound paste: sending raw `0x16` (`Ctrl+V`) to a headless sandboxed PTY
 *     makes TUIs try to open a non-existent host X11/Wayland clipboard. Instead,
 *     paste shortcuts stay in the browser: plain text goes through `term.paste`
 *     (bracketed paste), and pasted/dropped images upload into the project's
 *     `.nexttex/attachments/` folder and paste their sandbox absolute path so
 *     CodeX, Claude Code, and Agy attach them natively as multimodal images.
 */

const IMAGE_MIME_EXT: Record<string, string> = {
  "image/png": "png",
  "image/jpeg": "jpg",
  "image/webp": "webp",
  "image/gif": "gif",
  "image/bmp": "bmp",
  "image/tiff": "tif",
  "image/svg+xml": "svg",
  "image/heic": "heic",
  "image/heif": "heif",
  "image/avif": "avif",
};

export function isMacPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  const raw = navigator.platform || navigator.userAgent || "";
  return /mac|iphone|ipad|ipod/i.test(raw);
}

/** Decode an xterm.js OSC 52 payload (`<selection>;<base64>`) into UTF-8 text.
 *
 *  Returns `null` for read queries (`?`), empty payloads, or malformed base64.
 */
export function parseOsc52(data: string): string | null {
  const sep = data.indexOf(";");
  if (sep < 0) return null;
  const rawPayload = data.slice(sep + 1).trim();
  if (!rawPayload || rawPayload === "?") return null;

  let b64 = rawPayload.replace(/\s+/g, "").replace(/-/g, "+").replace(/_/g, "/");
  const rem = b64.length % 4;
  if (rem === 1) return null;
  if (rem === 2) b64 += "==";
  else if (rem === 3) b64 += "=";

  try {
    const binary = atob(b64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    const text = new TextDecoder("utf-8").decode(bytes);
    return text.length > 0 ? text : null;
  } catch {
    return null;
  }
}

function namedImageFile(file: File, index: number): File {
  const trimmed = (file.name || "").trim();
  if (trimmed && /\.[a-z0-9]{2,5}$/i.test(trimmed)) {
    return file;
  }
  const mime = (file.type || "image/png").split(";")[0].trim().toLowerCase();
  const ext = IMAGE_MIME_EXT[mime] || "png";
  const suffix = index > 0 ? `-${index + 1}` : "";
  return new File([file], `clipboard-image${suffix}.${ext}`, {
    type: file.type || "image/png",
  });
}

/** Extract pasted or dropped image files from a browser `DataTransfer`. */
export function extractImageFiles(data: DataTransfer | null | undefined): File[] {
  if (!data) return [];
  const out: File[] = [];

  if (data.items && data.items.length > 0) {
    for (let i = 0; i < data.items.length; i += 1) {
      const item = data.items[i];
      if (item.kind !== "file") continue;
      if (!item.type || !item.type.toLowerCase().startsWith("image/")) continue;
      const file = item.getAsFile();
      if (file) out.push(namedImageFile(file, out.length));
    }
  }

  if (out.length === 0 && data.files && data.files.length > 0) {
    for (let i = 0; i < data.files.length; i += 1) {
      const file = data.files[i];
      if (!file.type || !file.type.toLowerCase().startsWith("image/")) continue;
      out.push(namedImageFile(file, out.length));
    }
  }

  return out;
}

/** Format an uploaded attachment's sandbox absolute path for bracketed paste.
 *
 *  CodeX, Claude Code, and Agy detect drag-and-drop / bracketed-pasted image
 *  paths directly when spaces and parentheses are backslash-escaped.
 */
export function formatPastedImagePath(absPath: string): string {
  return absPath.trim().replace(/[ ()]/g, "\\$&");
}

/** Whether a keyboard event in the terminal should copy selected text instead
 *  of being forwarded to the PTY. Plain `Ctrl+C` without a selection stays
 *  `false` so `SIGINT` (`0x03`) continues working normally. */
export function isTerminalCopyShortcut(
  ev: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey">,
  hasSelection: boolean,
  isMac: boolean,
): boolean {
  const key = (ev.key || "").toLowerCase();
  if (key !== "c" || ev.altKey) return false;
  if (ev.ctrlKey && ev.shiftKey && !ev.metaKey) return true;
  if (isMac && ev.metaKey && !ev.ctrlKey && !ev.shiftKey) return true;
  if (ev.ctrlKey && !ev.shiftKey && !ev.metaKey && hasSelection) return true;
  return false;
}

export type PasteShortcutMode = "none" | "native" | "native-with-fallback" | "clipboard-api";

/** Classify paste shortcuts so `xterm.js` never emits raw `0x16` (`^V`) into
 *  headless TUIs (which otherwise trigger X11 clipboard errors). */
export function classifyTerminalPasteShortcut(
  ev: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey">,
  isMac: boolean,
): PasteShortcutMode {
  const key = (ev.key || "").toLowerCase();
  if (key !== "v" || ev.altKey) return "none";
  if (isMac) {
    if (ev.metaKey && !ev.ctrlKey && !ev.shiftKey) return "native";
    // Many TUIs instruct users to press Ctrl+V to paste images; macOS browsers
    // do not fire a native `paste` event for Ctrl+V, so read via Clipboard API.
    if (ev.ctrlKey && !ev.metaKey && !ev.shiftKey) return "clipboard-api";
    return "none";
  }
  if (ev.ctrlKey && !ev.metaKey) {
    return ev.shiftKey ? "native-with-fallback" : "native";
  }
  return "none";
}

/** Copy text to the user's clipboard while preserving terminal keyboard focus.
 *
 *  Tries the async Clipboard API first (best on HTTPS), then falls back to a
 *  hidden off-screen `<textarea>` with `execCommand("copy")` (for HTTP / LAN
 *  or relaxed contexts). Returns `true` only if a copy call actually succeeded.
 */
export async function copyToClipboardPreservingFocus(
  text: string,
  restoreFocus?: () => void,
): Promise<boolean> {
  if (!text) return false;
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to execCommand fallback below.
  }

  if (typeof document === "undefined" || !document.body) return false;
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
  let ok = false;
  try {
    ok = typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    ok = false;
  } finally {
    box.remove();
    restoreFocus?.();
  }
  return ok;
}

/** Read images or plain text programmatically from the browser Clipboard API. */
export async function readClipboardPayload(): Promise<{ images: File[]; text: string }> {
  const images: File[] = [];
  let text = "";
  if (typeof navigator === "undefined" || !navigator.clipboard) {
    return { images, text };
  }

  if (typeof navigator.clipboard.read === "function") {
    try {
      const items = await navigator.clipboard.read();
      for (const item of items) {
        const imgType = item.types.find((type) => type.toLowerCase().startsWith("image/"));
        if (imgType) {
          const blob = await item.getType(imgType);
          const ext = IMAGE_MIME_EXT[imgType.toLowerCase()] || "png";
          const suffix = images.length > 0 ? `-${images.length + 1}` : "";
          images.push(new File([blob], `clipboard-image${suffix}.${ext}`, { type: imgType }));
        }
      }
      if (images.length > 0) {
        return { images, text: "" };
      }
      for (const item of items) {
        if (item.types.includes("text/plain")) {
          const blob = await item.getType("text/plain");
          text = await blob.text();
          if (text) return { images, text };
        }
      }
    } catch {
      // Permission denied or unsupported `read()`; fall back to `readText()`.
    }
  }

  if (typeof navigator.clipboard.readText === "function") {
    try {
      text = await navigator.clipboard.readText();
    } catch {
      text = "";
    }
  }

  return { images, text };
}
