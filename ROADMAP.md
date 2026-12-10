# What TexBang builds next, in order

This is working state, like `TRACKER.md`, and it sits beside it rather than
under `docs/` for the same reason: it describes what does not exist yet.
`TRACKER.md` is what is in hand and what finished work left behind. This
file is what to build next, in the order it should be built. An item leaves
this file when it enters the tracker's *In hand*, in the same commit, so the
two never describe the same work.

**How the order was chosen.** Three questions, asked of every candidate.
How often does somebody writing a paper meet this need: weekly, once per
paper, or once a career? How much of the mechanism is already here, so
that the feature is a surface on something that exists rather than a new
subsystem? And does it fit what NextTex has decided to be: a LaTeX editor,
not a general-purpose editor and not a git client; a typeset page that
stays the loudest thing on screen; an agent that is optional, with every
reference coming from a publisher's own record. Weekly needs on existing
mechanisms come first. A need met once a paper on a new subsystem comes
last. Anything that fails the third question is in the final section,
with its reason, so the decision can be revisited when something changes.

**What each item carries.** What the writer gets; why it sits where it
sits; what it builds on, named by the file that already does the nearby
work; a size, where *small* is an evening, *medium* a few days and *large*
a run of its own; and the version level it would earn under the rule in
`CLAUDE.md`, which is *y* for anything a writer can newly see or do. An
item that reverses a decision recorded in `docs/design.md` or in the code
says so, because the reason for the earlier decision is still there and
the reversal should have to answer it.

## The list

The list held by the run of 24 September 2026 was built, each item with a
section of its own in `docs/design.md`, 67 to 74. The items that followed
came from a survey on 1 October 2026 of what the code already does against
what writers of papers and theses meet. The roadmap run of the same day
built the first eight of them, 4.14.0 to 4.21.0, each with a section of
its own in `docs/design.md`, 93 and 95 to 101. The large one left over,
venue templates and a browser to choose them in, was built in a run of
its own on 2 October 2026, 4.24.2 to 4.25.0, section 107. The list is
empty. A new item goes here,
in its place in the order, when somebody proposes it.

## Not adopting, and why

Each of these was considered and left out for the reason beside it. A
reason is what makes the decision revisitable.

- **A visual or WYSIWYG mode.** The source is what NextTex edits and the
  typeset page beside it is what it looks like; a third rendering between
  them is a second document model to keep in step with the first.
- **A formatting toolbar and a symbol palette.** Completion carries the
  snippets, and the typeset page has to stay the loudest thing on screen.
- **A terminal in the browser.** A shell behind a password on a tailnet is
  a different security posture from an editor behind one, and "the fifth
  command is a terminal" means your own.
- **Typst and Markdown as engines.** A second engine doubles the
  dependency graph, the log parser, synctex and every test that touches
  a build. NextTex is a LaTeX editor.
- **A gallery of converters, PDF-to-LaTeX and a diagram canvas.** A tools
  gallery is a different product. The one conversion a paper needs on the
  way out is the pandoc export, here since 2.15.0.
- **Snapshots after each successful compile.** The history already
  records every pause, per file, whether or not the build succeeded.
- **Skill packs, a downloadable shelf of them and a catalogue of CLI
  agents.** The built-in Web Agent uses the project handbook and writing
  sample, while external CLI agents connect natively through TexBang's
  Streamable HTTP MCP server and REST Agent API.
- **Interface localisation.** One maintainer and an English interface.
- **Git staging, amend and merge-conflict resolution.** Not a git client.
- **The full PDF/UA accessibility rulebook, and resume ATS checks.** The
  source bundle takes the part a paper needs; the rest is a conformance tool.
- **Conference deadlines, lab search and statistics calculators.** Not
  writing.
- **Assistant personas.** The distilled handbook and sample are the
  persona, and a menu of characters beside them would be a second one.
- **A source formatter.** Re-indenting environments and aligning tables
  needs latexindent, a Perl program that is awkward to install on Windows,
  and any formatter that wraps lines would reflow a co-author's paragraphs.
  Decided on 1 October 2026.
- **A tagged-PDF readiness row.** It is a piece of the PDF/UA rulebook
  above, and the list of packages that break tagging changes with every
  TeX Live, so a list kept here would go stale. Decided on 1 October 2026.
- **Importing a Word document's comments.** It is a converter by another
  name, and anchoring a Word comment to LaTeX source can only be
  approximate. Decided on 1 October 2026.
- **Slide notes and a slide sorter for talks.** A grid of thumbnails
  competes with the typeset page, and talks are rare beside papers.
  Decided on 1 October 2026.
