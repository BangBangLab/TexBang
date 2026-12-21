# Testing TexBang

Four tiers, and each exists because the one above it cannot see what it
sees.

```bash
scripts/check.sh          # types, frontend and Python: about five minutes
scripts/check.sh --quick  # adds the build and the browser specs the changes reach
scripts/check.sh --all    # adds the build, the bundle and every browser spec: about fifteen minutes
scripts/check.sh --bench  # what the slow parts cost, on a project shaped like a long document
```

The times are what the run of 29 September 2026 measured on the
development machine, an eight-core one, with about 2,600 Python tests and
640 browser tests: five minutes of pytest, and nine of Playwright under
six workers sharing a server each. The same browser tier took about an
hour the day before, at two workers with a server started for every test,
which is why it was reworked. They grow with the suites, and a loaded
machine stretches the browser tier most; the probe once found the twelve
minutes written here had become twenty-two (Q-041).

**Browser CI** runs on pushes to main and on pull requests. It builds the
interface, checks its size, then runs Chromium against an isolated server
with TeX Live and LaTeXML Oxide. The smoke suite covers first input,
thumbnail cards, sign-in, terminal commands, graphical chat, lab sharing,
both HTML readers and rapid format switches in a detached window.
`e2e/gui_harness.py` speaks the three CLI protocols offline. For each
provider the tests expand a run of seven commands, inspect the last
output and check the group again after reload and in history. They also
cover streaming, approvals, multiple windows and keeping the same
connection across resizes and dock changes. Every push also
checks source offsets for each character of a wrapped Chinese paragraph
through latexmk, XDV and Poppler. Direct XeLaTeX output can have a zero
origin even when the same paper built through XDV needs an offset.
A three-page fixture in `e2e/papers/highlights.tex` checks the title,
contents, repeated table values and text immediately before a heading.
The Chromium smoke suite drags by printed coordinates and compares the
outline and the full MCP selection. It changes both the selected paragraph
and its surroundings, then waits for the rebuilt PDF. A second paragraph
repeats a percentage, includes Greek letters and a superscript, and has
an unrelated paragraph immediately below. The test selects a formula
alone and together with the prose. It rewrites the math and checks that
a single green outline covers the revised unit in both readers. A literal
footnote example checks code alone and mixed with prose, including drags
ending on opposite sides of the comma's centre. Another drag crosses two
paragraphs with repeated LaTeX logos and italic text. It checks each
highlighted character in the editor and each full source range in MCP.
The API suite replays saved split selections through MCP, resize and undo.
A delayed listing checks that the first comment can take focus as soon
as the mark is saved. `e2e/specs/highlight-source.spec.ts` uses real editor
selections and the same MCP client as the preview specs. It checks Unicode
and whitespace, unprinted comments, the two brush modes, text and mark
undo, Agent replies and the preset limits across reloads. In a file with
no build, it delays a save and checks that undo leaves the earlier mark
alone whether the server accepts or rejects the new range. Unit tests
count work across overlapping source windows and concurrent requests
independently of machine speed.

Weekly runs and manual dispatches run every browser spec. A push does
the same when it changes `.github/workflows/browser.yml`, the shared
fixtures in `e2e/fixtures.ts`, the test server in `e2e/server.ts` or
`e2e/playwright.config.ts`. The full job installs `texcount` from
`texlive-extra-utils` and builds a pinned BangTex revision with its own
XeLaTeX format. It installs the engine and format under `/usr/local`,
which the compiler sandbox mounts read-only, and checks that full and
fast builds produce a PDF and SyncTeX. For a local full run, put
`texcount` and `bangtex` on PATH. Use `scripts/install-bangtex.sh` with
a built BangTex source tree and its private format.

The history and blame test gives its server a private home with a Git
identity. Project creation checks wait for the template requirements and
look for the action that matches them, including the install prompt on a
TeX distribution missing a package.

The bibliography and consistency checks open the Build drawer directly.
F8 can take the editor to a diagnostic in a different file while the
current one is still being checked. The navigation spec tests F8. The
papers chooser waits for the initial folder listing before entering a
path. History checks use `retype` in `e2e/typing.ts` to wait for the
writable document, enter a phrase absent from the template and verify
that the server received it.

**Annotation upgrades.** Browser CI builds the pinned 1.4.0 checkout and
runs `e2e/annotation-upgrade.mjs` against the current build. To repeat it,
supply a built checkout of that version. The driver uses the current
virtual environment and a new temporary home shared by three successive
server processes. It creates real Yjs comments and SQLite highlights in
the old browser, checks IDs, Unicode positions, replies, suggestions and
resolution, then restarts to check that deleted records stay deleted and
the imported suggestion edits the right words.

```bash
node --experimental-strip-types e2e/annotation-upgrade.mjs /path/to/v1.4.0
```

`e2e/specs/annotations.spec.ts` exercises the selection toolbar, discussion
filter, multi-round Agent edits, acceptance, reopening and undo. It checks
that a deleted excerpt can be rebound and that non-LaTeX notes stay out
of revision. Once the comment composer closes, the layout test hovers
over the marked prose, clicks through to the saved thread and checks that
the trailing formula stays visible. The PDF and HTML drag tests use locations
chosen independently of the server's selection map.

**Optional thesis acceptance test.** With the frontend built and the
browser dependencies installed, run the following from the checkout.
Use the unmodified XJTU master's example at revision `765ee0c` with its
default fonts, bibliography tools and 49-page layout.

```bash
node --experimental-strip-types e2e/thesis-highlights.mjs ~/XJTU-thesis-2025
```

The driver copies the example into an isolated server. It checks 30
selections per reader, including a sentence with a radical, the radical
alone, a numbered list with inline math, and the abstract heading and
paragraph as separate targets. Page 17 checks the two background paragraphs
together, then isolates the first logo and the italic word. Page 19 checks
both code samples on line 108 and the first phrase with and without its
comma. A separate Ctrl+Alt+M selection in the chapter source checks the
same phrase through MCP and compares all four edges against independent
PDF and HTML positions.
Other examples share a prefix, repeat in a listing, or precede MathML.
Every drag switches readers and checks the reconstructed top, bottom and
horizontal overlap.
This catches a box that grows to include an adjacent heading or a page
number. The driver also verifies an edited committee title, extends the
phrase around the footnote example, and compares the green outline with
the rebuilt PDF text layer before accepting the edit. Expected text
comes from the source files. Each original rectangle must
agree with the outline after release to within one CSS pixel. The output
directory printed at startup contains the time from release to comment
focus in milliseconds, local screenshots and selected manuscript text.
Keep it outside the checkout.

