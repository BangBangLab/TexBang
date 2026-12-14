/** Theme, interface size and editor text size: everything about how the app
 *  looks that the person using it gets to choose.
 *
 *  All three are stamped on the document before React renders, so no frame
 *  is ever painted at the wrong size or in the wrong theme.  All three are
 *  global rather than per project, because a person's eyes do not change
 *  between documents.
 */

import {
  DEFAULT_LIGHT_PRESET,
  defaultPresetFor,
  isThemePreset,
  themeMetaOf,
  themeModeOf,
  type ThemeMode,
  type ThemePresetId,
} from "./themes";
import {
  codeStyleMetaOf,
  editorGroundModeOf,
  isCodeStyleChoice,
  isCodeStyleId,
  resolveCodeStyle,
  type CodeStyleChoice,
  type CodeStyleId,
} from "./code-styles";
import { readStored, writeStored } from "./remember";

export type Theme = ThemeMode;
export type { ThemePresetId, CodeStyleChoice, CodeStyleId };

/** The ground the editor draws its page on.
 *
 *  `match` follows the theme: the dark surface in the dark theme, the
 *  cool white in the light one.  `white` is exactly #FFFFFF, the white
 *  PDF.js paints the typeset page in, for the writer who has only ever
 *  composed on white; a dark shell can hold a white page.  It is not a
 *  separate palette but the light palette with its four surfaces moved up
 *  (see styles.css), which is why the syntax highlighting comes with it.
 *
 *  There were six: the proofing grey and the dark surface as choices in
 *  the other theme, and a warm and a cool white beside the plain one.  The
 *  visual overhaul cut them to these two at the writer's request, because
 *  shades of white were more to hold in mind than they were worth; a
 *  stored value naming a retired ground reads as `match`. */
export type EditorTheme = "match" | "white";

/** The grounds, in the order the settings offer them. */
export const EDITOR_GROUNDS: EditorTheme[] = ["match", "white"];

/** Whether control sequences are told apart by colour.
 *
 *  `subtle` is the original look and stays the default: weight and italics
 *  alone, because the rendered page sits two panes away and a rainbow of
 *  token colours beside it makes the source the louder object.  `colour`
 *  gives each family of command -- sectioning, environments, mathematics,
 *  citations, preamble -- its own hue, which is what makes a long file
 *  skimmable for the shape of the document rather than its words. */
export type SyntaxMode = "subtle" | "colour";

/** Whether a control sequence is set heavier than the prose around it.
 *
 *  `bold` is what the editor always did and stays the default: in the
 *  subtle look weight is the one thing that tells `\section` from a word.
 *  `plain` sets commands at the prose's own weight, for a writer who finds
 *  a page of bold backslashes loud; a plain command then takes a quiet
 *  colour instead, or it would vanish into the sentence. */
export type Emphasis = "bold" | "plain";

/** Where the CLI coding agent terminal docks inside a project workspace.
 *  `right` docks it as a full-height column on the right; `bottom` docks it
 *  under the editor and preview in a VS Code-style bottom terminal layout. */
export type TerminalPosition = "right" | "bottom";

/** How many device pixels the preview draws a page with.
 *
 *  The page is rasterised at the device ratio times the interface scale, so
 *  a retina screen or a scaled-up interface already costs several times the
 *  pixels of an ordinary one, and that is where the work is.  `balanced` is
 *  what this pane always did and stays the default.  `faster` caps it, which
 *  matters on a laptop battery and on a tablet; `sharper` oversamples, which
 *  keeps text crisp when a reader zooms in on a figure. */
export type { PreviewQuality } from "./panes/pdf-raster";

