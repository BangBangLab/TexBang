> **TexBang**（BangBangLab）基于 [OmniTex](https://github.com/Kurayuri/OmniTex) 与 [NextTex](https://github.com/dakshitha-a/NextTex) 分叉而来，面向实验室内部多人实时协作编辑、邮箱邀请注册、站内项目共享、隔离 SSH 凭据以及原生 SSH + AI Agent（MCP / REST）协同写作。完整部署与使用指南见 [TexBang 实验室平台指南](docs/texbang-guide.md)。
>
> **OmniTex** 基于 NextTex 提供 PDF 和 HTML 预览、离线网页导出及 SSH 项目。工具链要求、本机启动方式和可选的 Nginx 网关见[中文部署指南](docs/omnitex-deployment.md)。
>
> The badges below track upstream NextTex. For deployment on this fork, follow the [OmniTex deployment guide](docs/omnitex-deployment.md).

<div align="center">

<img src="docs/logo.svg" width="72" alt="">

# NextTex

**Write LaTeX on your own computer, watch the page typeset as you type, and
bring in an AI agent when you want one.**

Like a Jupyter notebook for papers.

[![release](https://img.shields.io/github/v/release/dakshitha-a/NextTex?color=8b55b3&label=release)](https://github.com/dakshitha-a/NextTex/releases)
[![tests](https://img.shields.io/github/actions/workflow/status/dakshitha-a/NextTex/python.yml?branch=master&label=tests)](https://github.com/dakshitha-a/NextTex/actions)
![runs on](https://img.shields.io/badge/runs%20on-Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-3b6fb6)
[![license](https://img.shields.io/badge/license-MIT-6b7280)](LICENSE)

**[Install](#install)** · **[Tour](#a-quick-tour)** · **[Docs](#learn-more)**
· **[Report a bug](#found-a-bug)**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/tour/hero-dark.webp">
  <img alt="Typing a sentence into the abstract; up close on the typeset page, the new sentence appears a moment later, and a double-click on the page puts the caret back on the line that set it." src="docs/tour/hero-light.webp" width="880">
</picture>

<sub>Type a sentence, and the page catches up. Double-click the page, and you are back on the line.</sub>

</div>

<table>
<tr>
<td align="center" width="33%"><img src="docs/tour/icon-machine.svg" width="32" alt=""><br><b>Runs on your machine</b><br><sub>Start it, and it opens in a browser tab.</sub></td>
<td align="center" width="33%"><img src="docs/tour/icon-file.svg" width="32" alt=""><br><b>Your files stay LaTeX</b><br><sub>The folder still compiles anywhere else.</sub></td>
<td align="center" width="33%"><img src="docs/tour/icon-shield.svg" width="32" alt=""><br><b>Nothing is uploaded</b><br><sub>No account and no telemetry.</sub></td>
</tr>
</table>

## Install

These commands install upstream NextTex.

**macOS and Linux**

```bash
curl -fsSL https://raw.githubusercontent.com/dakshitha-a/NextTex/master/scripts/install.sh | sh
```

**Windows**, in PowerShell

```powershell
irm https://raw.githubusercontent.com/dakshitha-a/NextTex/master/scripts/install.ps1 | iex
```

1. **Answer two questions.** Where to put NextTex, and whether its plan looks
   right.
2. **Open the link it prints.** It carries a key, just like the link `jupyter
   notebook` gives you.
3. **Open the example.** Choose *Other ways in*, then
   `examples/minimal-article`, and type into the abstract.

The first install takes about twenty minutes, mostly downloading TeX. After
that it starts with your computer.

> [!WARNING]
> Anyone with that link can open your projects. Treat it like a password.

<details>
<summary><b>What the installer asks, and what it does</b></summary>
<br>

It looks at your machine first and lists what it found: what is already here,
what it will download and how big each one is, and what you need to install
yourself, with the command for your platform. Then it shows a numbered plan.
Press return to accept it, type a number to change one item, or `q` to stop.
Nothing interrupts you after that.

If something fails, you get the real error and the path to the full log, and
running it again picks up where it stopped. [More about the
installer](docs/install.md#installing)

</details>

<details>
<summary><b>Start, stop and update by hand</b></summary>
<br>

NextTex updates itself from the projects screen: the update button lights up
when a new version has passed its tests. A tab left open across an update
says so and offers Reload, or reloads itself if you are not looking at it.
The commands for starting, stopping and updating by hand on Linux, macOS
and Windows are in [docs/install.md](docs/install.md#running-it).

</details>

<details>
<summary><b>Uninstall</b></summary>
<br>

Four things to remove, per platform, and your projects are never touched. [The
steps](docs/install.md#uninstalling)

</details>

## A quick tour

<table>
<tr>
<td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/tour/hero-dark.webp"><img src="docs/tour/hero-light.webp" alt="The page following the typing" width="380"></picture></td>
<td width="50%">

### The page follows your typing

Stop for a moment and the page redraws, about two seconds later. Only the
chapter you are in is rebuilt, so a forty-file thesis keeps up. Open the
project again tomorrow and the source and the page are where you left them.

[How the build works →](docs/guide.md#the-page-follows-your-typing)

</td>
</tr>
<tr>
<td>

### Errors in plain English

`Missing $ inserted` becomes *Maths outside maths mode*, with what to do about
it. It also says which error to fix first. No AI involved.

[More on errors →](docs/guide.md#it-tells-you-what-the-error-means)

</td>
<td><img src="docs/tour/errors.webp" alt="A missing dollar sign; the strip counts one error; the Build drawer explains it in plain words; the fix makes it go away." width="380"></td>
</tr>
<tr>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-hover-detail-dark.png"><img src="docs/screenshot-hover-detail-light.png" alt="A figure's card beside its row in the Files drawer, and a table drawn over its source." width="380"></picture></td>
<td>

### See it without building

Rest the pointer on a formula, a table, a figure or a `\ref`, and it appears
drawn, right beside the source.

[More on hover cards →](docs/guide.md#panes-and-two-modes)

</td>
</tr>
<tr>
<td>

### Every pause is a version, and git when you want it

There is no save button and nothing to lose. Each pause is kept, and the trash
never empties itself. A file's whole history downloads as an audit trail, and
a project can keep every version rather than thinning old ones.

When you do use git, it is one drawer: see what changed, commit and push, pull.

[More on history and git →](docs/guide.md#every-pause-is-a-version)

</td>
<td><img src="docs/tour/history-git.webp" alt="A paragraph deleted and brought back from History, then committed from the Git drawer." width="380"></td>
</tr>
<tr>
<td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-agent-dark.png"><img src="docs/screenshot-agent-light.png" alt="The agent column mid-turn: a plan ticking itself off, an edit with Show and Undo, and a card asking before it runs a script." width="220"></picture></td>
<td>

### An agent that works on your paper with you

Ask it for what you would ask a sharp co-author:

- **Write.** Draft a section, tighten a paragraph, answer a referee.
- **Draw.** A TikZ diagram from a sketch you paste in.
- **Tabulate.** Turn a spreadsheet into a clean booktabs table.
- **Plot.** Point it at your data. It writes a Python script, runs it, and
  puts the figure in your paper. The script stays in your project, so
  redrawing is one run away.
- **Review.** Read your draft as a kind mentor, or as the toughest referee.

If you can describe it, you can ask for it.

Every edit shows up with an undo, and it asks before running anything. Its
answers show their equations typeset, with your own macros. Use Claude,
OpenAI, a model on your own machine, or none.

With Claude, the column's foot shows how full the conversation is and how
much of your plan you have used, and a long conversation is summarized
before it gets heavy. Turn on remote control, and you can reach your
project's agent from claude.ai/code, the Claude app or your other Claude
Code sessions while the project is open. Every conversation has a name,
and an old one can be picked up again from Past conversations, with
Claude's memory of it. Ask it for a page and it publishes one you can open
or send a link to.

[More on the agent →](docs/guide.md#the-agent)

</td>
</tr>
<tr>
<td>

### Citations it cannot invent

Every reference comes from the publisher's own record, found by DOI, or for a
book from a library catalogue by its ISBN, with a reminder to check it against
the title page. There is no path from the model's memory to your `.bib` file.
A source with nothing to look up, an old thesis or a program, is marked
checked by hand, by you.

[More on references →](docs/guide.md#it-cannot-invent-a-citation)

</td>
<td><img src="docs/tour/citations.webp" alt="A search in the References drawer and Add; the new key chosen from the completion list after typing \cite{; then, up close on the page, its number in the sentence and its entry in the reference list, set from the publisher's record." width="380"></td>
</tr>
<tr>
<td><img src="docs/tour/download.webp" alt="The Download drawer: one block per document, a chip per format, and the Word file it makes." width="380"></td>
<td>

### Download as PDF, Word, HTML or Markdown

Every document in the folder gets its own PDF. With pandoc installed, Word,
HTML and Markdown sit beside it, with citations resolved and figures included.

[More on downloads →](docs/guide.md#a-project-on-disk)

</td>
</tr>
<tr>
<td>

### Figures from a script, run where you write

The script that draws a figure lives in your project and opens in the
editor like any file. Change it, press Ctrl-Enter, and the figure appears
beside it. The page picks it up on its next build.

Any text file opens the same way: a program's input or output, a
molecule's `.xyz`, source in Fortran, C++ or Julia, drawn in its own
language.

[More on figures →](docs/guide.md#it-draws-a-figure-from-your-data)

</td>
<td><img src="docs/tour/script.webp" alt="Figure 1 on the page with a grey fit line; in the script that draws it, the colour is changed to crimson and Ctrl-Enter runs it; the new figure appears beside the script, then on the page." width="380"></td>
</tr>
<tr>
<td><img src="docs/tour/together.webp" alt="A co-author's named cursor arrives in the paragraph and types a sentence, live." width="380"></td>
<td>

### Write together, with no server

Share a project and your co-author gets a whole copy. You see their cursor,
with their name, as they type. Work done offline merges when you reconnect.

Your two computers talk directly, encrypted. There is no account and nothing
in the middle.

[How sharing works ↓](#writing-together)

</td>
</tr>
<tr>
<td>

### Start from your venue's template

ACM, IEEE, Springer, Elsevier, AMS, REVTeX, Oxford, a thesis or a CV, each
on the publisher's own class, which NextTex installs if your TeX lacks it.
For the conference kits nobody may pass on, it says where to get them.

[More on templates →](docs/guide.md#a-project-on-disk)

</td>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="docs/tour/templates-dark.webp"><img src="docs/tour/templates-light.webp" alt="The template browser: a search field, chips for each kind, the conference templates with ACM chosen, and a guide to ICML opened to its steps and the official page." width="380"></picture></td>
</tr>
<tr>
<td><img src="docs/tour/page.webp" alt="Asked to explain why Figure 1 needs two time constants, the agent publishes a page; Open shows it: the paper's figure, then the derivation in four steps with its maths typeset." width="380"></td>
<td>

### Pages you can send

Ask the agent to explain something and it can publish a page: a derivation
worked step by step, a table for a co-author, a summary to read on your
phone. The maths is typeset with your own macros, the figures are the ones in
your project, and an equation can be quoted straight from your source.

Before you see it, NextTex opens the page in a browser and tells the agent
what went wrong, so a broken page gets fixed rather than handed to you. Each
page gets an icon for its browser tab, and opens in the same light or dark
theme as NextTex. Open it, or copy the link.

[More on pages →](docs/guide.md#it-publishes-a-page-you-can-send)

</td>
</tr>
</table>

<details>
<summary><b>And a lot more</b>: a submission checklist, spelling, comments, a bibliography from a folder of papers…</summary>
<br>

- **Before you submit.** A checklist for undefined references, leftover TODOs,
  page limits and blind review, and, when you ask, a citation since retracted
  or a preprint since published.
- **A reply to the reviewers**, written from the open comments, each point
  leading back to its text.
- **A source bundle for the upload**: the files the document uses and its
  `.bbl`, comments stripped if you like.
- **Every figure and table in one list**, with its number and page, and the
  ones the text never mentions marked.
- **Limits in view.** A word limit on the abstract or a section, counted beside
  it in the outline, and the pages against the page limit under the source.
- **Spelling in five languages**, and grammar in English, all on your machine.
  English spelling knows the words of science papers too, so "enthalpy" and
  "eigenvector" go unmarked.
- **Comments and suggested edits**, for co-authors or as notes to yourself.
- **Several documents in one folder**, each with its own PDF. There is no main
  file.
- **A folder of papers becomes a bibliography**, each one checked against its
  PDF.
- **Links on the page.** Click a contents entry, a reference or a citation in
  the preview and it takes you to the section, figure, table, equation or
  bibliography entry it names, when the document loads hyperref.
- **A citation opens its paper.** Hover a `\cite` and press Open PDF, or click
  its entry in the typeset bibliography. NextTex finds the PDF wherever it is
  in the project, by its name, its DOI or the link Zotero or JabRef wrote, and
  opens the DOI page when there is no PDF.

  <picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-cite-paper-dark.png"><img src="docs/screenshot-cite-paper-light.png" alt="A citation's card over its line in the editor: the book's title and author, the path of its PDF three folders down, and Open PDF before Find references and Rename." width="400"></picture>

- **Vim or Emacs keys**, a white page in a dark theme, and colour for commands
  if you like it.

[The full guide →](docs/guide.md)

</details>

## Writing together

Sharing in NextTex works like handing someone a copy of the folder that keeps
itself up to date.

1. **Share.** Press *Share* on the project's row. NextTex makes an invite.
2. **Send the invite.** Send it the way you would send a password. It works
   once, then expires.
3. **They open it in their NextTex.** They get every file and its history, in
   a folder of their own.

From then on, the two copies stay in step.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/collab-dark.svg">
  <img alt="Two NextTex installs, each holding a whole copy of the project, connected directly and encrypted to the other's key. A relay forwards ciphertext only when a direct route cannot be made. There are no accounts and nothing in the middle." src="docs/collab-light.svg" width="760">
</picture>
</p>

| When this happens | NextTex does this |
|---|---|
| You both type at once | You see each other's cursor, with a name, live. |
| One of you was offline | The edits merge when you reconnect. Nothing is refused. |
| You both rewrote the same paragraph | Both versions are kept, one after the other. You keep one, or both, with one click. |
| You want to suggest a change | Leave a comment, or suggest new words. They accept it with one press. |
| You lose your folder | Nobody else is affected. You rejoin from your co-authors, with no new invite. |
| Someone wants out | Anyone can leave, and their copy stays theirs. |
| A file was deleted long ago | Once everyone has seen it go, the shared record forgets it 30 days later, so joins stay quick. Your own copy keeps its history. |

Some files are yours alone. A link to a file outside the project is not
shared, since what it points at is not the project's to send. Nor are TeX's
leftovers beside a document, such as `main.aux` and `main.log` beside
`main.tex`, or folders named `build` or `out`. A file that is not UTF-8, such
as an old program's log, is shared as it is, byte for byte. You can add to the
list in *Settings*, under *This project*, or with *Stop sharing this* on a
file's menu. The list is kept in `nexttex.toml`, so everyone in the project
agrees on it. A file that goes on the list stays on every disk, and from then
on each copy is its owner's. The file tree marks such a file *not shared*.

### The always-on host

Your co-author writes at night, and you write in the morning. Without help,
your edits only cross when you are both online. An always-on host fixes that.
It is an ordinary NextTex on a machine that stays on. It keeps a copy of every
project you share, and passes edits along whenever anyone is online.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/host-dark.svg">
  <img alt="Three writers' computers, each connected to one always-on host in the middle. A writer online in the morning and one online at night both reach the host, so their edits cross even though they are never online together." src="docs/host-light.svg" width="760">
</picture>
<br>
<sub>Each writer still runs their own NextTex, with their own name and their own agent. The host only keeps the shared projects in step.</sub>
</p>

**Set one up**

1. **Install NextTex on the machine that stays on**, the usual way.
2. **Turn it on.** In its *Settings*, open *This install* and switch on
   *Always-on host*. It shows a pairing code.
3. **Pair each writer once.** Each writer opens *Settings*, *Hosts*, *Add a
   host*, and pastes the code.

That is all. Every project a paired writer shares is now kept on the host too.
Nobody has to open anything there, and it builds no PDFs for projects nobody
opens.

| | Without a host | With a host |
|---|---|---|
| **Edits cross** | When you are both online | Whenever either of you is online |
| **Accounts** | None | None |
| **What it needs** | Nothing | One machine that stays on |

<details>
<summary><b>Make the host start when its machine starts</b></summary>
<br>

On Linux, the host's settings offer *Start at boot*, or tell you the one
command to run. On Windows, run the installer's task helper with `-AtStartup`
from an administrator's PowerShell. A Mac starts NextTex only once somebody
logs in.

</details>

<details>
<summary><b>Who can do what, and what "removing" means</b></summary>
<br>

Nobody owns a shared project. Anyone in it can invite, remove or leave.
Removing somebody stops the syncing, but it cannot take back the copy they
already have. Sharing needs Linux, Windows, or a Mac with Apple silicon. [More
on sharing](docs/guide.md#writing-it-with-somebody-else)

</details>

## Choose your agent, or go manual

| | Claude | OpenAI | A local model | Manual |
|---|---|---|---|---|
| **You need** | The Claude app, signed in | An API key | Ollama, LM Studio or vLLM | Nothing |
| **Your words go to** | Anthropic | OpenAI | Nowhere | Nowhere |

You choose when NextTex first opens, and you can change it any time. Going
manual is a real option. Everything else still works.

> [!NOTE]
> Using AI writing in publications and academic work is your call, and your
> responsibility.

## Requirements

You need **git**. The installer fetches Python and TeX for you, and the agent
if you choose one.

Left running, NextTex uses about 90 MB of memory and almost no processor. An
install is about 300 MB, plus about 460 MB for TeX.

<details>
<summary><b>Everything it can use, and what each one is for</b></summary>
<br>

pandoc for Word, HTML and Markdown downloads, poppler's `pdftotext` for a
folder of papers, `gh` for a backup to GitHub, Tailscale to reach NextTex from
your other machines, and a few more. [The full
table](docs/install.md#requirements)

</details>

## Keyboard shortcuts

| Mac | Windows and Linux | Does |
|---|---|---|
| <kbd>⌘</kbd> <kbd>K</kbd> | <kbd>Ctrl</kbd> <kbd>K</kbd> | Find any action, setting or file |
| <kbd>⌘</kbd> <kbd>↵</kbd> | <kbd>Ctrl</kbd> <kbd>↵</kbd> | Show this line on the page |
| Double-click the page | Double-click the page | Select the word in the source that set it |
| <kbd>F8</kbd> | <kbd>F8</kbd> | Next error |
| <kbd>⌘</kbd> <kbd>B</kbd> | <kbd>Ctrl</kbd> <kbd>B</kbd> | Hide or show the side drawer |
| <kbd>⌘</kbd> <kbd>⌥</kbd> <kbd>A</kbd> | <kbd>Ctrl</kbd> <kbd>Alt</kbd> <kbd>A</kbd> | Open the agent |
| <kbd>⌘</kbd> <kbd>⇧</kbd> <kbd>F</kbd> | <kbd>Ctrl</kbd> <kbd>Shift</kbd> <kbd>F</kbd> | Find and replace in every file |
| <kbd>⌘</kbd> <kbd>⌥</kbd> <kbd>R</kbd> | <kbd>Ctrl</kbd> <kbd>Alt</kbd> <kbd>R</kbd> | Reading mode: the page fills the window |

[Every shortcut →](docs/keyboard.md)

## What leaves this machine

Only what you ask for. There is no telemetry: it is not switched off, it was
never written.

| What | Where it goes | When |
|---|---|---|
| Your messages to the agent | Anthropic or OpenAI, or nowhere for a local model | When you use that agent |
| Remote control | Anthropic, through the Claude CLI | Only for a project you turn it on for |
| A page the agent published | Google Fonts, if the page uses them | When you open the page |
| Reference searches | Crossref, OpenAlex, Semantic Scholar, arXiv, doi.org | When you search |
| A book's record, by ISBN | Open Library, then Google Books | When you add or check a book |
| The update check | GitHub | When the projects screen opens |
| Shared projects, encrypted | Each other, or iroh's relays | Only after you share |
| Installer downloads | TeX, Claude, uv | Once, as the plan says |
| A package for a figure | pypi.org | Only when you press Install |
| A spelling list | cdn.jsdelivr.net | Once, for German, French, Spanish or Portuguese |
| A paper or repository you bring in | arxiv.org, or the git host you typed | When you type its address |

<details>
<summary><b>Every host by name, and what each request carries</b></summary>
<br>

1. **The agent:** what you send it goes to Anthropic or OpenAI. When the
   OpenAI provider points at a local server, it goes nowhere. A page it
   publishes is opened in a sandbox that may load fonts from
   `fonts.googleapis.com` and `fonts.gstatic.com` and nothing else; what
   you tick or type on the page goes only to your own install, which
   keeps it with the page.
2. **References:** Crossref, OpenAlex, Semantic Scholar, arXiv and `doi.org`.
   A book's ISBN, or its title and first author when a book entry has no
   ISBN, goes to `openlibrary.org`, and to `www.googleapis.com` when Open
   Library does not know it. Neither is sent a contact address or a key.
   None of them is sent your email address unless you give one under
   **Contact for reference lookups** in Settings, This install. Crossref
   and OpenAlex answer sooner and refuse less when a lookup says who is
   asking, so a long bibliography checks better with one. Lookups keep
   each service's pace, and an entry a refusing service could not look up
   is reported as not checked rather than as a problem.
3. **The installer**, and only what its plan said: TinyTeX from `yihui.org`
   and `tinytex.yihui.org`, the Claude CLI from `claude.ai` if you chose it,
   and `uv` from `astral.sh` when this machine's Python cannot make a virtual
   environment. It opens a two-second connection to each first, so being
   offline is something you are told.
4. **GitHub:** whether this install is behind, whether the next commit passed
   its tests at `api.github.com`, and the interface for the commit it is on.
   Nothing about you or your documents goes with these. *Report a problem*
   opens a GitHub page in your own browser, with a report you have read first.
5. **Only if you agree:** `pypi.org`, when a figure needs a Python package.
   Installing it is your press.
6. **Only once you share a project:** iroh's discovery at `dns.iroh.link` and
   its relays at `relay.n0.iroh.link`, so two collaborators can find each
   other through home routers and university firewalls. A relay forwards
   ciphertext. It can see that two endpoints are talking and roughly how much,
   never a document, a file name or who you are. On the same network, nothing
   goes through a relay. A project you have not shared contacts none of it.
7. **Only when you bring a project in:** `arxiv.org` for a paper's source, and
   the git host whose URL you typed.
8. **Only for German, French, Spanish or Portuguese:** that language's word
   list from `cdn.jsdelivr.net`, once per machine, checked against a hash
   NextTex carries.

That is the whole list, and a test fails if a new host appears in the code
without this section changing. How sign-in, passwords and TLS work is in
[docs/install.md](docs/install.md#access-tls-and-why-tailscale-is-in-here).

</details>

## Learn more

| Read | For |
|---|---|
| [Your first session](docs/first-session.md) | A twenty-minute walk through the app, with a deliberate mistake. |
| [The guide](docs/guide.md) | Every feature, explained properly. |
| [Install and update](docs/install.md) | Running it by hand, updating, uninstalling, and Windows notes. |
| [Every shortcut](docs/keyboard.md) | The full keyboard. |
| [How it works inside](docs/architecture.md) | The architecture, for anyone reading the code. |

There is also a tutorial inside the app, at the foot of the settings sheet.

## Found a bug?

On the projects screen, press **Report a problem**. It copies a report with
every secret removed and opens the GitHub issue form. Paste it in, and say
what you expected. [What happens next →](docs/bug-reports.md)

## Licence

MIT. See [LICENSE](LICENSE).

NextTex was built for writing scientific papers: documents that live in git,
carry a bibliography, and get rewritten more often than written. Issues are
welcome; pull requests are not promised.
