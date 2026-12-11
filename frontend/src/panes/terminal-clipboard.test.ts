// @vitest-environment jsdom
import { describe, expect, test } from "vitest";
import {
  classifyTerminalPasteShortcut,
  extractImageFiles,
  formatPastedImagePath,
  isTerminalCopyShortcut,
  parseOsc52,
} from "./terminal-clipboard";

function toBase64Utf8(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

describe("terminal-clipboard helpers", () => {
  test("parseOsc52 decodes UTF-8 Chinese, LaTeX, URL-safe base64, and rejects queries", () => {
    const sample = "你好 TexBang！\\frac{1}{2}\n第二行 🚀";
    const b64 = toBase64Utf8(sample);
    expect(parseOsc52(`c;${b64}`)).toBe(sample);
    expect(parseOsc52(`;${b64}`)).toBe(sample);
    // URL-safe base64 without padding and with embedded line wrap.
    const urlSafe = b64.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    expect(parseOsc52(`c;${urlSafe.slice(0, 8)}\n${urlSafe.slice(8)}`)).toBe(sample);

    // Security: never answer OSC 52 read queries (`?`) or empty/malformed payloads.
    expect(parseOsc52("c;?")).toBeNull();
    expect(parseOsc52("c;")).toBeNull();
    expect(parseOsc52("no-semicolon")).toBeNull();
    expect(parseOsc52("c;@@@")).toBeNull();
  });

  test("formatPastedImagePath preserves clean paths and escapes spaces", () => {
    expect(formatPastedImagePath("/proj/.nexttex/attachments/2026-12-11-abc.png")).toBe(
      "/proj/.nexttex/attachments/2026-12-11-abc.png",
    );
    expect(formatPastedImagePath("/home/user/My Paper/.nexttex/attachments/a.png")).toBe(
      "/home/user/My\\ Paper/.nexttex/attachments/a.png",
    );
  });

  test("extractImageFiles extracts pasted image items and assigns extensioned names", () => {
    const png = new File([new Uint8Array([137, 80, 78, 71])], "", { type: "image/png" });
    const txt = new File(["hello"], "note.txt", { type: "text/plain" });
    const fakeTransfer = {
      items: [
        { kind: "file", type: "text/plain", getAsFile: () => txt },
        { kind: "file", type: "image/png", getAsFile: () => png },
      ],
      files: [],
    } as unknown as DataTransfer;

    const extracted = extractImageFiles(fakeTransfer);
    expect(extracted).toHaveLength(1);
    expect(extracted[0].name).toBe("clipboard-image.png");
    expect(extracted[0].type).toBe("image/png");
  });

  test("copy shortcuts copy when selected while preserving Ctrl+C SIGINT without selection", () => {
    const ctrlC = { key: "c", ctrlKey: true, shiftKey: false, metaKey: false, altKey: false };
    const ctrlShiftC = { key: "C", ctrlKey: true, shiftKey: true, metaKey: false, altKey: false };
    const cmdC = { key: "c", ctrlKey: false, shiftKey: false, metaKey: true, altKey: false };

    expect(isTerminalCopyShortcut(ctrlC, false, false)).toBe(false);
    expect(isTerminalCopyShortcut(ctrlC, true, false)).toBe(true);
    expect(isTerminalCopyShortcut(ctrlShiftC, false, false)).toBe(true);
    expect(isTerminalCopyShortcut(cmdC, false, true)).toBe(true);
    expect(isTerminalCopyShortcut(cmdC, false, false)).toBe(false);
  });

  test("paste shortcuts never fall through to raw 0x16 on Windows, Linux, or macOS", () => {
    const ctrlV = { key: "v", ctrlKey: true, shiftKey: false, metaKey: false, altKey: false };
    const ctrlShiftV = { key: "V", ctrlKey: true, shiftKey: true, metaKey: false, altKey: false };
    const cmdV = { key: "v", ctrlKey: false, shiftKey: false, metaKey: true, altKey: false };
    const plainV = { key: "v", ctrlKey: false, shiftKey: false, metaKey: false, altKey: false };

    expect(classifyTerminalPasteShortcut(ctrlV, false)).toBe("native");
    expect(classifyTerminalPasteShortcut(ctrlShiftV, false)).toBe("native-with-fallback");
    expect(classifyTerminalPasteShortcut(cmdV, true)).toBe("native");
    expect(classifyTerminalPasteShortcut(ctrlV, true)).toBe("clipboard-api");
    expect(classifyTerminalPasteShortcut(plainV, false)).toBe("none");
  });
});