export type Appearance = {
  theme: Theme;
  /** Which of the 16 curated palettes (12 light + 4 dark) is active. */
  preset: ThemePresetId;
  /** Interface size as a percentage.  100 is the size everything was drawn at. */
  scale: number;
  /** Editor text size in CSS pixels. */
  editor: number;
  /** Editor text weight, as a CSS font weight.
   *
   *  What the writer asked for, not what is drawn: a light page adds a step
   *  to it, because dark type on a bright ground looks thinner than light
   *  type on a dark one at the same weight.  That compensation lives in the
   *  palette -- `--nx-editor-weight-lift` in styles.css -- so it follows the
   *  page the editor is actually lit on rather than the theme the app is in,
   *  and it is why this control is named for its steps rather than
   *  numbered: the number would be true on one ground and wrong on four. */
  weight: number;
  /** Whether the editor is lit on its own terms. */
  editorTheme: EditorTheme;
  /** Whether control sequences are coloured by family (derived from `codeStyle`). */
  syntax: SyntaxMode;
  /** Selected code display strategy (`auto` follows the active theme's curated default). */
  codeStyle: CodeStyleChoice;
  /** Whether structural commands are set heavier than the prose. */
  emphasis: Emphasis;
  /** Whether long lines wrap inside the editor viewport (on by default). */
  wordWrap: boolean;
  /** How many device pixels the preview draws a page with. */
  preview: import("./panes/pdf-raster").PreviewQuality;
  /** Whether the prose is spell checked.
   *
   *  Off by default, and deliberately: it downloads a word list, and until
   *  a writer has told it about the vocabulary of their own subject it has
   *  something to say about a great many correctly spelled words. */
  spelling: boolean;
  /** Which English the checker holds the prose to.  `follow` is the
   *  default and means what the open document's own preamble says, from
   *  its babel or polyglossia options, and when it says nothing, both
   *  spellings of every word: half the literature a thesis cites is
   *  American, and an underline under every `colour` teaches people to
   *  ignore underlines.  Choosing a variety tightens it, so the other
   *  spelling is flagged. */
  spellingVariety: SpellingVariety;
  /** Whether English spelling accepts the science vocabulary too, the
   *  words of papers the everyday list lacks.  On by default: they are
   *  what a writer here writes, and a checker that underlines "enthalpy"
   *  is one that gets switched off. */
  spellingScience: boolean;
  /** Whether the prose is checked for grammar and style, by Harper, in
   *  the browser. Off by default, for the reason spelling is, and because
   *  its WebAssembly is sixteen megabytes fetched on first use. English
   *  only. */
  grammar: boolean;
  /** Whose fingers the editor answers to.  `default` is CodeMirror's own
   *  keymap and costs nothing; `vim` and `emacs` are fetched the first
   *  time they are chosen, and each has its undo rebound to the shared
   *  document's, the constraint `docs/architecture.md` records. */
  keymap: Keymap;
  /** Whether the editor shows a card when the pointer rests on something
   *  in the source: an equation typeset, a table drawn, a figure's picture,
   *  what a reference points at, a citation's record, an input's file.
   *  One switch for all of them, kept apart from the choice of kinds
   *  below so that "not now" is one gesture and the kinds come back as
   *  they were. */
  hover: boolean;
  /** Which kinds of card show while `hover` is on.  Every kind is on
   *  until a writer turns one off, which they do for a reason of their
   *  own: the formula card in the way while editing maths, the picture
   *  card too large.  The choice also reaches inside a reference's card,
   *  which draws the figure, table or equation it points at only while
   *  that thing's own kind is on. */
  hoverKinds: Record<HoverKind, boolean>;
  /** Where the coding agent CLI terminal docks: right column or VS Code-style bottom panel. */
  terminalPosition: TerminalPosition;
};

export type SpellingVariety = "follow" | "american" | "british";
export type Keymap = "default" | "vim" | "emacs";
/** The kinds of hover card the editor draws, in the order the settings
 *  sheet lists them. */
export type HoverKind = "maths" | "tables" | "figures" | "refs" | "cites" | "files";
export const HOVER_KINDS: HoverKind[] = ["maths", "tables", "figures", "refs", "cites", "files"];

/** The steps the two size controls offer.  Discrete stops rather than a
 *  continuous range: there is no useful difference between 112% and 114%,
 *  and a stepper is a control you can hit without aiming. */
export const SCALES = [90, 100, 110, 125, 150];
export const EDITOR_SIZES = [12, 13.5, 15, 17, 19, 21];
/** Three weights, and three is the whole range there is room for.
 *
 *  The monospace face is five static weights rather than a variable one, so
 *  the steps are 100 apart or they are nothing; a light page spends one of
 *  them before the writer sees it; and a control sequence is set 200 above
 *  the prose.  So the top stop here is already 600 prose and a command at
 *  the 700 ceiling on a white page, and a fourth at 600 would put 700 prose
 *  there -- a face with its counters filling in, under a command that can no
 *  longer outweigh it.  These three reach 300 to 600 for the prose and 500
 *  to 700 for a command, which is the whole of the usable range. */
