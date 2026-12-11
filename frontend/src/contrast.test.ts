import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, test } from "vitest";
import {
  DARK_PRESETS,
  DEFAULT_DARK_PRESET,
  DEFAULT_LIGHT_PRESET,
  LIGHT_PRESETS,
  THEME_PRESETS,
  type ThemeMeta,
} from "./themes";
import {
  CODE_STYLE_IDS,
  GROUND_CODE_POLICIES,
  type CodeStyleId,
} from "./code-styles";

// Read off disk rather than imported: `?raw` hands back what Tailwind has
// already processed, and what is being checked here is what somebody wrote.
const HERE = dirname(fileURLToPath(import.meta.url));
const CSS = readFileSync(
  join(HERE, "styles.css"),
  "utf-8",
);

/** Whether the text in this app can actually be read.
 *
 *  This has now been got wrong twice and caught by eye both times, which is
 *  not a method.  The palette is parsed straight out of styles.css and every
 *  pairing the app really uses is measured against WCAG 2.1: 4.5:1 for
 *  ordinary text, 3:1 for anything large or for a border that only has to be
 *  seen rather than read.
 */

function palette(block: string): Record<string, string> {
  const start = CSS.indexOf(block);
  if (start < 0) throw new Error(`no such block in styles.css: ${block}`);
  const body = CSS.slice(start, CSS.indexOf("}", start));
  const found: Record<string, string> = {};
  for (const [, name, value] of body.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})/g)) {
    found[name] = value;
  }
  return found;
}

function selectorOf(preset: ThemeMeta): string {
  if (preset.id === DEFAULT_LIGHT_PRESET) return ".nx-theme-light {";
  if (preset.id === DEFAULT_DARK_PRESET) return ".nx-theme-dark {";
  return `.nx-preset-${preset.id} {`;
}

// The class half of each selector, because the palettes are shared with the
// editor's own scope and the theme gallery's mini-WebUI thumbnails.
const LIGHT = palette(".nx-theme-light {");
const DARK = palette(".nx-theme-dark {");
const PRESET_TOKENS: Record<string, Record<string, string>> = Object.fromEntries(
  THEME_PRESETS.map((preset) => [preset.id, palette(selectorOf(preset))]),
);

/** The three paper grounds, composed the way the browser composes them.
 *
 *  Each is applied *together with* `.nx-theme-light` and moves only the four
 *  surfaces, so measuring the block on its own would measure four hexes in
 *  isolation and certify nothing.  Spreading it over the light palette is
 *  what a writer actually looks at.  They are listed here rather than left
 *  out because the failure this file exists to prevent is a palette nobody
 *  measured: a block the test was never told about is not caught by the
 *  `no such block` throw, it is simply never checked. */
const ground = (block: string) => ({ ...LIGHT, ...palette(block) });
const WHITE = ground(".nx-theme-white {");

function channel(hex: string, index: number): number {
  const value = parseInt(hex.slice(1 + index * 2, 3 + index * 2), 16) / 255;
  return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  return (
    0.2126 * channel(hex, 0) + 0.7152 * channel(hex, 1) + 0.0722 * channel(hex, 2)
  );
}

function contrast(a: string, b: string): number {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
}

/** Which token sits on which, curated from the app rather than generated.
 *
 *  A grep for every `color` and `background` in the same rule invents pairs
 *  that never meet on screen and misses the ones composed across two rules,
 *  so this is a list somebody has to keep -- and having to keep it is the
 *  point: adding a colour means saying where it is allowed to go.
 */