**The quick tier** is the one to run while working. `e2e/quick.mjs` reads
the files changed against `origin/main`, committed or not, looks each up
in `e2e/areas.json`, and runs the specs its areas name, a changed spec
itself, and `first-use` and `layout` always. A change to the preview's
`Pdf.tsx` alone runs fourteen specs of 104. A changed file under
`frontend/` or `server/` that no area names runs everything and says so on
the way, as does a change to the browser tier's own files, so the table is
grown rather than a spec quietly skipped; `tests/test_check_areas.py`
checks that every glob in it still matches a file and every spec name a
spec. `NEXTTEX_QUICK_FILES="a b"` names the changed files instead, to ask
what a change would run. `--all` is still the check before any push that
changed `frontend/` or a route the browser exercises.

**The browser tier's workers share a server each.** `e2e/fixtures.ts`
starts one NextTex per worker, reused by every test the worker runs, and
checked before each test so a server that fell over is replaced rather
than failing the rest. A test still seeds a project of its own under a
unique name and still gets a fresh browser context, and its project is
forgotten when it ends, which closes its session: the server keeps an idle
project open for half an hour, so without that a worker's server held
every project its earlier tests had opened, with their watchers and
builds, and five specs whose waits were sound on an idle server ran out
of time late in a run. A spec that changes
what the whole install holds, the agent provider, the writer's name, or
that counts, audits or deletes the projects screen's rows, which on a
shared server lists every other test's projects too, sets
`test.use({ ownServer: true })` and gets a server of its own; ten do. A
spec that calls `startServer` with its own environment is unchanged.
`NEXTTEX_E2E_WORKERS` sets another number of workers for a busy or smaller
machine.

If the Node on your PATH is older than 22.13, point `NEXTTEX_NODE_BIN` at a
newer one rather than changing the system's.

`scripts/dev.sh` is not a check: it runs the server from `.venv` with
uvicorn's reloader, on loopback only, for looking at a change in a browser
while editing it.

A green run is not the whole of finishing. A change also owes the documents it
made wrong, which is `docs/architecture.md` for the mechanics, `docs/design.md`
for the interface, the README for anything a reader would act on, and
`TRACKER.md` for the item it just finished and for whatever it turned up and
left. Those go in the same commit as the code, because a documentation commit
that trails the change is one nobody writes.


`tests/` is Python: the retention rules, the path fence, the log parser, the
compile paths, and, under `tests/api/`, every HTTP route, its documented
failures, and a path-escape assertion on everything that takes a path. The
fixtures redirect `XDG_DATA_HOME` and `XDG_CONFIG_HOME` **before** importing
anything under `server/`, because `server/main.py` builds its settings and
its registry at import time and writing a config file there would hand a
different token to whatever tab the writer has open. The `client` fixture
closes every session the app built on the app's own loop before the test
client goes away, and a test that built one itself on the main thread
closes it there: pycrdt's objects belong to the thread that made them and
say so at a drop on any other, and `tests/conftest.py` makes pytest's
report of such a drop an error rather than a warning, so a red on it is a
leak to find and never a filter to relax.

The agent is replaced by `nexttex/scripted_agent.py`, which replays a list
of steps from `tests/scripts/*.json` through the same event queue the real
one writes to. Its `edit` step performs a real write, so the version, the
rebuild, the chip and the undo all run for real; its `permission` step
really does block until somebody answers. The real agent needs an account,
costs money and answers differently every time, which is why none of that
had ever been tested.

`e2e/` is the browser. Each worker starts a TexBang server of its own, shared
by its tests as above: own port, own isolated state directory, own projects,
and an initial lab administrator bootstrapped via `texbang_cli.py init-admin`
so each Playwright context can use a real session cookie.
`e2e/session.ts` installs the session returned by login and opens a clean
URL. The default fixture sets English on first visit. Locale tests use
`test.use({ language: "default" })` for the untouched initial language.

The browser terminal and scripted agent have different entry points.
`e2e/terminal.py` runs as an offline peer under a real PTY. It echoes input
without executing it. The agent API accepts a script name on the first line
of a question, for example `#script:permission`. Both run inside an isolated
test installation.

Browser sign-in runs the offline terminal in the user's temporary home.
It accepts a fixed test code and writes a dummy account record there, so
the real status probe must observe the record after PTY exit. The Python
tests for the standalone login protocol use `tests/fake_claude.py`.
Browser tests exercise the conversation API through authenticated requests
and events, with keyboard and clipboard tests against the live terminal.

`tests/fake_tlmgr.py` is the same shape of stand-in for `tlmgr`, behind
`NEXTTEX_TLMGR`: it answers the file search and the install the way the
real one does, fails the install for one package name with the
stale-mirror message, and writes every argv it saw to the file
`NEXTTEX_FAKE_TLMGR_LOG` names, so `e2e/specs/tex-install.spec.ts` can
press the drawer's Install button twice against a real pdflatex build and
assert what would have been run.

`tests/fake_kpsewhich.py` stands in for `kpsewhich` behind
`NEXTTEX_KPSEWHICH`: it finds every file asked for except those
`NEXTTEX_FAKE_KPSEWHICH_LACKS` names as `file=package` pairs, and finds
those too once the fake tlmgr's log shows their package installed. With
both, `e2e/specs/template-browser.spec.ts` shows the template browser a
TeX that lacks acmart, makes an ACM project, and sees the install happen
and the template stop asking for it, on a machine whose real TeX has
acmart. `tests/test_venues.py` builds every venue template with latexmk
where a TeX is installed and skips where there is none, as on CI.