export const EDITOR_WEIGHTS = [300, 400, 500];

/** What each weight is called in the settings sheet.  Relative names, like
 *  the preview quality's, rather than the absolute ones the two size rows
 *  use: "Regular" would be a lie on four of the six editor grounds, where
 *  the palette has already added a step to it.  Lighter and heavier than
 *  the default is all a writer needs to be told, and all that is true. */
export const WEIGHT_NAMES: Record<number, string> = {
  300: "Lighter",
  400: "Normal",
  // "Heavier", as the settings sheet's segments read on the direction
  // page: the pair of "Lighter", where "Bolder" was the pair of nothing.
  500: "Heavier",
};

export const DEFAULTS: Appearance = {
  theme: "light", preset: DEFAULT_LIGHT_PRESET, scale: 100, editor: 13.5, editorTheme: "match",
  weight: 400, syntax: "colour", codeStyle: "auto", emphasis: "bold", wordWrap: true, preview: "balanced",
  spelling: false, spellingVariety: "follow", spellingScience: true, grammar: false, keymap: "default",
  hover: true,
  hoverKinds: { maths: true, tables: true, figures: true, refs: true, cites: true, files: true },
  terminalPosition: "right",
};

const KEYS = {
  theme: "nexttex.theme",
  preset: "texbang.preset",
  lastLightPreset: "texbang.preset.light",
  lastDarkPreset: "texbang.preset.dark",
  scale: "nexttex.ui.scale",
  editor: "nexttex.editor.size",
  editorTheme: "nexttex.editor.theme",
  weight: "nexttex.editor.weight",
  syntax: "nexttex.editor.syntax",
  codeStyle: "texbang.editor.codeStyle",
  emphasis: "nexttex.editor.emphasis",
  wordWrap: "texbang.editor.wordWrap",
  preview: "nexttex.preview.quality",
  spelling: "nexttex.editor.spelling",
  spellingVariety: "nexttex.editor.spelling.variety",
  spellingScience: "nexttex.editor.spelling.science",
  grammar: "nexttex.editor.grammar",
  keymap: "nexttex.editor.keymap",
  hover: "nexttex.editor.hover",
  hoverKinds: "nexttex.editor.hover.hidden",
  terminalPosition: "texbang.terminal.position",
};

/** Re-exported from `remember.ts` so every `localStorage` access shares one door. */
export { readStored, writeStored };

function preferredPresetFor(mode: Theme): ThemePresetId {
  const key = mode === "dark" ? KEYS.lastDarkPreset : KEYS.lastLightPreset;
  const saved = readStored(key);
  return isThemePreset(saved) && themeModeOf(saved) === mode ? saved : defaultPresetFor(mode);
}

function storedTheme(): Theme {
  const value = readStored(KEYS.theme);
  if (value === "light" || value === "dark") return value;
  const preset = readStored(KEYS.preset);
  if (isThemePreset(preset)) return themeModeOf(preset);
  return DEFAULTS.theme;
}

function storedPreset(mode: Theme): ThemePresetId {
  const value = readStored(KEYS.preset);
  if (isThemePreset(value) && themeModeOf(value) === mode) return value;
  return preferredPresetFor(mode);
}