const BODY_TEXT: [string, string][] = [
  ["ink", "surface"],
  ["ink", "surface-2"],
  ["ink", "surface-3"],
  ["ink", "surround"],
  ["ink-3", "surround"],
  ["ink-2", "surround"],
  ["ink-2", "surface"],
  ["ink-2", "surface-2"],
  ["ink-2", "surface-3"],
  ["ink-3", "surface"],
  ["ink-3", "surface-2"],
  ["ink-3", "surface-3"],
  ["pen", "surface"],
  ["pen", "surface-2"],
  ["pen", "surface-3"],
  ["pen", "surround"],
  ["hint", "surface"],
  ["hint", "surface-2"],
  ["error", "surface"],
  ["error", "surface-2"],
  // The band and the feet are on the surround, and a tab's error count
  // and the strip's "references pending" are written there in these two.
  ["error", "surround"],
  ["warn", "surround"],
  ["warn", "surface"],
  ["warn", "surface-2"],
  ["ok", "surface"],
  ["ok", "surface-2"],
  // The label on a filled button follows the active palette.
  ["on-pen", "pen"],
];

/** The five command families, which have to be told apart from one another
 *  as well as read against the page. */
const SYNTAX = ["syn-structure", "syn-env", "syn-math", "syn-preamble", "syn-cite"];

/** The quiet sixth: what a command outside the five families is set in when
 *  the writer has turned the weight off.  Held to the same floor against the
 *  page and the same distance from the prose, but deliberately *below* the
 *  families' chroma floor, because it has to say "a command" and never
 *  "which kind"; it still needs enough chroma to not be a grey, or it would
 *  read as a disabled word rather than a coloured one. */
const COMMAND = "syn-command";

/** Every selector in styles.css that is handed a set of surfaces.
 *
 *  This list is the actual guard, and it is worth being clear about why the
 *  rest of the file was not one.  `palette()` throws when it cannot find a
 *  block it was told to look for, which catches a palette that is *renamed
 *  or removed*.  It cannot catch the opposite and more likely mistake: a
 *  palette that is *added* and never mentioned here, which is measured by
 *  nothing, fails nothing, and is free to drift.  That is exactly what
 *  happened to the duplicated dark palette under `prefers-color-scheme`,
 *  and the comment recording it sits in styles.css to this day.
 *
 *  So the test below works the other way round: it finds every block in the
 *  stylesheet that declares a `--surface`, and fails if the set of
 *  selectors is not this one.  Adding a fourth paper breaks it until the
 *  paper is added to `describe.each` too, which is the intended way to find
 *  out. */
const MEASURED = [
  ":root",
  `.nx-preset-${DEFAULT_LIGHT_PRESET}`,
  ".nx-theme-light",
  ':root[data-theme="dark"]',
  `.nx-preset-${DEFAULT_DARK_PRESET}`,
  ".nx-theme-dark",
  ...THEME_PRESETS.filter(
    (preset) => preset.id !== DEFAULT_LIGHT_PRESET && preset.id !== DEFAULT_DARK_PRESET,
  ).flatMap((preset) => [`:root[data-preset="${preset.id}"]`, `.nx-preset-${preset.id}`]),
  ".nx-theme-white",
];

/** The stylesheet with its comments taken out.
 *
 *  Necessary rather than tidy: this file's comments are prose, prose has
 *  commas in it, and a selector list is split on commas.  Scanning the
 *  commented source produced a list of palette "selectors" that included
 *  half a sentence about hover-capable pointers. */