`tests/fake_pandoc.py` stands in for pandoc behind `NEXTTEX_PANDOC` and
logs its argv to `NEXTTEX_FAKE_PANDOC_LOG`. It follows the export's two
passes: asked for `-t json` it writes a tree with one image for every
`\includegraphics` outside a comment, named as written, and asked to
read that tree back it writes the image sources it was handed on its
second line, so a test sees what each figure became without pandoc.

For anything the page never displays, `e2e/events.ts` subscribes to the
server's event stream from the test process and counts what arrives. A build
of a short document takes about 130 milliseconds, which is less time than
the status dot can be reliably polled for, so a spec that has to prove a
build did *not* happen counts `compile_start` instead of watching pixels.

`frontend/src/tree.ts` is read by the upload chooser rather than the
server: which folders exist, what is already in one, and what "keep both"
will call the new file are all answerable from the tree the rail is already
drawing, so the chooser opens in the same frame the file picker closes in.
The last of those has to agree with `unique_name` on the server exactly,
the chooser quotes the name back before anything is written, which is why
both are tested against the same cases.

`frontend/src/**/*.test.ts` is vitest over the frontend's pure logic,
finding the maths under the pointer, where a diff begins, which completion
list belongs at the cursor, plus a contrast check that parses the palette
out of `styles.css` and measures every text-on-surface pairing the app uses,
in both themes. It found the readability problem that had already been
caught by eye twice. Two more read the source rather than run it:
`frontend/src/kit-rule.test.ts` holds every component to the style guide's
rule of no raw control and no literal size or colour, with no allowance
left for any file, and fails on a transition that spells out one of the
motion tokens' values; and `frontend/src/motion.test.ts` holds
`milliseconds`, which reads a duration token back in whichever unit the
minifier wrote it.

`bench/` is not part of any tier. It builds a project shaped like a thesis,
forty source files, two megabytes of LaTeX, a populated build directory, a
`.git` with a working tree, and measures what the slow paths cost against
the budgets in `bench/thresholds.json`. Those are budgets rather than
records: the point is to notice a change that makes typing slower, on the
day it happens.

`bench/inverse-search/` is the census of the double-click from the page to
the source: it compiles two stress documents, clicks every word on their
pages through pdf.js and `synctex`, and again after lines are added or
deleted above, and writes what each click selected and where the word
really is to `bench/inverse-search/out/`. Run it with `npx vitest run
--config ../bench/inverse-search/vitest.config.ts` from `frontend/`.
`e2e/review/inverse-census.spec.ts` does the same in Chromium through the
real app. Neither is a check; what each failure class taught is a case in
`locate-word.test.ts` and `e2e/specs/inverse-word.spec.ts`.


## The live check that is run by hand

Everything above runs without an account, without a network and without
spending anything, which is what makes it worth running on every change.
The cost is that none of it can tell you whether the model providers still
emit the message shapes the stand-ins replay.

`tests/test_live_agent.py` is that check. It drives the real agent against
a real account and asserts the *vocabulary* rather than the answer, that a
turn still produces `turn_start`, `text`, `text_end` and `done`, and that
`usage` still carries the fields the footer reads. It is skipped unless you
ask for it:

```bash
NEXTTEX_LIVE=1 .venv/bin/python -m pytest tests/test_live_agent.py -q
```

Run it before a release, and after any agent SDK upgrade.

Three things about that file are load-bearing and none of them was there
when it was written, because for three days it was not really running at
all. The guard at the top of `tests/conftest.py` points
`NEXTTEX_CLAUDE_BINARY` at `fake_claude.py` for every test in the suite, and
that is right; it also silently disabled the one file whose whole purpose is
the opposite. Nothing noticed, because the file is opt-in and nobody ran it,
and when somebody did the stand-in printed `unknown command:` and exited 2,
the SDK turned that into a `ProcessError`, and the assertion reported that
the SDK had stopped emitting `text`. That is precisely the upstream change
the file exists to catch, so the check that would have caught a real break
was reporting one that had not happened.

So: an **autouse fixture in that module** puts the real binary back, per
test, after the conftest has imported, for those two tests only, and
`tests/api/test_claude_auth.py` fails if that fixture stops being autouse.
The session **names its model** rather than inheriting whichever one the
account defaults to, because the shapes being asserted can differ by model
and a run that does not say what it charged has not recorded the thing that
makes its answer mean anything. And `collect` **answers permission cards**,
with no. A test that drives a real model cannot also decide which tools it
will reach for: the edit test asks for an edit and the model quite
reasonably runs `grep` first, and a harness with no answer for a card waits
out the full three-minute timeout and reports that as the SDK having gone
quiet. Denying rather than allowing, because a live model on somebody's real
account must never be handed a blanket yes by a test.

The four interactive CLI coding harnesses (CodeX, Agy, Claude Code, and DSH)
are tested at the registry, sandbox, persistent config store, PTY launcher, and
web API layers in `tests/texbang/test_harness_registry_and_sandbox.py`,
`tests/texbang/test_harness_adapters_and_api.py`, and
`tests/texbang/test_web_agent_multiuser.py`. Each user's harness state is stored
and tested in complete isolation without requiring live vendor accounts.

The publishers have a check of the same kind. `tests/test_references.py`
runs the DOI tool and the checker with the network stubbed, and
`tests/test_papers_live.py`, under the same `NEXTTEX_LIVE`, asks Crossref
and doi.org for one paper and one preprint and asserts the vocabulary the
importer, the tool and the checker read: the title as a list, the first
author's family name, the container title, a date. It needs no account,
only a network, which is why it is the one live check a session can run
by hand without spending anything.

The screenshots are the other thing run by hand. `e2e/shots/hero.spec.ts`
writes the README's thirteen (the three hero shots,
`docs/screenshot-light.png`, `docs/screenshot-dark.png` and
`docs/screenshot-white-page.png`, and five light-and-dark pairs of the
projects screen, the settings sheet, the Claude column, the hover cards
and the share sheet) and
`e2e/shots/tutorial.spec.ts` writes the tutorial's figures, each against
a real server with a real build, with
`cd e2e && node_modules/.bin/playwright test --config shots.config.ts`
and the spec's name. They live outside `specs/` and no tier runs them,
because they write into the repository and they are two more browsers on
a machine already running five; run them when the interface changes, look
at what came out, and commit the images with the change that moved them.