export function interfaceTheme(): Theme {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export function interfacePreset(): ThemePresetId {
  const value = document.documentElement.dataset.preset;
  if (isThemePreset(value)) return value;
  return defaultPresetFor(interfaceTheme());
}

function applyInterfaceTheme(theme: Theme, preset: ThemePresetId): void {
  const root = document.documentElement;
  const resolved = themeModeOf(preset) === theme ? preset : preferredPresetFor(theme);
  if (root.dataset.theme === theme && root.dataset.preset === resolved) return;
  root.dataset.theme = theme;
  root.dataset.preset = resolved;
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (meta) {
    const computed = getComputedStyle(root).getPropertyValue("--surround").trim();
    meta.content = computed || themeMetaOf(resolved).surround;
  }
}

let liveAppearance: Appearance | null = null;
let storagePersisted = true;

/** Return the active in-memory appearance when `localStorage` is blocked,
 *  falling back to `storedAppearance()` when storage is writable. */
export function currentAppearance(): Appearance {
  if (!storagePersisted && liveAppearance !== null) {
    return {
      ...liveAppearance,
      hoverKinds: { ...liveAppearance.hoverKinds },
      theme: interfaceTheme(),
      preset: interfacePreset(),
    };
  }
  return storedAppearance();
}

/** Switch directly to any of the 16 curated presets and persist it. */
export function applyThemePreset(preset: ThemePresetId): void {
  const mode = themeModeOf(preset);
  applyAppearance({ ...currentAppearance(), theme: mode, preset });
}

function stampCodeStyle(
  root: HTMLElement,
  preset: ThemePresetId,
  editorTheme: EditorTheme,
  rawChoice: CodeStyleChoice,
): { codeChoice: CodeStyleChoice; activeCodeStyle: CodeStyleId; activeSyntax: SyntaxMode; groundMode: Theme } {
  const codeChoice: CodeStyleChoice = isCodeStyleChoice(rawChoice)
    ? rawChoice
    : DEFAULTS.codeStyle;
  const activeCodeStyle = resolveCodeStyle(codeChoice, preset, editorTheme);
  const activeSyntax: SyntaxMode = codeStyleMetaOf(activeCodeStyle).colourful ? "colour" : "subtle";
  const groundMode = editorGroundModeOf(preset, editorTheme);
  root.dataset.editorTheme = editorTheme;
  root.dataset.codeStyleChoice = codeChoice;
  root.dataset.codeStyle = activeCodeStyle;
  root.dataset.codeMode = groundMode;
  root.dataset.syntax = activeSyntax;
  return { codeChoice, activeCodeStyle, activeSyntax, groundMode };
}

/** A standalone reader stays in step when another window changes the interface. */
export function syncInterfaceTheme(event: StorageEvent): void {
  if (
    event.key !== KEYS.theme
    && event.key !== KEYS.preset
    && event.key !== KEYS.editorTheme
    && event.key !== KEYS.codeStyle
    && event.key !== KEYS.syntax
    && event.key !== null
  ) {
    return;
  }
  const fresh = storedAppearance();
  const root = document.documentElement;
  const nextStyle = resolveCodeStyle(fresh.codeStyle, fresh.preset, fresh.editorTheme);
  const nextSyntax: SyntaxMode = codeStyleMetaOf(nextStyle).colourful ? "colour" : "subtle";
  const nextGround = editorGroundModeOf(fresh.preset, fresh.editorTheme);
  if (
    interfaceTheme() === fresh.theme
    && interfacePreset() === fresh.preset
    && root.dataset.editorTheme === fresh.editorTheme
    && root.dataset.codeStyleChoice === fresh.codeStyle
    && root.dataset.codeStyle === nextStyle
    && root.dataset.codeMode === nextGround
    && root.dataset.syntax === nextSyntax
  ) {
    return;
  }
  applyInterfaceTheme(fresh.theme, fresh.preset);
  stampCodeStyle(root, fresh.preset, fresh.editorTheme, fresh.codeStyle);
  window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED));
}

/** The nearest stop to a number, so a stored value from an older ladder --
 *  or a hand-edited one -- lands somewhere sensible instead of nowhere. */
export function nearest(value: number, steps: number[]): number {
  return steps.reduce((best, step) =>
    Math.abs(step - value) < Math.abs(best - value) ? step : best,
  );
}

/** The size the gutter numbers its lines at: 0.82 of the text, to the
 *  nearest whole pixel.  The ratio is the one the design has always
 *  specified; the rounding is what stops it landing between pixels. */
export function gutterSize(editor: number): number {
  return Math.round(editor * 0.82);
}

export function step(value: number, steps: number[], by: 1 | -1): number {
  const index = steps.indexOf(nearest(value, steps));
  return steps[Math.min(Math.max(index + by, 0), steps.length - 1)];
}