const BARE = CSS.replace(/\/\*[\s\S]*?\*\//g, "");

test("every palette in styles.css is one this file measures", () => {
  const declared = new Set<string>();
  for (const [, prelude, body] of BARE.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    if (!/--surface:\s*#/.test(body)) continue;
    // Everything between the previous rule's brace and this one's is the
    // prelude, which for the first rule in the file also contains every
    // @import above it. The selector list is whatever follows the last
    // semicolon.
    const selectors = prelude.split(";").pop() ?? "";
    for (const selector of selectors.split(",")) {
      const trimmed = selector.trim();
      if (trimmed) declared.add(trimmed);
    }
  }
  expect([...declared].sort()).toEqual([...MEASURED].sort());
});

test("no palette shadows the sizes appearance.ts sets on the root", () => {
  // --nx-ui-scale, --nx-editor-size and --nx-editor-weight live in a `:root`
  // block of their own, deliberately: every palette here is also handed to a
  // subtree, and redeclaring them inside one would shadow what appearance.ts
  // writes on the root, so the editor would quietly stop answering the
  // text-size control for anyone who had chosen a ground.
  //
  // --nx-editor-weight-*lift* is the opposite and belongs in the palettes:
  // it is what this palette adds to the writer's choice, not the choice.
  // The `\s*:` is what keeps the two apart here.
  for (const [, prelude, body] of BARE.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    if (!/--surface:\s*#/.test(body)) continue;
    expect(body, `a palette (${prelude.trim().slice(-40)}) redeclares a size`)
      .not.toMatch(/--nx-(ui-scale|editor-size|editor-weight)\s*:/);
  }
});

/** Everything that has to hold for a palette a person can actually be
 *  looking at.  The three papers are in here as well as the two themes,
 *  and today they pass by inheritance: a paper redefines its surfaces,
 *  --ink-3 and --line, and takes every accent and every syntax family from
 *  the light palette unchanged.  That is exactly why they belong here.  A
 *  paper that reaches for one more token -- a warmer --syn-preamble on book
 *  paper is the obvious temptation -- is measured by nothing otherwise, and
 *  the list above only forces a new paper to be *named* here, not checked. */
/** The band across the top of the workspace, the activity bar and the
 *  feet under the columns are on --surround, and only --ink and --ink-2
 *  are certified on it (the pairs above).  So the components that draw
 *  them may not write the third ink: a `text-ink-3` in one of them would
 *  put small text under 4.5:1 in the light theme, which is how the
 *  projects screen once did exactly that. */
test("the band and the feet write only the first two inks", () => {
  const band = [
    "panes/PaneHeader.tsx", "panes/TabStrip.tsx", "panes/tab-overflow.tsx",
    "panes/Status.tsx", "panes/column-header.tsx",
  ];
  for (const file of band) {
    const source = readFileSync(join(HERE, file), "utf8");
    expect(source, file).not.toMatch(/text-ink-3/);
  }
  const pdf = readFileSync(join(HERE, "panes/Pdf.tsx"), "utf8");
  const footer = pdf.slice(pdf.indexOf('data-testid="preview-footer"'));
  const opening = footer.slice(0, footer.indexOf(">"));
  expect(opening).toMatch(/text-ink-2/);
  expect(opening).not.toMatch(/text-ink-3/);
  // The preview's own words while there is no page, "Typesetting." and
  // the rest, sit on the field, which is the surround: in the third ink
  // they measured 4.39:1 in the light theme, found by the review's axe
  // sweep once it stopped skipping (Q-056).
  for (const line of pdf.match(/<p className="t-display[^"]*">/g) ?? []) {
    expect(line).not.toMatch(/text-ink-3/);
  }
  const css = CSS;
  const head = css.slice(css.indexOf(".nx-column-head {"), css.indexOf(".nx-column-head {") + 400);
  expect(head).not.toMatch(/--ink-3/);
});

const PALETTES: readonly [string, Record<string, string>][] = [
  ...THEME_PRESETS.map((preset): [string, Record<string, string>] => [
    `${preset.id} (${preset.mode})`,
    PRESET_TOKENS[preset.id],
  ]),
  ["white page", WHITE],
];

describe.each(PALETTES)("%s theme", (_name, tokens) => {
  test("every token the palette names is defined", () => {
    for (const name of ["ink", "ink-2", "ink-3", "pen", "hint", "error", "warn",
                        "ok", "surround", "surface", "surface-2", "surface-3", "control-line",
                        ...SYNTAX]) {
      expect(tokens[name], name).toMatch(/^#[0-9a-fA-F]{6}$/);
    }
  });

  test.each(BODY_TEXT)("%s on %s is readable", (ink, ground) => {
    const ratio = contrast(tokens[ink], tokens[ground]);
    expect(
      Number(ratio.toFixed(2)),
      `--${ink} on --${ground} is ${ratio.toFixed(2)}:1`,
    ).toBeGreaterThanOrEqual(4.5);
  });

  test.each(["surface", "surface-2", "surround"])("input borders are visible on %s", (ground) => {
    expect(contrast(tokens["control-line"], tokens[ground])).toBeGreaterThanOrEqual(3);
  });

  test.each(SYNTAX)("%s on the page clears the syntax floor", (name) => {
    const ratio = contrast(tokens[name], tokens["surface"]);
    expect(
      Number(ratio.toFixed(2)),
      `--${name} on --surface is ${ratio.toFixed(2)}:1`,
    ).toBeGreaterThanOrEqual(4.5);
  });
});

test("every block that moves an ink moves what is derived from it", () => {
  // R-109. A custom property whose value contains `var()` is substituted
  // where it is declared, not where it is used. `--line` is `color-mix`
  // over `--ink-3` and is declared once, on `:root`, so a block that gives
  // the element a different `--ink-3` inherits a `--line` already computed
  // from the old one. Every border, separator and drag handle in the light
  // theme's then-dark chrome was drawn at about half the contrast of the
  // same chrome in a whole-dark theme, on the identical background.
  //
  // Nothing here can measure that, because `color-mix` is not resolvable
  // without a browser and this file works on hexes. What it can hold is
  // the rule: a block that moves the ingredient moves the mixture.
  const DERIVED: Record<string, string[]> = {
    "ink-3": ["line"],
    pen: ["pen-wash"],
    hint: ["hint-wash"],
  };
  // Every selector that declares any of the ingredients, `:root` included.
  const blocks = [...CSS.matchAll(/(^|\n)([^\n{}]+)\{([^}]*)\}/g)]
    .map((match) => ({ selector: match[2].trim(), body: match[3] }))
    .filter((block) => !block.selector.startsWith("@"));

  const missing: string[] = [];
  for (const { selector, body } of blocks) {
    for (const [ingredient, mixtures] of Object.entries(DERIVED)) {
      if (!new RegExp(`--${ingredient}:\\s*#`).test(body)) continue;
      for (const mixture of mixtures) {
        if (body.includes(`--${mixture}:`)) continue;
        missing.push(`${selector} moves --${ingredient} and not --${mixture}`);
      }
    }
  }

  expect(missing.join("\n")).toBe("");
});

test("the dark theme redefines every colour the light one names", () => {
  // Only the colours: the derived tokens (--line, the washes, the shadows)
  // are either color-mix over these or deliberately different, and a colour
  // that exists only in one theme is the classic unreadable-artifact bug.
  const colours = [
    "surround", "surface", "surface-2", "surface-3",
    "ink", "ink-2", "ink-3", "pen", "on-pen", "hint", "error", "warn", "ok", "control-line",
    ...SYNTAX,
  ];
  for (const name of colours) {
    expect(DARK[name], `--${name} is not redefined for the dark theme`)
      .toBeDefined();
    expect(DARK[name]).not.toBe(LIGHT[name]);
  }
});

// ---------------------------------------------------------------------------
// Structure, not just readability
//
// Everything above passed while the light theme had two inks pretending to
// be three, a 44-point canyon between the frame and the panes, and -- in
// dark -- two accents at the same luminance eight degrees apart in hue.
// Three audits went past all of it, because a contrast ratio cannot see any
// of it.  These are the assertions that can.

/** CIE L*, which is how far apart two greys look rather than how far apart
 *  their luminances are.  A 3.5-point gap is invisible; 8 is a step. */
function lightness(hex: string): number {
  const y = luminance(hex);
  return y > 216 / 24389 ? 116 * y ** (1 / 3) - 16 : (24389 / 27) * y;
}

/** OKLCh chroma and hue, which is where the accents have to be separated
 *  because in a light theme their lightness is spoken for. */
function oklch(hex: string): { chroma: number; hue: number } {
  const lin = (i: number) => channel(hex, i);
  const [r, g, b] = [lin(0), lin(1), lin(2)];
  const cbrt = (x: number) => Math.cbrt(x);
  const l = cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  const a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s;
  const bb = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s;
  return {
    chroma: Math.hypot(a, bb),
    hue: ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360,
  };
}

const ACCENTS = ["pen", "hint", "error", "warn", "ok"];

describe.each(PALETTES)("%s theme structure", (_name, tokens) => {
  test("secondary and tertiary text are visibly different", () => {
    const gap = Math.abs(lightness(tokens["ink-2"]) - lightness(tokens["ink-3"]));
    expect(Number(gap.toFixed(1)), `--ink-2 to --ink-3 is ${gap.toFixed(1)} L*`)
      .toBeGreaterThanOrEqual(8);
  });

  test("no accent is so grey that its hue cannot be read", () => {
    for (const name of ACCENTS) {
      const { chroma } = oklch(tokens[name]);
      expect(Number(chroma.toFixed(3)), `--${name} chroma is ${chroma.toFixed(3)}`)
        .toBeGreaterThanOrEqual(0.07);
    }
  });

  test("no two accents are the same colour", () => {
    // In hue, because lightness is not available as a separator: the 4.5:1
    // rule on --surface-2 caps every light accent at about 0.11 luminance,
    // so they are all within seven L* of one another by construction.
    const hues = ACCENTS.map((name) => ({ name, ...oklch(tokens[name]) })).sort(
      (a, b) => a.hue - b.hue,
    );
    for (let i = 0; i < hues.length; i += 1) {
      const here = hues[i];
      const next = hues[(i + 1) % hues.length];
      const gap = (next.hue - here.hue + 360) % 360;
      expect(
        Number(gap.toFixed(1)),
        `--${here.name} and --${next.name} are ${gap.toFixed(1)}° apart`,
      ).toBeGreaterThanOrEqual(35);
    }
  });
});

describe.each(PALETTES)("%s theme syntax families", (_name, tokens) => {
  test("no two families are the same colour", () => {
    // Colouring the source is only worth doing if the colours mean
    // something, and five hues nobody can tell apart mean nothing.  The
    // threshold is lower than the accents' 35 degrees because there are
    // five of these on an arc that has to dodge blue -- --pen means the
    // agent touched this line, and a heading must never be mistaken for it.
    const hues = SYNTAX.map((name) => ({ name, ...oklch(tokens[name]) })).sort(
      (a, b) => a.hue - b.hue,
    );
    for (let i = 0; i < hues.length - 1; i += 1) {
      const gap = hues[i + 1].hue - hues[i].hue;
      expect(
        Number(gap.toFixed(1)),
        `--${hues[i].name} and --${hues[i + 1].name} are ${gap.toFixed(1)}° apart`,
      ).toBeGreaterThanOrEqual(40);
    }
  });

  test("no family is too dark for anyone to see what colour it is", () => {
    // Two palettes went out with muddy light-theme colours, and neither the
    // 4.5:1 floor nor the chroma floor below could see it.  Both passed.
    //
    // Chroma is the reason.  OKLCh chroma is not colourfulness: what the eye
    // reports is chroma weighted by how light the thing is, so a saturated
    // near-black reads as black.  #18448C carries a chroma of 0.129, more
    // than the dark theme's blue, and reads as navy-dark rather than as
    // blue, because it sits at lightness 0.40 on a page whose prose is a
    // near-black ink -- 22.6 L* away from the words it has to stand out
    // from, where even --ink-3 stands 27.3 away.
    //
    // So the quantity is chroma times lightness, and the threshold sits just
    // under what the palette the writer actually chose measures.  The two
    // rejected palettes score 0.021 and 0.028 at their weakest; this one
    // scores 0.040 and the dark theme 0.079.  In every light palette the
    // weakest is the teal, which sRGB starves at every lightness a light
    // page can use -- it is the family that sets this number, and if it ever
    // has to move, the hue is what should move rather than the floor.
    for (const name of SYNTAX) {
      const { chroma } = oklch(tokens[name]);
      const seen = (chroma * lightness(tokens[name])) / 100;
      expect(
        Number(seen.toFixed(3)),
        `--${name} reads as ${seen.toFixed(3)} colourful (chroma ${chroma.toFixed(3)} at L* ${lightness(tokens[name]).toFixed(1)})`,
      ).toBeGreaterThanOrEqual(0.038);
    }
  });

  test("no family melts into the prose beside it", () => {
    // The writer's own rule, and the one that decided this palette: "when
    // the focus is on the text, the keywords should be differentiated
    // enough from normal text and vice versa."  Distance from --ink, the
    // prose, rather than from the page behind it -- a command that is the
    // same darkness as the words around it is invisible however well it
    // measures against the paper.
    //
    // 14 L* is the dark theme's own margin, which has never been complained
    // about; the light palette now stands 34 to 39 clear.
    for (const name of SYNTAX) {
      const gap = Math.abs(lightness(tokens[name]) - lightness(tokens["ink"]));
      expect(
        Number(gap.toFixed(1)),
        `--${name} is ${gap.toFixed(1)} L* from the prose`,
      ).toBeGreaterThanOrEqual(14);
    }
  });

  test("the quiet command colour is readable, distinct from the prose, and quiet", () => {
    const ratio = contrast(tokens[COMMAND], tokens["surface"]);
    expect(Number(ratio.toFixed(2)), `--${COMMAND} on --surface is ${ratio.toFixed(2)}:1`)
      .toBeGreaterThanOrEqual(4.5);
    const gap = Math.abs(lightness(tokens[COMMAND]) - lightness(tokens["ink"]));
    expect(Number(gap.toFixed(1)), `--${COMMAND} is ${gap.toFixed(1)} L* from the prose`)
      .toBeGreaterThanOrEqual(14);
    const { chroma, hue } = oklch(tokens[COMMAND]);
    expect(Number(chroma.toFixed(3)), `--${COMMAND} chroma is ${chroma.toFixed(3)}`)
      .toBeGreaterThanOrEqual(0.025);
    expect(Number(chroma.toFixed(3)), `--${COMMAND} chroma is ${chroma.toFixed(3)}`)
      .toBeLessThan(0.06);
    const pen = oklch(tokens["pen"]).hue;
    const fromPen = Math.min(Math.abs(hue - pen), 360 - Math.abs(hue - pen));
    expect(Number(fromPen.toFixed(1)), `--${COMMAND} is ${fromPen.toFixed(1)}° from --pen`)
      .toBeGreaterThanOrEqual(35);
  });

  test("no family is so grey that its hue cannot be read", () => {
    for (const name of SYNTAX) {
      const { chroma } = oklch(tokens[name]);
      expect(Number(chroma.toFixed(3)), `--${name} chroma is ${chroma.toFixed(3)}`)
        .toBeGreaterThanOrEqual(0.06);
    }
  });

  test("no family is mistakable for the colour that means the agent edited", () => {
    // --pen is the one accent that appears near the text itself, as the
    // wash on a line Claude has just changed.
    const pen = oklch(tokens["pen"]).hue;
    for (const name of SYNTAX) {
      const gap = Math.abs(oklch(tokens[name]).hue - pen);
      expect(
        Number(Math.min(gap, 360 - gap).toFixed(1)),
        `--${name} is ${Math.min(gap, 360 - gap).toFixed(1)}° from --pen`,
      ).toBeGreaterThanOrEqual(35);
    }
  });
});

test("a light page sets the editor heavier and a dark one does not", () => {
  // The other half of the same bug.  Dark type on a bright ground looks
  // thinner than light type on a dark one at the same weight, so the light
  // palette adds a step and the dark palette adds nothing.  It is a palette
  // token rather than a rule keyed on the theme because the editor can be
  // handed one palette while the app is in the other, and the three papers
  // inherit it by being applied together with `.nx-theme-light` -- so a
  // paper that declared its own would be a silent override, and there is
  // deliberately no place here for one to.
  const lift = (block: string) => {
    const start = CSS.indexOf(block);
    if (start < 0) throw new Error(`no such block in styles.css: ${block}`);
    const body = CSS.slice(start, CSS.indexOf("}", start));
    const found = body.match(/--nx-editor-weight-lift:\s*(\d+)/);
    return found ? Number(found[1]) : null;
  };
  for (const preset of LIGHT_PRESETS) {
    expect(
      lift(selectorOf(preset)),
      `${preset.id} lifts the editor weight`,
    ).toBe(100);
  }
  for (const preset of DARK_PRESETS) {
    expect(
      lift(selectorOf(preset)),
      `${preset.id} lifts nothing`,
    ).toBe(0);
  }
  expect(lift(".nx-theme-white {"), "the white page should inherit the light palette's lift")
    .toBe(null);
});

test("every weight the editor can reach has a font file behind it", () => {
  // The ladder is 300/400/500, a light page adds 100, and a control
  // sequence is set 200 above the prose with a ceiling of 700.  So the
  // reachable set is 300 through 700, and a weight that is not imported is
  // not downloaded -- it is synthesised from the nearest one, which in a
  // monospace face is a smeared outline rather than a heavier letter.
  for (const weight of [300, 400, 500, 600, 700]) {
    expect(CSS, `source-code-pro ${weight} is reachable but not imported`)
      .toContain(`@fontsource/source-code-pro/${weight}.css`);
  }
});

test("the frame and the panes are one ramp, not a cliff", () => {
  // Only in light: the dark surround is deliberately near-black so the
  // sheet reads as lit, and the panes take their separation from --edge and
  // the solid offset ledge instead.
  for (const preset of LIGHT_PRESETS) {
    const tokens = PRESET_TOKENS[preset.id];
    const gap = 100 * (luminance(tokens["surface"]) - luminance(tokens["surround"]));
    expect(
      Number(gap.toFixed(1)),
      `${preset.id} --surround to --surface is ${gap.toFixed(1)} points`,
    ).toBeLessThanOrEqual(30);
  }
});

test("dark themes keep neutral achromatic grounds and inks with crisp contrast", () => {
  // Tinted dark grounds and inks create chromatic fatigue ("restless" UI),
  // and muddy mid-charcoal surfaces compress text legibility. Every dark
  // theme keeps surfaces, neutral blocks and body inks strictly achromatic
  // (OKLCh chroma <= 0.005) and holds primary/secondary ink contrast high.
  const neutralTokens = [
    "surround", "surface", "surface-2", "surface-3",
    "tint-a", "tint-b", "tint-c", "edge", "ledge",
    "ink", "ink-2", "ink-3", "control-line",
  ];
  for (const preset of DARK_PRESETS) {
    const tokens = PRESET_TOKENS[preset.id];
    for (const token of neutralTokens) {
      const { chroma } = oklch(tokens[token]);
      expect(
        Number(chroma.toFixed(4)),
        `${preset.id} --${token} (${tokens[token]}) has chroma ${chroma.toFixed(4)}`,
      ).toBeLessThanOrEqual(0.005);
    }
    const primary = contrast(tokens["ink"], tokens["surface"]);
    expect(
      Number(primary.toFixed(2)),
      `${preset.id} --ink on --surface is ${primary.toFixed(2)}:1`,
    ).toBeGreaterThanOrEqual(13);
    const secondary = contrast(tokens["ink-2"], tokens["surface"]);
    expect(
      Number(secondary.toFixed(2)),
      `${preset.id} --ink-2 on --surface is ${secondary.toFixed(2)}:1`,
    ).toBeGreaterThanOrEqual(9.5);
    const step = lightness(tokens["ink"]) - lightness(tokens["ink-2"]);
    expect(
      Number(step.toFixed(1)),
      `${preset.id} --ink to --ink-2 gap is ${step.toFixed(1)} L*`,
    ).toBeGreaterThanOrEqual(10);
  }
});

test("every code display strategy clears WCAG AA on every ground in its policy and keeps moss-green comments distinct from maths", () => {
  const CODE_TOKENS = [
    "syn-comment",
    "syn-structure",
    "syn-env",
    "syn-math",
    "syn-preamble",
    "syn-cite",
    "syn-command",
    "syn-opt",
    "syn-bracket",
  ];

  const readStyleBlock = (mode: "light" | "dark", id: CodeStyleId): Record<string, string> => {
    const selector = `[data-code-mode="${mode}"][data-code-style="${id}"] {`;
    const start = CSS.indexOf(selector);
    expect(start, `missing CSS block for ${selector}`).toBeGreaterThanOrEqual(0);
    const body = CSS.slice(start, CSS.indexOf("}", start));
    const map: Record<string, string> = {};
    for (const [, name, value] of body.matchAll(/--([\w-]+):\s*(#[0-9A-Fa-f]{6})/g)) {
      map[name] = value;
    }
    return map;
  };

  // Every strategy defines both light and dark blocks with moss-green comments
  // clearly separated from math foreground hues.
  for (const mode of ["light", "dark"] as const) {
    for (const id of CODE_STYLE_IDS) {
      const toks = readStyleBlock(mode, id);
      for (const token of CODE_TOKENS) {
        expect(toks[token], `${mode}/${id} --${token}`).toMatch(/^#[0-9A-Fa-f]{6}$/);
      }
      const comment = oklch(toks["syn-comment"]);
      const math = oklch(toks["syn-math"]);
      expect(comment.hue, `${mode}/${id} comment hue`).toBeGreaterThanOrEqual(120);
      expect(comment.hue, `${mode}/${id} comment hue`).toBeLessThanOrEqual(155);
      const rawDiff = Math.abs(comment.hue - math.hue) % 360;
      const hueDiff = rawDiff > 180 ? 360 - rawDiff : rawDiff;
      expect(
        Number(hueDiff.toFixed(1)),
        `${mode}/${id} comment vs math hue separation`,
      ).toBeGreaterThanOrEqual(30);
    }
  }

  // Every (ground, available strategy) pair clears WCAG 2.1 AA (>= 4.5:1).
  const groundSurfaces: Array<{ id: keyof typeof GROUND_CODE_POLICIES; mode: "light" | "dark"; surface: string }> = [
    { id: "white", mode: "light", surface: WHITE["surface"] },
    ...THEME_PRESETS.map((preset) => ({
      id: preset.id,
      mode: preset.mode,
      surface: PRESET_TOKENS[preset.id]["surface"],
    })),
  ];

  for (const ground of groundSurfaces) {
    const policy = GROUND_CODE_POLICIES[ground.id];
    for (const styleId of policy.available) {
      const toks = readStyleBlock(ground.mode, styleId);
      for (const token of CODE_TOKENS) {
        const ratio = contrast(toks[token], ground.surface);
        expect(
          Number(ratio.toFixed(2)),
          `${ground.id} (${ground.mode}) + ${styleId}: --${token} (${toks[token]}) on ${ground.surface} is ${ratio.toFixed(2)}:1`,
        ).toBeGreaterThanOrEqual(4.5);
      }
    }
  }
});
