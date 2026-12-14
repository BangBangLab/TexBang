import { useEffect, useState } from "react";
import {
  interfacePreset,
  interfaceTheme,
  resolveEditorCodeStyle,
  subscribeAppearance,
  type ActiveEditorCodeStyle,
  type EditorTheme,
  type Emphasis,
  type Keymap,
  type SpellingVariety,
  type SyntaxMode,
  type Theme,
  type ThemePresetId,
} from "./appearance";

export type { ActiveEditorCodeStyle };

/** Subscribe to a derived slice of `document.documentElement.dataset` updated
 *  on `APPEARANCE_CHANGED`, preserving referential equality when unchanged. */
export function useAppearanceSelector<T>(
  read: () => T,
  equals: (a: T, b: T) => boolean = Object.is,
): T {
  const [value, setValue] = useState<T>(read);
  useEffect(() => {
    const sync = () => {
      const next = read();
      setValue((prev) => (equals(prev, next) ? prev : next));
    };
    return subscribeAppearance(sync);
  }, []);
  return value;
}

const sameCodeStyle = (a: ActiveEditorCodeStyle, b: ActiveEditorCodeStyle): boolean =>
  a.choice === b.choice &&
  a.active === b.active &&
  a.groundMode === b.groundMode &&
  a.isColour === b.isColour;

/** Live interface theme (`light` or `dark`). */
export function useInterfaceTheme(): Theme {
  return useAppearanceSelector(interfaceTheme);
}

/** Live interface theme preset id. */
export function useInterfacePreset(): ThemePresetId {
  return useAppearanceSelector(interfacePreset);
}

/** Whether the editor has been lit on its own terms, live. */
export function useEditorTheme(): EditorTheme {
  return useAppearanceSelector(
    (): EditorTheme => (document.documentElement.dataset.editorTheme as EditorTheme) ?? "match",
  );
}

/** Resolved editor code display strategy and effective ground polarity, live. */
export function useEditorCodeStyle(): ActiveEditorCodeStyle {
  return useAppearanceSelector(resolveEditorCodeStyle, sameCodeStyle);
}

/** Whether control sequences are coloured by family, live. */
export function useEditorSyntax(): SyntaxMode {
  return useAppearanceSelector((): SyntaxMode =>
    document.documentElement.dataset.syntax === "subtle" ? "subtle" : "colour",
  );
}

/** Whether long lines wrap inside the editor viewport, live. On by default. */
export function useEditorWordWrap(): boolean {
  return useAppearanceSelector(() => document.documentElement.dataset.wordWrap !== "off");
}

/** Whether commands are set heavier than the prose, live. */
export function useEditorEmphasis(): Emphasis {
  return useAppearanceSelector(
    (): Emphasis => (document.documentElement.dataset.emphasis as Emphasis) ?? "bold",
  );
}

/** Which English the checker holds the prose to, live. */
export function useSpellingVariety(): SpellingVariety {
  return useAppearanceSelector((): SpellingVariety => {
    const value = document.documentElement.dataset.spellingVariety;
    return value === "american" || value === "british" ? value : "follow";
  });
}

/** Whether English spelling accepts the science vocabulary, live. */
export function useSpellingScience(): boolean {
  return useAppearanceSelector(() => document.documentElement.dataset.spellingScience !== "off");
}

/** Whether the prose is spell checked, live. */
export function useSpelling(): boolean {
  return useAppearanceSelector(() => document.documentElement.dataset.spelling === "on");
}

/** Whether the prose is checked for grammar, live. */
export function useGrammar(): boolean {
  return useAppearanceSelector(() => document.documentElement.dataset.grammar === "on");
}

/** Whose keymap the editor answers to, live. */
export function useKeymap(): Keymap {
  return useAppearanceSelector((): Keymap => {
    const value = document.documentElement.dataset.keymap;
    return value === "vim" || value === "emacs" ? value : "default";
  });
}