export function storedAppearance(): Appearance {
  const scale = Number(readStored(KEYS.scale));
  const editor = Number(readStored(KEYS.editor));
  const editorTheme = readStored(KEYS.editorTheme);
  const weight = Number(readStored(KEYS.weight));
  const rawCodeStyle = readStored(KEYS.codeStyle);
  const emphasis = readStored(KEYS.emphasis);
  const wordWrap = readStored(KEYS.wordWrap);
  const preview = readStored(KEYS.preview);
  const spelling = readStored(KEYS.spelling);
  const spellingVariety = readStored(KEYS.spellingVariety);
  const spellingScience = readStored(KEYS.spellingScience);
  const grammar = readStored(KEYS.grammar);
  const keymap = readStored(KEYS.keymap);
  const hover = readStored(KEYS.hover);
  const hoverKinds = readStored(KEYS.hoverKinds);
  const terminalPosition = readStored(KEYS.terminalPosition);
  const theme = storedTheme();
  const preset = storedPreset(theme);
  const resolvedEditorTheme: EditorTheme =
    editorTheme === "white" ? "white" : DEFAULTS.editorTheme;
  const rawSyntax = readStored(KEYS.syntax);
  const codeStyle: CodeStyleChoice = isCodeStyleChoice(rawCodeStyle)
    ? rawCodeStyle
    : rawCodeStyle === null && rawSyntax === "subtle"
      ? "subtle"
      : DEFAULTS.codeStyle;
  const activeStyle = resolveCodeStyle(codeStyle, preset, resolvedEditorTheme);
  const syntax: SyntaxMode = codeStyleMetaOf(activeStyle).colourful ? "colour" : "subtle";
  return {
    theme,
    preset,
    scale: scale ? nearest(scale, SCALES) : DEFAULTS.scale,
    editor: editor ? nearest(editor, EDITOR_SIZES) : DEFAULTS.editor,
    // A retired ground (light, dark, warm, cool) reads as the default.
    editorTheme: resolvedEditorTheme,
    weight: weight ? nearest(weight, EDITOR_WEIGHTS) : DEFAULTS.weight,
    syntax,
    codeStyle,
    emphasis: emphasis === "plain" ? "plain" : DEFAULTS.emphasis,
    wordWrap: wordWrap !== "off",
    preview:
      preview === "faster" || preview === "sharper" || preview === "balanced"
        ? preview
        : DEFAULTS.preview,
    spelling: spelling === "on",
    grammar: grammar === "on",
    spellingVariety:
      spellingVariety === "american" || spellingVariety === "british"
        ? spellingVariety
        : DEFAULTS.spellingVariety,
    spellingScience: spellingScience !== "off",
    keymap: keymap === "vim" || keymap === "emacs" ? keymap : DEFAULTS.keymap,
    hover: hover !== "off",
    // The stored value lists the kinds turned off, so a kind this build
    // adds is on for a writer who chose before it existed, which is what
    // every kind is until somebody turns it off; a name a later build
    // retires is dropped rather than kept.  No key at all and an empty
    // one both mean every kind on.
    hoverKinds: kindsRecord(hoverCardsFrom(hoverKinds ?? "")),
    terminalPosition: terminalPosition === "bottom" ? "bottom" : DEFAULTS.terminalPosition,
  };
}

/** The record from the set of kinds turned off. */
function kindsRecord(off: Set<HoverKind>): Record<HoverKind, boolean> {
  const record = {} as Record<HoverKind, boolean>;
  for (const kind of HOVER_KINDS) record[kind] = !off.has(kind);
  return record;
}

/** The kinds named in a stored or stamped list, in either separator, with
 *  a name that is not a kind dropped.  An absent value (`undefined`, the
 *  attribute not there) means every kind, because that is what a page
 *  has before `applyAppearance` runs and what a test's bare document
 *  has; an empty string means none, which is what the switch off stamps.
 *  (Storage lists the kinds turned off and reads the set the other way
 *  round, so there an absent key and an empty one agree.) */
export function hoverCardsFrom(value: string | null | undefined): Set<HoverKind> {
  if (value === undefined || value === null) return new Set(HOVER_KINDS);
  const on = new Set<HoverKind>();
  for (const name of value.split(/[\s,]+/)) {
    if ((HOVER_KINDS as string[]).includes(name)) on.add(name as HoverKind);
  }
  return on;
}

/** Which hover cards the editor may draw right now, read off the root at
 *  the moment of the hover.  A live read rather than an editor
 *  reconfiguration: the hover source runs on every hover anyway, and the
 *  language compartment it lives in is never reconfigured, so the setting
 *  takes effect on the next hover with no compartment to dispatch. */
