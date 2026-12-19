# The interface's style guide

Read this before adding or changing anything a writer sees. It is the
look the visual overhaul of September 2026 gave NextTex, written down so
that what comes after keeps it. The direction page that overhaul was
built against is a record; this file is the rule. Everything it names
exists in the code, and `tests/test_documents_match_the_code.py` checks
that it keeps naming things that exist. When a change needs something
this guide does not have, add it here in the same commit, never by
improvising in the component.

## The principle

The interface shows what the current act needs and reveals the rest on
intent. Cognitive load is a design principle beside contrast and
consistency: every decision is weighed for how much it asks the writer
to hold in mind at once. In practice, row actions appear under the
pointer or on focus, composer tools on focus, consecutive tool calls
fold into one line, nothing carries a badge, a count or a coloured dot
for attention's sake, one accent has one meaning, menus are short with
the destructive item last, and a proposal that adds something visible
says what it removes.

Planes, not boxes. Panes are separated by tone and air, never by a
hairline. A border appears only where an edge is information: the
typeset page's edge, a text field, a focused control, a diff hunk, a
rule over a foot note. Menus and sheets float on shadow and a tonal
step. `--line` is a token for the places that earn it.

## Where every value comes from

A literal colour, size, radius or font in a component is a defect. The
tokens are declared in `frontend/src/styles.css` and bridged to Tailwind
through `@theme inline`, so a component reaches them as `bg-surface-2`,
`text-ink-3`, `rounded-control` or `var(--nx-row)`.

Colour, one palette per theme. The dark palette's floor is
`--surround` at L* 11 and `--surface` at 16 since 22 September (section
62 of `docs/design.md`): dark enough that the page is still the lit
object, light enough that body text sits at 12:1 rather than 15:1 and
the frame does not vanish into the bezel in a lit room. A change to any
surface moves the inks with it, so that `--ink-3` keeps 4.5:1 on
`--surface-3`, and `contrast.test.ts` is the gate.

| Token | Meaning |
| --- | --- |
| `--surround` | the frame: the band across the top of the workspace, the activity bar, the foot under each column, the field the typeset page lies on, and the ground of a screen with no document |
| `--surface` | the editor, a project card, a floating card in the dark theme, and a block of facts set on a drawer, as the Git drawer's "The line you are on" |
| `--surface-2` | the chrome inside the frame: the drawer, the Claude column, the app bar, a field |
| `--surface-3` | the deepest step, a segmented control's track |
| `--ink`, `--ink-2`, `--ink-3` | text and glyphs, in three weights of attention; on `--surround` only the first two, since the third does not clear 4.5:1 on the light theme's frame |
| `--pen`, `--on-pen`, `--pen-wash` | the agent: its turns, its diff chips, the tab it is editing, the one filled button that sends or confirms; and the SyncTeX mark, the wash inside a 1 px outline that says where a jump between the page and the source landed, on the page and on the word it selects in the editor |
| `--hint`, `--hint-wash` | focus rings, the chosen radio, a completion's match, where a drop will land, "safe and interactive" |
| `--warn`, `--error`, `--ok` | states: a missing folder, a failed build, a connected peer |
| `--line` | the one hairline, where an edge is information |
| `--wash` | what a row, a menu item or a bar button takes under the pointer or when chosen |
| `--float`, `--lift`, `--page-shadow` | the three flat 2.5D solid offset ledges: floating cards, lifted controls and the typeset page with its back-sheet |
| `--tint-a`, `--tint-b`, `--tint-c` | the three multi-pastel colour-block zone fills (activity rail, preview stage, accent header/back-sheet) |
| `--edge`, `--ledge`, `--pen-lip`, `--hint-lip` | crisp solid borders and hard-edge 2.5D bottom extrusions (zero gradients, zero blurry drop shadows) |
| `--paper` | the white of the typeset page, and the editor's white ground |

TexBang ships 16 certified themes (8 white-base light, 4 warm-paper light, 4 balanced dark)
declared in `frontend/src/styles.css` and catalogued in `frontend/src/themes.ts`. The default
light theme (`tangerine-cloud`) uses a crisp white base with non-blue flat 2.5D colour-blocking.