`e2e/shots/tour-hero.spec.ts` and `e2e/shots/tour.spec.ts` film the
README's animations the same way, into `docs/tour/`: the hero in both
themes, and the tour's scenes in dark, each following its storyboard, with
what they share in `e2e/shots/tour-kit.ts`. `e2e/shots/recorder.ts`
records the window through the DevTools screencast at full resolution,
with a drawn pointer since headless Chromium has none, and notes where the
camera should look and which waits to play back quickly;
`e2e/shots/animate.py` is the camera, gliding a crop between those marks
and cutting each frame from the full one, so a zoom is as sharp as the
screen. A mark may lift the camera's closest approach for itself, as the
hero's close-up of the typeset page does. The specs film at two times the
window's pixels, and the hero at three, by themselves; `NEXTTEX_SHOT_DPR`
overrides both. The ratio has to be the browser's own, given at launch, as
well as the page's: the screencast sends frames at the compositor's size
and ignores the ratio a context emulates, so before 1 October 2026 every
animation was filmed at one, whatever the variable said. Each animation is an
animated WebP at 25 frames a second, 1280 pixels wide for the hero and
960 for the rest, a few seconds of real use in one to five megabytes;
they were GIFs until 1 October 2026, held by GIF's 256 colours and its
weight to ten frames a second at 640 pixels. The reference search in its
citation scene is answered by a route in the page, as `papers.spec.ts`
does, and its co-author is a second window under another name, since two
installs cannot meet over the loopback transport.

`e2e/shots/fidelity.spec.ts` is the third of these, and the one the visual
overhaul was held to. It renders named surfaces from the running app, in
both themes, as element screenshots rather than pages: a menu, a sheet, a
hover card, the completion list, cropped to the element, so each can be put
beside the direction page's drawing of it. `NEXTTEX_FIDELITY` names the
surfaces, comma-separated, or leaves it empty for all of them, and
`NEXTTEX_FIDELITY_DIR` says where the images go. Each surface in each
theme is a test of its own, with a server and a project of its own, and a
surface that cannot be reached fails its test; `--workers 4` takes the
whole set in a few minutes. It used to render every surface in one test on
one project and write a `.failed.txt` for a surface it could not open: the
surfaces before it had edited the project, so 13 of 98 failed while the run
said "1 passed" (Q-056). The review drivers kept under `e2e/review/` fail
in the same way where they used to skip.