export function hoverCards(): Set<HoverKind> {
  return hoverCardsFrom(document.documentElement.dataset.hoverCards);
}

export function applyAppearance(appearance: Appearance): void {
  const root = document.documentElement;
  const resolvedPreset =
    themeModeOf(appearance.preset) === appearance.theme
      ? appearance.preset
      : preferredPresetFor(appearance.theme);
  applyInterfaceTheme(appearance.theme, resolvedPreset);

  const factor = appearance.scale / 100;
  // `zoom` on #root rather than a wrapper inside App: #root is the parent of
  // every view, including the loading, sign-in and project-list screens that
  // return early and never reach the editor shell.  One line covers all of
  // them.
  const shell = document.getElementById("root");
  if (shell) (shell.style as unknown as { zoom: string }).zoom = String(factor);
  // Also published as a variable, because measuring code has to undo it --
  // see `viewport.ts`.
  root.style.setProperty("--nx-ui-scale", String(factor));
  root.style.setProperty("--nx-editor-size", `${appearance.editor}px`);
  // The gutter is a fixed ratio of the text it numbers, and the ratio used
  // to be applied in CSS, which put its line numbers at 11.07px at the
  // default size and at a fraction of a pixel at every other stop on the
  // ladder as well.  A glyph set at a fractional size has its stems laid
  // across pixel boundaries and comes out soft, which on a bright page is
  // exactly the complaint this was found chasing.  Rounded here rather than
  // with CSS `round()` so there is no feature to fall off, and because a
  // whole number is easier to assert than a calc.
  root.style.setProperty("--nx-editor-gutter", `${gutterSize(appearance.editor)}px`);
  // The weight the writer chose.  What the editor sets its text in is this
  // plus the page's own lift, added in CSS rather than here, because the
  // editor can be lit on a different palette from the app around it and
  // only the stylesheet knows which one is in force inside that pane.
  root.style.setProperty("--nx-editor-weight", String(appearance.weight));
  // Published on the root so the editor pane can read it without a prop
  // reaching four components deep, and so it is in place before the first
  // paint rather than one frame after it.
  const { codeChoice, activeSyntax } = stampCodeStyle(
    root,
    resolvedPreset,
    appearance.editorTheme,
    appearance.codeStyle,
  );
  root.dataset.emphasis = appearance.emphasis;
  root.dataset.wordWrap = appearance.wordWrap ? "on" : "off";
  // On the root so the preview can read it without a prop, the same way the
  // editor reads its theme.  Deliberately not in the pre-paint script in
  // index.html: that script exists because a theme applied one frame late is
  // a visible flash, and nothing rasterises a page before React mounts, so a
  // third blocking read on the boot path would buy nothing and can throw.
  root.dataset.previewQuality = appearance.preview;
  root.dataset.spelling = appearance.spelling ? "on" : "off";
  root.dataset.spellingVariety = appearance.spellingVariety;
  root.dataset.spellingScience = appearance.spellingScience ? "on" : "off";
  root.dataset.grammar = appearance.grammar ? "on" : "off";
  root.dataset.keymap = appearance.keymap;
  // The kinds that are on, space separated, or nothing at all while the
  // switch is off; `math-hover.ts` reads it at the moment of the hover.
  const kindsOn = HOVER_KINDS.filter((kind) => appearance.hoverKinds[kind]);
  root.dataset.hoverCards = appearance.hover ? kindsOn.join(" ") : "";
  root.dataset.terminalPosition = appearance.terminalPosition;

  const wrotePreset = writeStored(KEYS.preset, resolvedPreset);
  writeStored(KEYS.theme, appearance.theme);
  writeStored(
    appearance.theme === "dark" ? KEYS.lastDarkPreset : KEYS.lastLightPreset,
    resolvedPreset,
  );
  writeStored(KEYS.scale, String(appearance.scale));
  writeStored(KEYS.editor, String(appearance.editor));
  writeStored(KEYS.editorTheme, appearance.editorTheme);
  writeStored(KEYS.weight, String(appearance.weight));
  writeStored(KEYS.syntax, activeSyntax);
  writeStored(KEYS.codeStyle, codeChoice);
  writeStored(KEYS.emphasis, appearance.emphasis);
  writeStored(KEYS.wordWrap, appearance.wordWrap ? "on" : "off");
  writeStored(KEYS.preview, appearance.preview);
  writeStored(KEYS.spelling, appearance.spelling ? "on" : "off");
  writeStored(KEYS.spellingVariety, appearance.spellingVariety);
  writeStored(KEYS.spellingScience, appearance.spellingScience ? "on" : "off");
  writeStored(KEYS.grammar, appearance.grammar ? "on" : "off");
  writeStored(KEYS.keymap, appearance.keymap);
  writeStored(KEYS.hover, appearance.hover ? "on" : "off");
  writeStored(KEYS.hoverKinds, HOVER_KINDS.filter((kind) => !appearance.hoverKinds[kind]).join(","));
  writeStored(KEYS.terminalPosition, appearance.terminalPosition);

  liveAppearance = {
    ...appearance,
    preset: resolvedPreset,
    codeStyle: codeChoice,
    syntax: activeSyntax,
    hoverKinds: { ...appearance.hoverKinds },
  };
  storagePersisted = wrotePreset;

  // The preview draws to a canvas whose backing store is sized for the
  // scale in force when it was drawn, so it has to be told rather than left
  // to notice.  An event rather than a callback: the change can come from
  // the popover or from ctrl-wheel over the editor, and neither knows the
  // preview exists.
  window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED));
}

