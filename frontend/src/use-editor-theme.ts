import { useEffect, useState } from "react";
import {
  APPEARANCE_CHANGED,
  interfacePreset,
  type CodeStyleChoice,
  type CodeStyleId,
  type EditorTheme,
  type Emphasis,
  type Keymap,
  type SpellingVariety,
  type SyntaxMode,
} from "./appearance";
import {
  codeStyleMetaOf,
  editorGroundModeOf,
  isCodeStyleChoice,
  isCodeStyleId,
  resolveCodeStyle,
} from "./code-styles";
import type { ThemeMode } from "./themes";

/** Whether the editor has been lit on its own terms, live.
 *
 *  Read off the root's `data-editor-theme`, which `applyAppearance` sets
 *  before the first paint, rather than held in the store: it is a
 *  preference of the machine rather than of the project, and routing it
 *  through the store would re-render every subscriber whenever it changed.
 */
export function useEditorTheme(): EditorTheme {
  const read = (): EditorTheme =>
    (document.documentElement.dataset.editorTheme as EditorTheme) ?? "match";
  const [theme, setTheme] = useState(read);
  useEffect(() => {
    const onChange = () => setTheme(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return theme;
}

export type ActiveEditorCodeStyle = {
  choice: CodeStyleChoice;
  active: CodeStyleId;
  groundMode: ThemeMode;
  isColour: boolean;
};

/** Resolved editor code display strategy and effective ground polarity, live. */
export function useEditorCodeStyle(): ActiveEditorCodeStyle {
  const read = (): ActiveEditorCodeStyle => {
    const ds = document.documentElement.dataset;
    const editorTheme: EditorTheme = ds.editorTheme === "white" ? "white" : "match";
    const preset = interfacePreset();
    const choice: CodeStyleChoice = isCodeStyleChoice(ds.codeStyleChoice)
      ? ds.codeStyleChoice
      : "auto";
    const active: CodeStyleId = isCodeStyleId(ds.codeStyle)
      ? ds.codeStyle
      : resolveCodeStyle(choice, preset, editorTheme);
    const groundMode: ThemeMode =
      ds.codeMode === "dark" || ds.codeMode === "light"
        ? ds.codeMode
        : editorGroundModeOf(preset, editorTheme);
    return {
      choice,
      active,
      groundMode,
      isColour: codeStyleMetaOf(active).colourful,
    };
  };
  const [state, setState] = useState(read);
  useEffect(() => {
    const onChange = () => setState(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return state;
}

/** Whether control sequences are coloured by family, live. */
export function useEditorSyntax(): SyntaxMode {
  const read = (): SyntaxMode =>
    document.documentElement.dataset.syntax === "subtle" ? "subtle" : "colour";
  const [mode, setMode] = useState(read);
  useEffect(() => {
    const onChange = () => setMode(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return mode;
}

/** Whether long lines wrap inside the editor viewport, live. On by default. */
export function useEditorWordWrap(): boolean {
  const read = () => document.documentElement.dataset.wordWrap !== "off";
  const [wrap, setWrap] = useState(read);
  useEffect(() => {
    const onChange = () => setWrap(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return wrap;
}

/** Whether commands are set heavier than the prose, live.  Read like the
 *  syntax mode, for the same reasons. */
export function useEditorEmphasis(): Emphasis {
  const read = (): Emphasis =>
    (document.documentElement.dataset.emphasis as Emphasis) ?? "bold";
  const [mode, setMode] = useState(read);
  useEffect(() => {
    const onChange = () => setMode(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return mode;
}

/** Which English the checker holds the prose to, live. */
export function useSpellingVariety(): SpellingVariety {
  const read = (): SpellingVariety => {
    const value = document.documentElement.dataset.spellingVariety;
    return value === "american" || value === "british" ? value : "follow";
  };
  const [variety, setVariety] = useState(read);
  useEffect(() => {
    const onChange = () => setVariety(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return variety;
}

/** Whether English spelling accepts the science vocabulary, live.  Read
 *  like the others; on unless the writer turned it off. */
export function useSpellingScience(): boolean {
  const read = () => document.documentElement.dataset.spellingScience !== "off";
  const [on, setOn] = useState(read);
  useEffect(() => {
    const onChange = () => setOn(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return on;
}

/** Whether the prose is spell checked, live.  Read like the others. */
export function useSpelling(): boolean {
  const read = () => document.documentElement.dataset.spelling === "on";
  const [on, setOn] = useState(read);
  useEffect(() => {
    const onChange = () => setOn(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return on;
}

/** Whether the prose is checked for grammar, live.  Read like the others. */
export function useGrammar(): boolean {
  const read = () => document.documentElement.dataset.grammar === "on";
  const [on, setOn] = useState(read);
  useEffect(() => {
    const onChange = () => setOn(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return on;
}

/** Whose keymap the editor answers to, live.  Read like the others. */
export function useKeymap(): Keymap {
  const read = (): Keymap => {
    const value = document.documentElement.dataset.keymap;
    return value === "vim" || value === "emacs" ? value : "default";
  };
  const [keymap, setKeymap] = useState(read);
  useEffect(() => {
    const onChange = () => setKeymap(read());
    window.addEventListener(APPEARANCE_CHANGED, onChange);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onChange);
  }, []);
  return keymap;
}