`e2e/shots/sweep.spec.ts` and `e2e/shots/front-sweep.spec.ts` are the two
run at a push and looked through rather than asserted on: the first walks
the workspace at 1600, 1300, 1000 and 800 in both themes, the second the
projects screen and everything that opens over it (the ways-in menu, the
four sheets, the update and report sheets, the guide, the lock's card, the
settings sheet, the two views and the trash's confirm) at those widths
and a phone. `NEXTTEX_SWEEP_DIR` says where the pictures go. What a
redesign gets wrong is the thing nobody asserted, and the front door's
first sweep found the templates' segmented control running off a phone's
sheet.

`e2e/specs/kit.spec.ts` is the check that goes with it. The kit under
`frontend/src/ui` has unit tests that render each primitive on its own;
this spec opens the surfaces a writer sees, a menu, a sheet, the strips
under the panes, a control, and reads what the browser painted against the
scale the direction fixed: the three radii, the two control heights, the
one family, and the two strips meeting at one height on one ground with no
rule above either. A token that is defined and not applied measures nothing,
which is why the numbers are read from real surfaces.

## Platform and cross-platform checks

`tests/test_cross_platform.py` guards against Linux-only module-level imports,
hardcoded machine paths, case-colliding filenames, accidental outbound hosts,
and em dashes across `nexttex/`, `server/`, `texbang/`, `frontend/src/`, and
`docs/`. `tests/test_report.py` and `tests/test_report_windows.py` verify
diagnostics redaction and Windows event log parsing. The `other-platforms` job
in `.github/workflows/python.yml` runs those checks on `windows-latest` on every
push and pull request, and `macos-platform` runs them on `macos-latest` on the
weekly schedule and manual workflow dispatch.

The update leg installs two commits back with the login service, updates by
hand to the previous commit with `update.sh` or `update.ps1` and expects the
hand-over to the pulled script and a restarted service, then moves the
remote to HEAD and presses the button: `tests/lane/drive_update.py` does
what the footer does, and waits for a process with a new boot nonce to
answer on the new commit. Four containers run the shell bootstrap where it
will actually meet a Linux: Debian with a `python3` that cannot make a venv,
Alpine where `sh` is busybox ash and there is no bash, Fedora, and a box
with no Python at all. The browser tier's update spec runs on the Linux
leg against the install just made. The containers clone master from
GitHub and have no Node, so the interface for the tip of master has to be
published, and a dispatch a minute after a push can arrive before it is:
the container job waits for the tip's `interface` run to finish first,
which on the schedule is two calls that say it finished long ago.

The first five dispatches found, in order: the log held half of what its
last line claims; the branch for a machine with no Python had never worked
(`VAR=x curl | sh` sets the variable for curl); two source files differed
only by case, so the interface would not build on macOS or Windows; three
scripts were bash on a platform without one; under PowerShell 5.1 the Python
probe's double quotes were not escaped and git's first stderr line stopped
the update; a named instance's launchers started the default one; the
update script did not restart a launchd agent; and bash 3.2 does not run an
EXIT trap in a pipeline subshell. Not one of them was visible from Linux
with the child processes replaced.

The legacy installer and Windows update workflow have been removed in TexBang,
which deploys as a server via `./texbang-cli`.

**What the lane cannot verify**, and stays a checklist for a person with the
machine in front of them:

- anything that depends on *how* a documented command is invoked rather
  than on what it does. The Windows uninstall's third line kills every
  process whose command line names the install, and a shell handed that
  block as text has the install's path in its own command line, so it
  killed the uninstall that was running it and the three lines after it
  never ran. This job writes the block to a file and runs the file, so the
  text is in no command line and the step passed for years; a person or a
  tool using `powershell -Command` is the case that breaks, and one did on
  23 September 2026;
- that start-at-login actually fires after a reboot, since a runner cannot
  reboot. **Taken by hand on 23 September 2026**: the task registered, the
  machine rebooted, and the server was serving about five minutes later,
  which is the first time that branch has run anywhere but here;
- that the desktop shortcut opens a browser, and starts the server first if
  none is running. **Taken by hand on 23 September 2026**, from a
  OneDrive-redirected Desktop, serving in twenty-five seconds;
- the non-admin Windows account, where the scheduled task cannot be
  registered and the Startup-folder shortcut is used instead: runners are
  administrators. **Taken by hand**, repeatedly: that is the default state
  of the laptop this is tested on, and the restart helper has been seen
  taking the shortcut branch four times;
- a machine with a pre-existing MacTeX or MiKTeX, and the `tlmgr` additions
  on it. **Half taken**: a MiKTeX was installed beside a TinyTeX on 23
  September, which is what found the search order, the ignored `--tex`
  flag and the mismatched toolchain, and what is still untaken is the
  drawer's Install button against a real `mpm`, because a result from a
  mismatched pair would have meant nothing;
- the interactive prompts on Windows, since only the sh bootstrap has pty
  tests. **Still untaken**, and now known to be harder than it looked:
  every automated attempt arrives with a redirected input, which
  `Test-Interactive` correctly reads as unattended, so it takes the
  unattended path and the prompts are never drawn. A person has to do it;
- a slow or failing CTAN mirror in the middle of a TinyTeX install; the
  scheduled shape with `tex=tinytex` installs one, but on a fast mirror;
- anything that depends on how long something takes on a real machine. A
  server started by the logon task took about five minutes from boot to
  answering, where the same build from the desktop shortcut took
  twenty-five seconds; a session watching it nearly called that a failure
  to start. Nothing here measures that and nothing here could.

## Two things the browser tier cannot prove

**A drag is the real gesture, and the shortcut nearly cost a feature.**
Headless Chromium ends an HTML5 drag with `dragend` and no `drop` when the
page has refused it, which looks exactly like the harness being unable to
drag, so the first version of the file-tree spec dispatched the events by
hand with a shared `DataTransfer` and passed. A minimal control page proved
the browser could drop perfectly well, and the fault was ours: a row set
`dropEffect` to "move", the event bubbled to the tree body, which asked the
same question about the project root, said no, and set it back to "none".
Chromium reads the last word. Dragging would have shipped looking right and
doing nothing.

The lesson is worth more than the bug: when a browser feature appears not to
work under test, write the smallest page that uses it before concluding the
harness is at fault. `dragRow` now uses `page.dragAndDrop`.

**The scripted agent calls the memory tool because the script says to.**
`remember.json` proves the plumbing end to end: the tool writes, the panel
shows it, a cleared conversation still carries it into the prompt. What it
cannot prove is that a real model reaches for the tool when a writer says
*remember this*, since the stand-in has no judgement to exercise. That
belongs with the live check above: ask the real agent to remember something,
clear the conversation, and see whether the next one knows it.

## When the harness itself is what failed

`startServer` in `e2e/server.ts` spawns a real server per spec, and two
workers do it at once beside a real LaTeX build, so a slow start is an
ordinary event. It used to wait on one route against one thirty-second
budget and report the same sentence whatever had gone wrong: "the server
never answered". A server that died at import, a port already taken, and a
token the server refused all cost the full thirty seconds and said nothing
about themselves, which is why a single sighting of a slow start in
`tab-strips.spec.ts` could not be acted on.

It waits in stages now, against the same budget: the child staying up,
watched through `exit` rather than `close`; the port binding, probed with a
socket; and the route answering, keeping the last status it refused with.
The failure names the stage that ran out, the elapsed time of the stages
that passed, and the last refusal, on top of the server's own output it
already printed.

The budget was deliberately not widened. Every mechanism above is a case
more time does not fix, and the one case more time would help, a genuinely
cold boot, has no evidence behind it yet; the right order is to instrument
first and widen when a failure says the port was never bound in thirty
seconds. There is no test for this, which is where the line below falls:
it is harness code, and the vitest run is `src/**/*.test.ts` in the
frontend, so covering it would mean a second vitest root dragging
Playwright's types into a jsdom run for one test. It is checked by hand
instead, and these are the three reproductions:

- **A child that cannot start**: `startServer({ XDG_DATA_HOME: "/dev/null/nope" })`,
  which fails in about a second with "the server exited with 1" and the
  server's own last words, where it used to take thirty.
- **A port that never binds**: point the spawn at a command that sleeps.
  The failure says it was waiting for the port to be bound.
- **A route that refuses**: write a different token into the instance's
  `config.json` than the one the fetch carries. The failure says the route
  answered, and with what.

## Browser sessions

Use `openWorkspace` for each independent signed-in browser context.
A second tab in the same context inherits the cookie. Sign-in and bootstrap
tests navigate directly to the base address to start anonymously. Query
parameters do not establish a login. Never put credentials in a test URL.

## Where the line is

Worth its maintenance: anything that asserts a contract, anything that
guards a safety property, path escape, atomic write, undo refusal, the
permission fence, history permanence, an automatic approval still reaching
the record: anything that encodes a bug already paid for, and the handful of
browser specs that prove the core loop still works end to end.

Not worth it: snapshot tests of rendered React, which fail on every
intentional design change and assert nothing about behaviour; a second
browser spec for a variation the first already covers; tests that assert an
exact duration rather than a budget; and anything a unit test can pin down.
Every timing constant in the browser tier is a reason to prefer the layer
below it.

## A stand-in that is kinder than the real thing tests nothing

`ScriptedAgent` exists so the browser tests can drive a whole conversation
without a model, and it stood in faithfully enough that nobody re-read it
when the real agents grew a guard. `ProjectAgent.reset` and
`OpenAIAgent.reset` both refuse while a turn is running, because archiving
the transcript out from under a turn still writing into it leaves the record
and the panel disagreeing. The stand-in did not refuse. So the browser suite
ran the reset path against an agent that allowed exactly the thing the guard
exists to prevent, and would have gone on passing if the guard had been
deleted.

The lesson is not "check the stand-in", which nobody remembers to do. It is
that a duck-typed seam needs one test that runs the same promises against
every implementation behind it. `tests/test_agent_parity.py` is that test:
it asserts the shape, and then the handful of things the interface is
actually built on -- a question always produces a `done`, Stop is never a
silent no-op, a second question while one is running is refused, usage
carries the fields the footer reads. It found three divergences the first
time it ran, in three different classes.

It keeps finding them, which is the point. The review added two more
promises to it and both were kept by exactly one implementation. A question
always produces a `done` was being tested through `interrupt`, and
`interrupt` is not the only way a turn stops: the session reaper cancels one
on eviction and a shutdown cancels one, and neither the OpenAI agent nor the
stand-in said anything at all when that happened, so the panel kept its Stop
button over a turn that had already ended. And `pending_cards`, which a
reloading browser asks for so a card lost with the window can be drawn
again, existed on one of the four. The route asking for it had a `getattr`
default, which is the shape this file's lesson is about: a default in the
caller makes a contract optional, silently, at the one place that can see
every implementation at once. The default is gone and the member is in the
parity list, so the next agent cannot be written without it.

## A curated pair list only covers the pairs somebody thought of

`contrast.test.ts` measures every colour pairing the app uses against WCAG,
and its own comment explains why the list is written by hand: a grep for
every `color` and `background` in the same rule invents pairs that never
meet on screen. That is the right call, and it has a cost that took a while
to surface.

`--surround` is the ground behind the panes, darker than the three surfaces.
The list certified `--ink` against it and stopped there. The projects screen
puts small text on that plane, and `--ink-3` measures **4.17:1** there,
under the 4.5 that small text needs. The unit test could not see it, because
the pairing was not in the list; axe did see it, in the browser, on the real
screen -- and it looked like a flake for a while because the update footer
renders six different states and only some of them carry dim text.

Two lessons rather than one. A hand-curated list needs a rule for what goes
in it: every ground the app paints, against every ink it puts on that
ground. And an intermittent failure in a test that renders a component with
several states is usually the states, not the timing -- calling it flaky and
re-running it is how it survives.

The pairing is now prevented rather than certified. `.nx-on-surround` used to
step the dimmest ink up to `--ink-2` (6.04:1) on the projects screen, the one
place small text sat on the surround; since the screen became a rail beside
the list (`docs/design.md` §44) nothing sits on the surround at all and the
rule is gone. `["ink-3", "surround"]` stays deliberately absent from the
list, with a comment saying that adding it back is meant to fail.

## The surfaces a page-at-rest sweep never sees

axe measures the page as it stands, and a menu is not standing: it exists
for the second between a right-click and a choice. The editor's find field
drew light ink on a white box in the dark theme, 1.24:1, for as long as the
rule that styled it had a selector that matched nothing, and neither
`contrast.test.ts` nor the axe sweep could have said so, one because the
pairing was CodeMirror's own white and not in the palette, the other
because the field only exists once Ctrl+F has been pressed.

`e2e/specs/menus-contrast.spec.ts` opens every menu, popup and floating
panel the way a person does and measures each with `e2e/contrast.ts`,
which walks every run of text and every field inside an element and
composites the colour actually painted behind it, blending the translucent
washes on the way up to the first opaque ground. Three pairings, because the
shell's theme and the editor page's palette can be mixed and a surface
inside the editor host takes the page's palette while one floating over it
is furniture; there were four while a light shell could hold a dark page.
A surface that cannot be opened is reported, not skipped: a
recipe that has silently stopped opening anything measures nothing and
passes. What it found on its first run, beyond the field it was written
for, was the completion list's matched letters on the selected row, the
accent on a tint of itself at 3.6:1 in the light theme. Its `prepare`
makes a comment, through the editor since a comment's anchors are
positions only the editor writes, and puts a file in the trash, so the
Comments and Deleted drawers' row menus are measured with the rest; until
1 October 2026 neither was.

The menu, contrast and clipping checks right-click the page in the live
PDF sheet. The page keeps its place when a redraw replaces the canvas.
Playwright scrolls the page into view and checks where the click will
land in one action.

`e2e/specs/clipping.spec.ts` asks whether text that does not fit is cut
off without saying so. `e2e/specs/spill.spec.ts` asks the other half:
whether it is drawn past its card instead. The writer's report was a URL
pasted into the composer that ran out of its message card, and the sample
project never shows that, because its names have spaces to wrap at. So the
spec sends the scripted agent `tests/scripts/longwords.json`, a reply made
of URLs, paths of underscores, a long heading, inline code and a table,
hovers a tree row whose file name is one long word, and opens the editor's
hover cards on a wide equation, a very tall and a very wide figure, a long
label and a citation with a long title and DOI. For every run of text and
every picture, the nearest ancestor that draws a box, whether by a ground,
a shadow, a border or a clip, must hold it, unless that clip scrolls or
ends in an ellipsis. The hover cards and the links passed on the first
run; the message card, the reply's paths and words, the permission card
and the tree's file card did not.

## Two peers, in one process

Collaboration in TexBang is server-hosted over Yjs CRDT WebSockets
(`server/collab/store.py`, `server/collab/sync.py`, `server/collab/comments.py`),
with multi-user tests in `tests/texbang/test_project_acl_and_collab.py` and
local CRDT/comment tests in `tests/collab/`.

## The bench caught a thirty-four second freeze

`collab.ingest_ms` measures folding an outside change, a `git pull`, an
agent's write, an editor in another terminal, into the shared document. It
was added with a budget of 40 ms and immediately measured **34,000**.

`difflib.SequenceMatcher` is quadratic in the worst case and was being handed
two whole files. Appending one line to a fifty-kilobyte chapter is the most
ordinary thing that can happen to a project, and it would have frozen the
server for over half a minute: on a path with no user-facing progress
indicator, so it would have looked like a hang rather than like slowness.
Trimming the common prefix and suffix first is linear and leaves almost
nothing to compare; it is 3 ms now.

Two things about that are worth keeping. It was not found by a test, because
every test used small files and passed in milliseconds; the bench found it
because the bench builds a project the size of a real thesis. And the
regression guard for it lives in `tests/collab/test_store.py` rather than in
the bench, so an ordinary `scripts/check.sh` would catch it coming back.

**And a bench row can measure nothing, which is worse than measuring the
wrong thing.** `collab.edit_to_disk_ms` was meant to time a settled edit
reaching the disk and for a while timed an `ingest` followed by a flush
that wrote nothing: an ingest is the disk's own change arriving, it marks
the file as already projected, and the observer never dirtied it. The row
said a tenth of a millisecond and the tracker reasoned from that number
about what a version record costs on the event loop. The edit is a
keystroke's now, a transaction on the shared text, and a second row,
`collab.edit_to_disk_with_history_ms`, makes the same edit on a store
with a session attached so the flush records a version too; the
difference between the two, about 1.5 ms on a 900-line chapter, is the
number that argument had been missing. A row that is added to settle a
question should be read once against what the code actually did, not
only against its budget.

## The performance run measured before it changed anything

The run of 1 October 2026 took each proposed saving to a measurement
first and dropped the ones whose cost was not real, so most of its
evidence is one-off numbers in its tracker page. What stays in the
suites is what guards a saving from quietly coming back. Four bench rows
were added: `symbols.after_edit_ms`, a rescan after one chapter changed,
which is one file's parse while each file's findings are kept;
`deps.after_structural_change_ms`, the list of what can be previewed
after a rename, which must not re-parse every file; `latexlog.parse_ms`,
a synthetic log of 72,000 warnings, which must not ask the disk about
each file again; and `project.tree_5000_ms`, a tree with fifty folders of
data files, built beside the thesis so the other rows keep measuring
what they always have. Two browser specs were added:
`e2e/specs/pdf-worker.spec.ts` counts the pdf.js workers three rebuilds
start, and `e2e/specs/image-tabs.spec.ts` closes three figures' tabs down
to `main.tex` and finds no shared text asked for and `main.tex` whole
after eight seconds. The unit tests beside them compare the fast path
with the slow one rather than timing it: `folds.test.ts` and
`after-end.test.ts` insert and delete at every position of a sample and
require the carried answer to equal a fresh one, and
`tests/test_symbols_cache.py` and `tests/test_deps.py` count which files
were parsed.

## The documents name things, and now something checks the things exist

`tests/test_documents_match_the_code.py` reads every document in the repository and asserts that each file path, each `/api/` route and each `NEXTTEX_*` variable written as a name is real. It is not a test of the prose: a sentence can be wrong in ways no test can see, and catching that still means reading the passage next to the code. What it covers is the mechanical half, which is the half that rots silently when something is renamed. The README's own Contents index is in that half: `scripts/readme_index.py` generates it from the headings, and the test asserts the block in the file is the one the headings call for, and that every `#anchor` link in the README reaches a heading.

It exists because of what a documentation sweep turned up. The benchmark table, in the README then and in `docs/guide.md` now, quotes a budget column, transcribed from `bench/thresholds.json` by hand, and the interface bundle row said 782 kB when the file had held 800 since the agent panel rework. So a reader comparing the two numbers in that row was comparing a measurement from one run against a budget from an older one, and nothing anywhere could have noticed. The fourth test in that file checks the budget column against the file it was copied from.

**Its first version did not do that, and the way it was wrong is the interesting part.** It listed the expected cell for each row as a string beside the key, checked the README against that list, and looked at `thresholds.json` only to confirm the key still existed. It was watched to fail, and it did fail, on a README edited to the old number. But that proved the README agreed with the test, not that it agreed with the budget: raising a budget in `thresholds.json` and leaving the README alone would have kept it green, which is the exact drift it was written to catch. A hardcoded expectation is a second transcription, and two transcriptions of the same number are the thing the test was meant to replace. It derives the cell from the value now, since the table's only formatting rule is that four thousand milliseconds is written `4 s`, and it was watched to fail the other way: a budget changed in the file, the README untouched.

**The measured column was left out, and then it drifted too.** The argument for skipping it was that a measurement belongs to the machine that took it, which is true of every timing row and false of exactly one: the interface bundle is the size of `frontend/dist`, so it is the same number wherever it is read. It said 788.0 while the build measured 791.7. There is a test on that one cell now, tolerating half a percent rather than one, because the drift that prompted it was 0.47 percent and a one percent tolerance would have been green for precisely the fault it was written for. It skips when there is no build, since the fast tier does not make one and a test that fails for the absence of an artefact it never asked for is a test people learn to ignore.

The sweep that prompted it found nothing else: every path, route and variable the documents named was real. That is worth knowing, because it says the drift is in the numbers and the narrative rather than in the names, and the numbers now have a test.

Four paths are exempt and each says why, in the file rather than here. They are paths inside a writer's own project, which is gitignored precisely so that none of it is in this repository.

Two documents joined the list when the bug report system landed: `docs/bug-reports.md`, the runbook a fixing session follows, and `CLAUDE.md`, the standing rules an agent session reads first. Both name commands, paths and routes by the dozen, which is exactly the kind of prose that goes stale in silence. The same change taught the name pattern about `.yml`, so the workflows the documents had been naming for weeks are checked too.

## The suite used to sign the developer out of Claude Code

`nexttex/claude_auth.py` looks for the CLI at `NEXTTEX_CLAUDE_BINARY`, then on `PATH`, then at `~/.local/bin/claude`, because a self-hosted install genuinely does sign in with the machine's own `claude`. `tests/api/conftest.py` redirects `XDG_DATA_HOME` and `XDG_CONFIG_HOME` but not `HOME`, so for one day nothing stood between a test and the developer's own login.

The test that did it was `test_the_same_origin_is_not_refused`. It posts to every body-less route to prove the `Origin` check is not a wall in front of the app's own fetches, and one of those routes is `/api/claude/logout`. Being allowed through means reaching the handler, and that handler runs `claude auth logout`, which deletes `~/.claude/.credentials.json`. Nothing failed, because signing out is exactly what the route is for. The whole of the damage was outside the repository, which is why no amount of reading the test output would have shown it.

There are now three guards, and they are deliberately at three different levels.

`tests/conftest.py` points `NEXTTEX_CLAUDE_BINARY` at `tests/fake_claude.py` for the entire session. It is in the root conftest rather than at the call sites so that it covers the tests nobody has written yet.

`test_the_suite_never_reaches_the_real_cli` asserts that `claude_auth._claude()` resolves to the stand-in, so removing that guard fails here rather than on somebody's login.

A session-scoped autouse fixture checks that `~/.claude/.credentials.json` still exists when the run ends. That one is a tripwire around the whole run rather than around the CLI lookup, so it catches a future route or library that reaches the real `claude` by some path nobody has thought of yet. It checks existence and never contents, because a token refresh landing mid-run rewrites the file legitimately and must not fail the suite, whereas a sign-out removes it. On a machine with no Claude Code installed, which is what CI is, it does nothing.

If you are adding a test that exercises signing in or out, point `NEXTTEX_CLAUDE_BINARY` at `tests/fake_claude.py` and set `NEXTTEX_FAKE_CLAUDE_STATE` to a file under `tmp_path`. The browser tier does the same thing in `e2e/server.ts` through `NEXTTEX_FAKE_CLAUDE_AUTH`, which `status` and `logout` both honour.

The way this was found is worth keeping as well, because it generalises to anything that damages the machine rather than the repository. Put a stand-in first on `PATH` that logs its own `argv`, its parent process chain and `PYTEST_CURRENT_TEST`, then run the suite. A full run was reaching the real CLI fifteen times: fourteen `auth status` and one `auth logout`. That turns a theory into a recording, and it is safe, because the suite hits the stand-in rather than the real thing.

## The fix run added four kinds of test, and each is a way of asking a question the old tiers could not

The September 2026 review found 126 things and the run that fixed them added about a hundred and fifty tests. Most are ordinary: a route asked the question its record described, a helper pulled out of a component so vitest could see it. Four are different in kind, and they are worth naming because each is a shape the next run can reuse.

**A subscriber reads state on connect, so a dropped event has a fourth ending.** A build has three endings a browser could see, `compile_start`, `compile_done` and `compile_error`, and every one of them is published to whoever is subscribed at that moment. A tab that connects late, or reconnects after a lapse, heard none of them and stayed drawn as compiling for ever. `server/session.py` now answers a `compile_state` snapshot on every `onopen`, the way the agent's `busy` was already answered, and `tests/api/test_compile_state.py` asks the snapshot mid-build and on a quiet project. `frontend/src/compile-state.test.ts` stages the dropped stream, which a browser test cannot do on purpose, and `e2e/specs/compile-state.spec.ts` holds the visible half: a first build is never drawn as a finished empty one.

**A structural test for what a colour test cannot resolve.** `frontend/src/contrast.test.ts` computes contrast from the stylesheet's hex values, and the three derived tokens, `--line`, `--pen-wash` and `--hint-wash`, are `color-mix()` expressions it cannot evaluate. The light theme's furniture block moved `--ink-3` without moving `--line`, so every separator in that theme was drawn at half the contrast the dark theme gave it, and the test was blind to it by construction. The guard is structural rather than numeric: every block that declares an ingredient must declare the mixtures made from it. It cannot say whether the mixture is right, only that it was not forgotten, which is exactly the fault.

**A rule table keyed on another tool's numbers carries a trigger per row.** `nexttex/lint_explain.py` explains chktex's warnings in English, keyed on the number chktex prints. The failure that design invites is a number read out of a comment and wrong, so the drawer confidently explains a warning the writer is not looking at. Every rule therefore carries the fragment of LaTeX that provokes it, and `tests/test_lint_explain.py` runs chktex over all of them and asserts each number comes back. It also reads the muted list out of `.chktexrc` rather than from a list in the test, so a mute added later cannot leave English behind for a warning nobody can see. Checking the numbers this way found one comment in that file that could not be substantiated.

**A performance regression on a keystroke path is held by counting, not timing.** The scoped word count ran texcount on every arrow key, because the span it counts is computed from the cursor and the outline and both went into the effect's dependencies. A timing assertion would be flaky on a shared runner and would not say what was wrong. `e2e/specs/toolbar.spec.ts` counts requests to the words route across eight arrow keys instead and allows one; the number is exact and the failure names the cause.

**And the live test is back on.** `tests/test_live_agent.py` had been pointed at the stand-in with everything else, which made it a test of the stand-in. It restores the real binary for its own two tests only, on `claude-sonnet-5`, with the permission card answered by denying everything outside the project, and runs only under `NEXTTEX_LIVE=1`. The review drivers under `e2e/review/` are the other half of that: not checks, but the scripts that reach each finding, run once more at the close to watch each print the fixed state.

## A store whose layout changes owes a test that reads the old one

The backlog run rekeyed the version history from the slug of each file's path to the collaboration manifest's file id, which is the first time a file under `.nexttex/` changed shape after installs had written it. `tests/test_history_migration.py` is the shape of test that change owes: build the old layout by hand, with `log/<slug>.jsonl` files and a `paths.json`, migrate it against a list of manifest records, and read every past back through the new keys. The cases are the ones that would have shipped corrupted under the rule that first looked right. A file renamed away and a new file born under its old name, where the new file's random id and the old file's log at the new slug would hand the first file the second file's past; a trashed file and the live file that took its name, cut at the deletion line; two trashed files under one name, taking their segments in trash-ledger order; a forgotten file's purge floor with no record behind it. Two of the tests interrupt the migration, once before the marker and once between the moves, at the moment one target has overwritten a source another target still needs, and then run it again: the staged copies of the sources are what make the rerun read the same pasts, and the tests are what keep that true. A history nothing binds keeps the old layout, and a test pins that too, because the bench and the bare unit tests are exactly such histories.

The rekey also moved a question onto a worker thread. The history records versions off the loop, and it now asks the store for a file's key there, which can mean adopting a file the manifest has not seen and writing a pycrdt map, the one thing the architecture document says never to do from another thread. `tests/collab/test_store.py` asks for an unadopted path's key from `asyncio.to_thread` and asserts the answer was computed on the loop's thread, which is the hop `CollabStore.key_for` makes and the reason `History.forget` resolves its key before taking the history lock.