export const APPEARANCE_CHANGED = "nexttex:appearance";

export function subscribeAppearance(listener: () => void): () => void {
  window.addEventListener(APPEARANCE_CHANGED, listener);
  return () => window.removeEventListener(APPEARANCE_CHANGED, listener);
}

export type ActiveEditorCodeStyle = {
  choice: CodeStyleChoice;
  active: CodeStyleId;
  groundMode: Theme;
  isColour: boolean;
};

/** Resolve the live editor code display strategy and effective ground polarity. */
export function resolveEditorCodeStyle(): ActiveEditorCodeStyle {
  const ds = document.documentElement.dataset;
  const editorTheme: EditorTheme = ds.editorTheme === "white" ? "white" : "match";
  const preset = interfacePreset();
  const choice: CodeStyleChoice = isCodeStyleChoice(ds.codeStyleChoice)
    ? ds.codeStyleChoice
    : "auto";
  const active: CodeStyleId = isCodeStyleId(ds.codeStyle)
    ? ds.codeStyle
    : resolveCodeStyle(choice, preset, editorTheme);
  const groundMode: Theme =
    ds.codeMode === "dark" || ds.codeMode === "light"
      ? ds.codeMode
      : editorGroundModeOf(preset, editorTheme);
  return {
    choice,
    active,
    groundMode,
    isColour: codeStyleMetaOf(active).colourful,
  };
}

export function isDefault(appearance: Appearance): boolean {
  return (
    appearance.theme === DEFAULTS.theme &&
    appearance.preset === DEFAULTS.preset &&
    appearance.scale === DEFAULTS.scale &&
    appearance.editor === DEFAULTS.editor &&
    appearance.editorTheme === DEFAULTS.editorTheme &&
    appearance.weight === DEFAULTS.weight &&
    appearance.codeStyle === DEFAULTS.codeStyle &&
    appearance.emphasis === DEFAULTS.emphasis &&
    appearance.wordWrap === DEFAULTS.wordWrap &&
    appearance.preview === DEFAULTS.preview &&
    appearance.spelling === DEFAULTS.spelling &&
    appearance.spellingVariety === DEFAULTS.spellingVariety &&
    appearance.spellingScience === DEFAULTS.spellingScience &&
    appearance.grammar === DEFAULTS.grammar &&
    // The keymap was left out when it was added, so Reset this
    // computer's choices was disabled for a writer whose only choice was
    // Vim, though pressing it would have reset the keymap too.
    appearance.keymap === DEFAULTS.keymap &&
    appearance.hover === DEFAULTS.hover &&
    HOVER_KINDS.every((kind) => appearance.hoverKinds[kind] === DEFAULTS.hoverKinds[kind]) &&
    appearance.terminalPosition === DEFAULTS.terminalPosition
  );
}