The window is a frame holding the panes. The four first rows (the
project's name over the bar and the drawer, the source tabs, the preview
tabs, the Claude header) are one 36 px band on `--surround`, class
`nx-band`; the activity bar is on the surround; the 28 px foot under each
column is on the surround, class `nx-foot`, set in `t-meta` in the second
ink with its controls as bare words that take the first ink on hover, as
the source's strip has always drawn Rebuild; and the panes between them
are on their own planes with no line between them. Every column has a
foot, so the frame closes: the drawer's holds Report a problem, the
source's the build, the preview's the page, the Claude column's what the
conversations have cost. A divider is invisible at
rest and shows in `--hint` while the pointer rests on it or drags it. A
surface that overlays another (the drawer below 1100 px, the Claude column
below 1400) is lifted by `--float`, never edged by a border.

A drawer's body may carry a label (`.nx-drawer-label`, 12 px in the
third ink), rows of people (`.nx-person`), blocks of documents
(`.nx-doc`, a name over its facts over a row of chips) and a foot of its
own (`.nx-drawer-foot`, above the drawer's 28 px foot) holding the
body's one or two actions. A chip that acts is the kit's `ChipButton`:
the chip's shape in the code face, `tone` naming the surface under it,
outlined in the third ink while disabled, which means the thing it
would give does not exist yet.

Size, one scale:

| Token | Value | For |
| --- | --- | --- |
| `--nx-radius-control` | 7 px | buttons, fields, chips, segmented controls |
| `--nx-radius-card` | 12 px | menus, hover cards, project cards, the confirm block |
| `--nx-radius-sheet` | 16 px | sheets |
| `--nx-control` | 28 px | a button |
| `--nx-row` | 32 px | a row, a field, a member line |
| `--nx-list-width` | 1080 px | the widest a list read across may run, centred on a wide window: the projects screen's head and rows |

Spacing is a 4 px grid: 12 px gutters inside a drawer, 16 px inside a
pane, 8 px between a row's parts, 6 px between a foot's buttons.

Type, one family:

| Role | Size | For |
| --- | --- | --- |
| `t-display` | 22 on 28, 600 | a screen's or a sheet's title |
| `t-ui-lg` | 15 on 20, 600 | a drawer's or a column's heading |
| `t-ui` | 14 on 20 | controls, rows, running interface text |
| `t-meta` | 12 on 16 | the second line under a name, a note, a count |
| `t-micro` | 11 on 14, 500 | the smallest label, the stamp on a turn |
| `t-prose` | 15 on 24, 66 ch | Claude's replies and the tutorial |
| `t-code`, `t-code-sm` | the mono at 13.5 or 12 | a literal string the machine produced: a path, a key, an invite, a command |

A size outside the roles is a size-only token, declared in `@theme
inline` beside the others and named for its use, because a role sets a
line height and these sit in lines whose height is set beside them:
`text-small`, 12.5, the second line inside a row or a note under a
control; `text-compact`, 13, a dense row; `text-title-sm`, 13.5, a
paper's title in a list; `text-meta`, 12; `text-caption`, 11.5, a file
name inside a sentence; `text-badge`, 10, the initials on an avatar;
`text-sheet-title`, 17, the settings sheet's section title; and
`text-md-h1`, `text-md-h2` and `text-md-h3`, 18, 16 and 14.5, the
Markdown preview's headings. Radii likewise: `rounded-control`,
`rounded-card` and `rounded-sheet` for controls, cards and sheets,
`rounded-mark`, 3, for the small marks, a key, a tag, a toggle inside a
field, and `rounded-drop`, 5, for the card a drag carries. Spacing uses
Tailwind's own scale, a quarter of a rem to a step, so 6 px is `gap-1.5`
and 13 px is `pl-3.25`; a bracketed pixel value is the defect.

Source Sans 3 is the one family across the chrome and the prose; no
serif appears anywhere, and Source Serif 4 is not loaded. Hierarchy is
carried by size and weight, never by a change of face. Source Code Pro
is for literal strings only, never for labels. Sentence case
everywhere; no tracked capitals, no eyebrow labels.

A table set in prose, a reply's in the Claude column or a README's in
the Markdown preview, is `Table` in `frontend/src/panes/prose.tsx`, in
the shape the table hover card gives a LaTeX table: the cells in `t-ui`
with tabular figures, a step under the prose because a table is read
across and down; the header at 600 with one `--line` hairline under it;
no rule between rows, and air instead; each column aligned as the
source's colons say. A table wider than its column scrolls inside its
own box, so the prose around it keeps the column's width. A short cell,
or one with no space in it such as a path, keeps its line; a cell long
enough to be a sentence wraps, but no narrower than 12 rem.

Code in prose, a span or a fenced block, sits on the step above its
ground so its box shows. In the Markdown preview that is `--surface-2`
on the white page. In the Claude column, which is itself `--surface-2`,
it is `--surface`, the step the writer's own message sits on, given by
`.nx-reply .nx-code` in `frontend/src/styles.css`.

Maths in prose, a reply's or a README's, is `Maths` in
`frontend/src/panes/prose.tsx`, set by KaTeX in its own Computer Modern
face, the one exception to the single family, since an equation in
Source Sans is not the equation the page prints. It takes the prose's
ink, never KaTeX's black, at 1.1 em, a step over the sentence around it
as KaTeX's own default is, and a little under the hover card's 1.18.
Display maths sits on its own line with 4 px of air above and below and
scrolls inside its box when it is wider than the column. Maths KaTeX
cannot read, and maths waiting for KaTeX to load, shows as its source in
`t-code-sm`, which is the honest failure.

A menu item that is on and off, such as the preview's *Dark page*, is a
`MenuItem` with `role="menuitemcheckbox"`, `aria-checked`, and
`CheckIcon`, the same stroke as Submit's, in its icon column when it is
on; an empty column of the same width when it is off, so the labels
line up.

The graphical agent composer uses a compact row of `nx-mode-chip`
triggers with down chevrons. The active approval mode takes the pen ink.
Its send arrow sits on a circle in the first ink. Each radio menu places
a check at the right of the current option, leaving room for long model
and conversation names. The conversation menu sits below the composer.
The plus there opens a conversation. The plus inside adds context.

Icons are one hand-drawn set in `frontend/src/ui/icons.tsx`, at one
stroke weight (1.5) on a 16 px grid, 20 px on the activity bar. They are
uncoloured and never decorate a menu row.

## The kit is the only source of controls

Every control comes from `frontend/src/ui/`. A raw `<button>`,
`<input>`, hand-rolled menu or `rounded-[3px] border border-line`
container is what the overhaul removed, and the old `quiet`,
`ghost-button` and `pen-button` classes are gone from the stylesheet: the
kit's `Button` carries those looks as its variants.

| Primitive | File | Use it for | Never instead |
| --- | --- | --- | --- |
| `Button` | `Button.tsx` | any labelled action; `quiet` for the ordinary, `ghost` for the secondary with an edge, `pen` for the one filled button, `danger` for the irreversible; `sm` 28 px, `md` 32 px, `inline` 24 px for an action inside a row or a strip; a full-width pen button that waits on the agent, as Continue at the foot of a past conversation does, is drawn while disabled in `--surface-3` and the third ink, the disabled send button's pair, rather than faded | a `<button>` with classes |
| `IconButton` | `Button.tsx` | an action with a glyph and an `aria-label`; `on` marks the active one by ink weight and a wash | a coloured or badged button |
| `Tooltip` | `Tooltip.tsx`, `tooltips.ts` | the shell gives a control's `title` or icon label a shared hover and focus hint. For an explicit description, link `Tooltip` with `aria-describedby`. Use `below` in a header | a second native title on the same button |
| `Row` | `controls.tsx` | a line in a list or a drawer, with `leading`, `trailing` (shown under the pointer, on focus and on touch), `selected`, and `note`, a second line in `t-meta` and the third ink for the one fact the label cannot carry, which lets the row grow while its icon and tail stay on the first line | a flex div with hover classes |
| `Field` | `controls.tsx` | a text input at 32 px on `--surface-2`, with `leading` and `trailing` slots; `className="nx-field-mono"` for a literal string, an invite, a key, a path, since the input's own rule outranks `font-mono` | a bordered `<input>` |
| `Chip` | `controls.tsx` | a small labelled thing that can be removed: a file, an added word, a format; `mono` for a literal | a pill with a colour |
| `ChipToggle` | `controls.tsx` | one of several yes-or-no choices that are not exclusive, in one line: which cards the editor shows; on is the chip's shape in the ink, off is hollow in the third ink, `aria-pressed` carries the state | a switch row per item where the items are many and small |
| `Switch` | `controls.tsx` | on or off, and nothing between | a checkbox styled by hand |
| `Stepper` | `controls.tsx` | a number taken from a short ladder, a size or a percentage: minus, the value, plus, an end of the ladder disabling its button | a field for a number with arrows |
| `Meter` | `controls.tsx` | how much of something is used, a 4 px bar in the third ink on the third surface that takes the warn ink past its point, with an optional tick where something happens; `lg` is the 6 px bar a view gives it | a progress bar, a coloured percentage |
| `Segmented` | `controls.tsx` | two to six exclusive choices, `md` in a sheet and `sm` in a strip; `className="nx-segmented-wrap"` when they may not fit the width, as the six templates do not on a phone; a count after a label is a `nx-segment-count t-micro` span, in the third ink, as the projects screen's three lists carry | a row of toggle buttons |
| `Heading` | `controls.tsx` | a real `h1`/`h2`/`h3`; `display` for a sheet's or a screen's title | a styled span |
| `TextArea` | `controls.tsx` | a text box of several lines, taking its look from its place's class | a raw `<textarea>` |
| `Pressable` | `controls.tsx` | something pressed whose look is its content, taken from its place's class: a row, a tab, a hit in a list, a word in a sentence that acts; `type="button"` unless told otherwise | a raw `<button>` |
| `Input` | `controls.tsx` | an input that is not a field: a name typed in place in a row, a page number in a toolbar, a check box beside its sentence | a raw `<input>`, except the hidden `type="file"` a browser needs to ask for files |
| `Select` | `controls.tsx` | a short list the browser draws, in a toolbar or a row | a raw `<select>` |
| `Announce` | `controls.tsx` | words a screen reader hears when something changes out of sight, a build ending or an update wanting attention: a polite live region, always mounted, drawn as nothing | a visible toast for news the eye already has |
| `Empty` | `controls.tsx` | what a drawer or a list says when it holds nothing: one sentence and at most one action | an illustration, a heading of its own |
| `Kbd` | `controls.tsx` | a key or a chord, shown always where a key is the way in | text in a box |
| `ExternalLink` | `controls.tsx` | a link out of the app, in a sentence: a reply's link, a README's, the page a sheet sends the writer to; it opens in a new tab with `rel="noopener noreferrer"`, and `linkable` says which addresses may be links | a raw `<a>` with colour classes |
| `Menu`, `MenuItem`, `MenuDivider`, `MenuHeader` | `Menu.tsx` | anything that opens under a button: `role="menu"` on the fixed element, shortcut hints at the right, the destructive item last after a divider, a `note` under an item that needs a line | a positioned div of buttons |
| `FloatingCard` | `FloatingCard.tsx` | a hover card, a completion list, the selection bar: 8 px radius, `--float`, the shell's palette | a card with a border |
| `Sheet` | `Sheet.tsx` | anything that covers the screen: `role="dialog"`, a display heading, labels over fields, the foot | a modal built by hand |

A sheet's shape is fixed: `Heading level={2} display` first, one
paragraph of `t-meta` copy if the sheet needs explaining, `nx-sheet-label`
over each field, and `nx-sheet-foot` holding, left to right, the quiet or
destructive action pushed to the left with `mr-auto`, Cancel, and the one
`pen` button naming its verb ("Create project", "Make an invite", "Keep
Claude"). A question before an irreversible act is the `nx-confirm` block
in place, never a modal: one sentence, a `danger` button, Keep or Cancel.

A choice among more options than a `Segmented` holds, past six, is one
block in the sheet showing what is chosen, on `--surface-2` at the card
radius with a ghost *Change* at its end, and *Change* turns the sheet's
body into a chooser in place rather than opening a second sheet over it:
a `Field` with the search icon, `ChipToggle`s to narrow by kind, and a
list grouped under `t-meta` headings, a foot with *Back* alone. One press
on a row chooses and goes back; Escape clears the field, then goes back,
and never closes the sheet under it. New project's *Start from*
(`frontend/src/panes/TemplateBrowser.tsx`) is the one there is.

A class means one thing. A component rule's class is never borrowed by
another element for one of its declarations, a colour say, because the
rule's whole box comes with the name, and an unlayered rule beats any
utility the element sets for itself: the four 28 px strips took the
drawers' `.nx-foot` for its surround colour and got its 6 px over 10 px
padding, which put every control on them 2 px high. That rule is
`.nx-panel-foot` now and `.nx-foot` is the strips' colour and nothing
else.

## How things behave

- Something that happened to a conversation rather than in it, a
  compaction, a call refused because nobody could be asked, is one quiet
  line in the turns: `nx-quiet-line`, the third ink at 12.5 px with a 12 px
  glyph, never a card. A state the column is in, Auto or Remote, is a word
  in the header at 12 px weight 500, the warn ink for Auto and the second
  ink with a 6 px dot for Remote, ok once connected and warn while it
  connects; the control that changes it lives elsewhere.
- A box the writer composes a message in grows with its text, so what
  was typed can be read back whole: from its resting two lines until
  its card is half the pane it sits in, then it holds that height and
  scrolls. It never pushes the pane's last content out of view. The
  Claude column's composer is the one there is (`composer-height.ts`).
- A drop target is the hint's wash with a 1.5 px hint edge, shown only
  while something it takes is over it, and a sentence where the target
  has room for one says what a drop does: the file tree ("Drop to add
  them to the project") and the Claude composer ("Drop to send it with
  your question"). Nothing is drawn at rest.
- A turn the agent began without the writer asking is introduced by one
  line in the tool line's shape and third ink, naming where it came from
  with the sender's name in the second ink at 500 and the time at its
  end; the message is folded under it. It never borrows the writer's
  question card, which is theirs alone.
- A chip for a file shows a thumbnail when it is a picture the browser
  draws and otherwise the tree's glyph for its kind (`iconFor`), in the
  third ink; a project path in it is in the code face.
- Hover-revealed actions stay in the DOM, show on `:focus-within`, and
  are always visible under `pointer: coarse` and `hover: none`, so a
  keyboard and a finger reach them.
- A bar button's drawer peeks, over the panes and without moving them,
  after the pointer has rested on the button 120 ms, never on touch and
  never on keyboard focus. Over a folded drawer it slides out from under
  the bar, which stays on top of it, on `--dur-arrive`, and back on
  `--dur-quick`; over a drawer that is showing it appears and goes at
  once. It goes 150 ms after the pointer has left the button and the
  peek, at once on Escape or a press outside, and stays only while a
  field in it has the keyboard. Focus that a peeked drawer takes for
  itself goes back where it was. The Claude column peeks the same way
  from the window's right edge, the pointer within its last 3 px for
  120 ms, while it is folded or parked; whether the pointer is over it is
  read from the pointer's position, since it slides in under a pointer
  that has not moved.
- With no agent, the agent is off rather than empty: no column, strip,
  button, shortcut, edge peek, selection verbs, Fix on a build error or
  palette action.
- A control that hands something to the agent brings the Claude column
  into view, unfolding it when docked and opening it when parked, then
  seeds the composer with the caret at the end; it never sends. With an
  agent chosen but not set up, it says so in the notice instead.
- A header row with more marks than room gives way in a fixed order: the
  working line's activity truncates first, then the turn's age leaves,
  then a state mark folds to its dot with its word in the title. Controls
  and the column's name never fold, and nothing paints past its own box.
- Plain hints use the shell's ink for the ground, the surface for the
  text, the control radius and a small pointer towards the anchor. They
  appear after 350 ms with a mouse and immediately on keyboard focus.
  Escape dismisses a hint. Long text wraps within the zoomed viewport.
  Keep the same treatment on the standalone accounts pages.
- The tree's file card arms after 400 ms and the editor's hover cards
  after 250, never on touch; a key press, a scroll or a menu opening
  dismisses the card. The editor's card stays while the pointer is over
  the thing or over the card and goes 300 ms after it has left both, so
  the pointer can travel to the card's buttons; a press on a button is a
  click, and the card goes after it. A change to the thing closes its
  card; a change elsewhere in the document, a co-author's typing, leaves
  it where its text is.
- Anything that floats over the editor about a piece of its text, the
  hover card and the selection's verb row, is placed by `placeClear` in
  `frontend/src/panes/place-clear.ts`: above the block's first line when
  there is room, below its last line when there is not, else at the pane
  edge nearest the pointer; its left edge at the text, clamped inside the
  pane; measured in shell pixels end to end, since the interface size
  scales the shell with `zoom` and a viewport number written as CSS
  pixels lands off by the factor. It lives inside the pane it belongs to,
  never over a neighbour. A card below the text puts its button row on
  its top edge, nearest the text.
- Text in the editor that asks the writer to choose is drawn in place,
  never in a card over it: a merge's two versions of a paragraph show as
  a bar of `t-meta` rows, the sentence in the second ink with Keep both,
  each version's name in the third ink with Keep this one, the kit's
  quiet inline button in each, and a 2 px `--line` rule down the
  region's left edge (`.nx-conflict-head`, `.nx-conflict-version`,
  `.nx-conflict-line`, drawn by `frontend/src/panes/conflicts.ts`).
- A paired install, a host or a writer a host keeps projects for, is a
  kit `Row` whose tail says whether a link to it is up, in the third ink
  with a 7 px `--ok` dot when it is, and trades that for Remove under the
  pointer (`.nx-paired`); an always-on host in the People drawer sits
  under its own label with `HostIcon` and no presence dot.
- A second press on the active bar icon folds the drawer; the drawer
  swap is a cut.
- A link is the hint's ink, `.nx-link`, never the pen's, since the pen
  means the agent: an underline at 45 per cent of `--hint` at rest, so a
  sentence with links in it still reads as a sentence, and the whole
  hint at 1.5 px under the pointer; the keyboard's ring is the hint's.
  It opens in a new tab, and nothing is drawn beside it to say so. Only
  `http`, `https` and `mailto` addresses become links; any other scheme
  in text from a model or a file stays the literal text, so a link can
  never run anything. On the Markdown preview's paper the hint is the
  light theme's whatever the shell's, as every ink on that paper is.
- A link on the typeset page, hyperref's box over a reference, a citation
  or a contents line (`.nx-page-link`), draws nothing at rest, since the
  document already shows its links as its preamble chose; under the pointer
  it takes `--hint-wash` with the pointer's hand, and where it leads takes
  the page's own flash, the mark a forward search leaves.
- A reply in the Claude column is marked by its pen rule alone, with no
  name over it; its time sits at the end of its first line, in the
  layout at rest, and shows under the pointer or with focus, so nothing
  reflows when it appears. The name is in the DOM for a screen reader.
- A sentence that teaches a gesture waits for the gesture: the Files
  drawer's drop sentence shows while files are dragged over the window,
  not at rest. A count or a cost that is zero is not written.
- The pen marks what the agent touched and nothing else. A 2 px pen rule
  along the top of a tab's block means Claude is editing that file now.
- A tab strip is on the band, and the open tab is the pane's block: the
  pane's surface, the card radius on its top corners, the first ink at
  500, no underline. The other tabs are on the band in the second ink,
  parted by a 16 px rule in `--line` that never touches the open tab;
  the strip starts at the pane's edge. Rules in `styles.css` under
  `.nx-tab`.
- The keyboard's ring is `--hint`, 2 px, on every control, and it is the
  control's own box that wears it: a tab's ring sits inside the tab's
  block and follows its corners, painted by the block when its name
  button has visible focus, never by the button. The page-wide ring in
  `--pen` is for what has no rule of its own; a control on the band or
  in the kit never shows it, since the pen means Claude.
- A diagnostic row's one direct action, a `.bib` repair or the way to a
  consistency row's other form, is a quiet inline button on a line of its
  own under the message, there at rest, since it is what the row is for.
  Fix and Copy keep the row's end under the pointer: hidden, their
  column keeps its width, so a long verb there would squeeze every
  message in the drawer. Nothing else joins them: an action that is not
  the row's purpose, such as hiding a warning's kind, is a quiet inline
  button in the opened row, under what it says.
- A row that does something and holds buttons is a plain element with
  a real button for its own act and the others beside it, never a
  `role="button"` around buttons, which a screen reader cannot get
  inside. A card that opens on a press takes focus, and gives it back
  where it came from when it closes.
- A divider between panes is a separator a keyboard can reach: Tab
  focuses it, the arrow keys move it 16 px and 64 with Shift, Enter
  puts it back, and focus shows the hint line a drag shows.
- `frontend/src/kit-rule.test.ts` holds this section to the code: no
  component file holds a raw control or a bracketed pixel size or hex
  colour. It began as a ratchet with an allowance per file, and the
  backlog close-out moved every file onto the kit and deleted the
  allowance, with a sweep of every surface before and after to show the
  move changed nothing a writer sees.
- A menu is short. Conditional items are present only when they apply,
  never disabled in place; the destructive item is last, after a rule.
- A right-click menu opens only where the target already has two or
  more actions and no selectable text the browser's menu serves; it
  repeats those actions and adds none. It is placed with `atPointer` and
  gated with `claimsRightClick` from `frontend/src/place-menu.ts`, so
  Shift with a right-click stays the browser's and the keyboard's menu
  key hangs it under its button. `docs/design.md` section 90 lists where.
  In the Coding Agent header (`frontend/src/panes/AgentTabBar.tsx`), a
  plus button beside `.nx-column-agent` launches up to four draggable
  agent cards; dragging draws a 2 px `--hint` edge marker where the card
  will land, and right-clicking any card while two or more are open
  offers Change or configure... and the destructive Close agent action.
- A one-of choice in a menu is the kit's radio row, `role="menuitemradio"`,
  which draws its own ring; an on-or-off switch is a checkbox row with the
  check icon, as the preview's View menu has it. A menu holding both
  takes the `nx-menu-mixed` class, so the two kinds' labels line up.
- Motion follows the language in "Motion" below. An animation that
  changes a control's box, such as a pulse that scales the button, is a
  defect, since it moves under the pointer reaching for it.
- A control that a strip cannot hold is dropped at the width it
  measures, through a container query, never wrapped or clipped.
- The project's name in the name row, when it does not fit, fades out
  over the well's last 32 px and glides under the pointer until its end
  is in view, at 40 px a second after a quarter-second pause, back when
  the pointer goes; it never wraps, and never moves under reduced motion,
  where the tooltip carries the whole name. `NameWell` in `chrome.tsx`
  and the `.nx-name-well` rules are the one copy, and the treatment is
  the name row's: a tab's name, a drawer heading and a path in a strip
  keep their ellipsis, as the tab primitive, `Heading` and the History
  header draw it. A heading's count yields before its word.
- Text that is allowed to wrap breaks a word with no break in it, a URL
  or a path made of underscores, at its box's edge rather than drawing
  past it. `.nx-card`, `.t-prose` and the Claude column carry
  `overflow-wrap: break-word`, so a floating card, a reply and the
  writer's own message do it without a rule of their own; a new surface
  that holds the writer's text, or a file's name, does the same.
  `e2e/specs/spill.spec.ts` fills those surfaces with such words and
  measures that every run of text and every picture stays inside the
  nearest thing that draws a box.
- Copy: every empty state is one sentence saying what to do next; every
  button names its verb; a control keeps the same name through the flow;
  errors say what went wrong and what to do, without apology; no em dash
  anywhere.

## Motion

Motion answers the writer. It is one language of five durations and one
curve, so a pane, a menu and the preview all move alike. The durations
are tokens in `frontend/src/styles.css`, beside `--ease`, the one curve,
`cubic-bezier(0.22, 0.61, 0.36, 1)`, a deceleration. Code that needs a
duration as a number reads the token through `duration()` in
`frontend/src/motion.ts`; it is never written twice.

| Token | Value | What it is for |
|---|---|---|
| `--dur-quick` | 90 ms | Colour and ground on hover and press, on rows and buttons. |
| `--dur-arrive` | 120 ms | A popup arriving, `.nx-arrive`: opacity and a 3 px rise, on menus, cards, sheets and notices. A dismissed notice leaves the same way backwards, `.nx-leave`, and a sheet's scrim darkens in over the same time. |
| `--dur-swap` | 140 ms | Content that replaced itself crossfades: the preview's new page over the old one after a build. |
| `--dur-move` | 180 ms | Something that changes place or size: a pane, the drawer, the Claude column, the tutorial panel, opening. |
| `--dur-leave` | 140 ms | The same things closing, a little quicker than they came, so a closed pane is out of the way sooner. |

The rules:

- **Only what the writer asked for moves.** The one exception is the
  preview, which replaces itself after a build, so it fades rather than
  cuts. Nothing loops except a sign that work is in progress. A layout
  put back rather than changed, as a project opening with the panes it
  was left with, is placed, not moved. The loops there are three: the
  build's breathing dot, the agent's working dot in the Claude column's
  header, and the composer's halo while a turn runs, which swells and
  settles over two of the dot's periods by opacity alone, never below
  35 per cent, and holds still at full opacity under reduced motion, so
  the sign stays when the motion goes. A loop's glow stays inside the
  gutter around what it lights, so no pane clips it.
- **Switching what a pane shows is instant.** A tab, a drawer's
  instrument, a file, and the narrow window's source and preview toggle
  change at once, because the writer is already looking where the
  result will be.
- **A pane slides; it never squeezes.** A closing pane keeps its width
  and slides off its outer edge, and its neighbour takes up the space as
  it goes. Its width holds through the move and the arrival at rest: a
  zoomed page inside it never stretches it, and it never overshoots
  where it settles. The drawer is clipped by its column narrowing,
  since the bar beside it stays. An overlay, the Claude column or the
  drawer below their breakpoints, slides by a transform. A panel that
  opens beside another, the tutorial, slides 24 px in from its outer
  side as it fades, `.nx-slide-in`. `useFold` in
  `frontend/src/motion.ts` gives each pane its phase, and a close is
  timed from the first frame of the move rather than from the click, so
  a busy main thread delays the end of the slide with its start instead
  of cutting it short. The strip a folded pane leaves is part of the
  move: its place widens from nothing to 28 px over the slide's frames,
  and narrows back as the pane returns, so the neighbour's width moves
  once and stops, `StripSlot` in `frontend/src/panes/Collapsed.tsx`.
- **Heavy drawing waits for rest.** What a move makes stale and costs
  more than a frame, the preview's pages drawn for their new width, is
  redrawn once the last pane stops, through `whenPanesRest` in
  `frontend/src/motion.ts`. Until then the page follows the width by its
  box, as a pinch does.
- **Panes that move together move as one.** Reading and writing modes
  fold several panes in one render, so their moves share one timeline.
- **The preview keeps its ground.** A new page is drawn out of sight,
  darkened first when Dark page is on, and faded in. A page not drawn
  yet shows the ground it will have, the paper or the dark page's
  surface, never a black or white frame.
- **Reduced motion.** Slides and moves are instant, and every remaining
  transition is a `--dur-quick` change of opacity or colour.
- **Marks keep their own time.** A few fades are marks that say where
  something happened, not motion answering a press: the highlight after
  a jump from the page to the source, a line that has just arrived from
  the agent, the name gliding under the pointer. They keep the longer
  durations written beside them.

`frontend/src/kit-rule.test.ts` fails on a transition, an animation or a
Tailwind duration that spells out one of the token values instead of
naming the token.

## The contract every change ships with

- A Playwright spec under `e2e/specs/`, not only a vitest, and every
  `data-testid` a spec selects by is kept through the change.
- A new floating surface is registered in `e2e/specs/menus-contrast.spec.ts`'s
  `SURFACES` and, where a click opens it, `e2e/specs/clipping.spec.ts`'s
  `OPENED`, so it is measured for contrast and swept for clipping.
- The surface is rendered from the running app in both themes and
  looked at before its commit (`e2e/shots/fidelity.spec.ts` is the
  harness), and where a direction page exists for the work, the render
  is put beside the page's drawing and the difference is fixed or put to
  the writer, never waved through.
- `scripts/check.sh --all` before the commit; `docs/design.md` and
  `docs/architecture.md` in the same commit.

## Adding a control, end to end

1. Find the primitive above that already does it. If none does, the kit
   gains one, with a vitest in `frontend/src/ui/kit.test.tsx`, before any
   pane uses it.
2. Build the surface from primitives and tokens only. Read the
   `data-testid`s the specs will need off the primitives' `rest` props.
3. Write the spec, register the surface in the sweeps, render it in both
   themes, and look.
4. Say what it is in `docs/design.md`, what it does in
   `docs/architecture.md`, and, if this guide had no rule for it, the rule
   here.

## Reading highlights

Annotations use `--highlight-user` (amber) for revision requests,
`--highlight-discussion` (blue) for discussion and `--highlight-agent`
(green) for completed changes. Match the gutter icon to the source mark.
Adjust all three inks to the reading surface. Use a translucent fill and a
solid outline. Drafts use dashes. Keep the corner handles visible on hover
and suppress the snap animation when reduced motion is requested.
Source marks follow the editor theme and underline the text with the same
ink. The shared comment card uses a ghost plus, an inline field and
removable chips. Reserve room for the plus and wrap the chips within the
card. Shorten the visible label only. Keep the full instruction available
as the accessible name and on hover.
