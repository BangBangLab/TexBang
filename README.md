<div align="center">

<img src="docs/logo.svg" width="72" alt="">

# TexBang

**Self-hosted, multi-user collaborative LaTeX workbench for research labs,
with live typeset previews, isolated SSH workspaces, and native AI agents.**

Built for teams writing papers together: real-time Yjs collaboration,
invite-only accounts, `bubblewrap` compile sandboxing, and native MCP / REST
integration for external Coding Agents.

[![python](https://img.shields.io/github/actions/workflow/status/BangBangLab/TexBang/python.yml?branch=main&label=python)](https://github.com/BangBangLab/TexBang/actions/workflows/python.yml)
[![interface checks](https://img.shields.io/github/actions/workflow/status/BangBangLab/TexBang/checks.yml?branch=main&label=interface)](https://github.com/BangBangLab/TexBang/actions/workflows/checks.yml)
![runs on](https://img.shields.io/badge/runs%20on-Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-3b6fb6)
[![license](https://img.shields.io/badge/license-MIT-6b7280)](LICENSE)

**[Quick start](#quick-start)** · **[Tour](#a-quick-tour)** ·
**[Lab collaboration](#writing-together-in-a-lab)** ·
**[Docs](#learn-more)** · **[Report a bug](#found-a-bug)**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/tour/hero-dark.webp">
  <img alt="Typing a sentence into the abstract; up close on the typeset page, the new sentence appears a moment later, and a double-click on the page puts the caret back on the line that set it." src="docs/tour/hero-light.webp" width="880">
</picture>

<sub>Type a sentence, and the page catches up. Double-click the page, and you are back on the line.</sub>

</div>

<table>
<tr>
<td align="center" width="33%"><img src="docs/tour/icon-machine.svg" width="32" alt=""><br><b>Self-hosted for your lab</b><br><sub>Single-process FastAPI + SQLite WAL + Yjs CRDT, with invite-only accounts.</sub></td>
<td align="center" width="33%"><img src="docs/tour/icon-file.svg" width="32" alt=""><br><b>Your files stay LaTeX</b><br><sub>Plain folders on disk or remote SSH hosts. Compiles anywhere else.</sub></td>
<td align="center" width="33%"><img src="docs/tour/icon-shield.svg" width="32" alt=""><br><b>Sandboxed and private</b><br><sub>Zero telemetry, Fernet secret encryption, and Linux bubblewrap isolation.</sub></td>
</tr>
</table>

> **中文用户**：完整的实验室部署、管理员初始化、邮箱邀请、隔离 SSH 密钥、MCP / REST Coding Agent 接入与在线备份指南见 [TexBang 实验室平台指南](docs/texbang-guide.md)。

## Quick start

TexBang runs on a Linux lab server (Ubuntu 22.04+ / Debian 12+ recommended) or
a local workstation with **Python 3.10+**, **Node.js 20+**, **TeX Live**,
**git**, and (on Linux) **bubblewrap** (`bwrap`).

```bash
# 1. Clone and install Python + frontend dependencies
git clone https://github.com/BangBangLab/TexBang.git
cd TexBang
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cd frontend
npm ci
npm run build
cd ..

# 2. Create the initial lab administrator (or use the /bootstrap URL printed on first boot)
./texbang-cli init-admin --email admin@lab.edu --name "Lab Admin"

# 3. Start the single-process server
.venv/bin/python -u server/run.py --host 127.0.0.1 --port 8450
```

1. **Sign in as admin** at `http://127.0.0.1:8450` (or open the one-time
   `/bootstrap?token=...` link printed on first start if you skipped
   `init-admin`).
2. **Invite lab members** from **Admin -> Invites** or via
   `./texbang-cli invite --email member@lab.edu` (or enable deployment-time
   open member self-registration via `TEXBANG_ALLOW_SELF_REGISTER=1` /
   `--allow-self-register` with SMTP configured).
3. **Deploy behind HTTPS** with Nginx (see `deploy/nginx/tex.conf.example` and
   [docs/texbang-guide.md](docs/texbang-guide.md)).

> [!IMPORTANT]
> Run TexBang as a single worker process. Live project sessions and the Yjs
> CRDT synchronization hub (`SyncHub`) live in one process event loop.

## A quick tour

<table>
<tr>
<td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/tour/hero-dark.webp"><img src="docs/tour/hero-light.webp" alt="The page following the typing" width="380"></picture></td>
<td width="50%">

### The page follows your typing

Stop for a moment and the page redraws, about two seconds later. Only the
chapter you are in is rebuilt, so a forty-file thesis keeps up. Both PDF and
HTML paper previews stay in sync with your cursor.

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

There is no save button and nothing to lose. Each pause is kept with member
and agent attribution, and the trash never empties itself. A file's whole
history downloads as an audit trail, and git lives in one drawer: diff,
commit, push, and pull.

[More on history and git →](docs/guide.md#every-pause-is-a-version)

</td>
<td><img src="docs/tour/history-git.webp" alt="A paragraph deleted and brought back from History, then committed from the Git drawer." width="380"></td>
</tr>
<tr>
<td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-agent-dark.png"><img src="docs/screenshot-agent-light.png" alt="The agent column mid-turn: a plan ticking itself off, an edit with Show and Undo, and a card asking before it runs a script." width="220"></picture></td>
<td>

### Multi-user Web Agent & external MCP Agents

Bring AI into the manuscript from the browser or directly from your GPU node:

- **Shared & private Web Agent threads.** Team members run concurrent
  conversations with isolated per-conversation runtimes, a lab LLM gateway or
  personal API key overrides, and role-checked permission cards.
- **Native SSH / Coding Agent MCP & REST.** Issue scoped, revocable
  `tb_agt_*` project tokens for Claude Code, Codex, or OpenCode running on
  remote servers. Edits stream live into Yjs CRDT documents with real-time
  Agent presence badges.
- **Write, draw, tabulate, plot, and review.** Every edit shows an inline diff
  with undo, and scripts run inside a `bubblewrap` sandbox.

[More on the agent →](docs/guide.md#the-agent)

</td>
</tr>
<tr>
<td>

### Citations it cannot invent

Every reference comes from the publisher's own record, found by DOI, or for a
book from a library catalogue by its ISBN, with a reminder to check it against
the title page. There is no path from the model's memory to your `.bib` file.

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

The script that draws a figure lives in your project and opens in the editor
like any file. Change it, press Ctrl-Enter, and the figure appears beside it
inside an isolated `bubblewrap` sandbox. The page picks it up on its next
build.

[More on figures →](docs/guide.md#it-draws-a-figure-from-your-data)

</td>
<td><img src="docs/tour/script.webp" alt="Figure 1 on the page with a grey fit line; in the script that draws it, the colour is changed to crimson and Ctrl-Enter runs it; the new figure appears beside the script, then on the page." width="380"></td>
</tr>
<tr>
<td><img src="docs/tour/together.webp" alt="A co-author's named cursor arrives in the paragraph and types a sentence, live." width="380"></td>
<td>

### Write together in real time

Share a project with any member in your lab as `owner`, `editor`, or `viewer`.
See each other's named cursors live over server-hosted Yjs CRDT sync, leave
anchored comments and suggested edits, and enforce strict read-only WebSockets
for viewers.

[How lab collaboration works ↓](#writing-together-in-a-lab)

</td>
</tr>
<tr>
<td>

### Start from your venue's template

ACM, IEEE, Springer, Elsevier, AMS, REVTeX, Oxford, a thesis or a CV, each
on the publisher's own class, which TexBang installs if your TeX lacks it.
For conference kits nobody may pass on, it says where to get them.

[More on templates →](docs/guide.md#a-project-on-disk)

</td>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="docs/tour/templates-dark.webp"><img src="docs/tour/templates-light.webp" alt="The template browser: a search field, chips for each kind, the conference templates with ACM chosen, and a guide to ICML opened to its steps and the official page." width="380"></picture></td>
</tr>
<tr>
<td><img src="docs/tour/page.webp" alt="Asked to explain why Figure 1 needs two time constants, the agent publishes a page; Open shows it: the paper's figure, then the derivation in four steps with its maths typeset." width="380"></td>
<td>

### Pages you can send

Ask the agent to explain something and it can publish a page: a derivation
worked step by step, a table for a co-author, or a summary to read on your
phone, with typeset maths and your project's figures.

[More on pages →](docs/guide.md#it-publishes-a-page-you-can-send)

</td>
</tr>
</table>

<details>
<summary><b>And a lot more</b>: submission checklist, spelling, comments, SSH remote projects, bibliography from a folder of papers...</summary>
<br>

- **Before you submit.** A checklist for undefined references, leftover TODOs,
  page limits and blind review, and, when you ask, a citation since retracted
  or a preprint since published.
- **A reply to the reviewers**, written from the open comments, each point
  leading back to its text.
- **A source bundle for the upload**: the files the document uses and its
  `.bbl`, comments stripped if you like.
- **Isolated per-user SSH projects**: generate per-user Ed25519 keys, pin
  SHA-256 host key fingerprints, and sync remote GPU/server folders without
  ever touching the server's `~/.ssh`.
- **Every figure and table in one list**, with its number and page, and the
  ones the text never mentions marked.
- **Limits in view.** A word limit on the abstract or a section, counted beside
  it in the outline, and the pages against the page limit under the source.
- **Spelling in five languages**, and grammar in English, all on your server.
- **Comments and suggested edits**, for co-authors, reviewers, or AI agents.
- **Several documents in one folder**, each with its own PDF.
- **A folder of papers becomes a bibliography**, each one checked against its
  PDF.
- **Links on the page.** Click a contents entry, a reference or a citation in
  the preview to jump directly to its target.
- **16 flat 2.5D themes (8 white-base light, 4 warm-paper light, 4 neutral-graphite dark)**
  with a live top-right theme gallery that renders pure-HTML abstract WebUI thumbnails for
  every palette, defaulting to the white-base Tangerine Cloud colourway.
- **Simplified Chinese and English UI**, defaulting to Simplified Chinese
  (`zh-CN`) with an instant top-right language switcher across the workbench,
  projects view, settings, and sign-in pages.
- **Vim or Emacs keys**, a white page in a dark theme, and syntax highlighting.

[The full guide →](docs/guide.md)

</details>

## Writing together in a lab

TexBang hosts collaborative editing directly on your lab server, backed by
SQLite WAL access control and server-hosted Yjs CRDT (`pycrdt`) documents.

1. **Invite members.** An admin creates an email-bound, single-use invite link
   from **Admin -> Invites** or `./texbang-cli invite` (optional SMTP delivery).
2. **Share a project.** Click **Share** on any project row or **People** in
   the editor to grant `owner`, `editor`, or `viewer` access to lab members.
3. **Co-edit live.** Collaborators see each other's cursors, anchored comments,
   and suggested edits immediately. Viewers receive live updates while the
   WebSocket server silently drops any mutation frames from read-only roles.
4. **Connect external Coding Agents.** Issue a project-scoped `tb_agt_*` token
   with granular scopes (`read`, `write`, `compile`, `comment`) for Streamable
   HTTP MCP (`/api/mcp/{project_id}`), the zero-dependency stdio bridge
   (`texbang/mcp_bridge.py`), or REST (`/api/agent-api/v1/projects/{project_id}/files`).

| Capability | How TexBang enforces it |
|---|---|
| Simultaneous editing | Server-hosted Yjs CRDT documents merge edits in real time with named cursors. |
| Role-based access | Centralized default-deny ACL matrix (`owner`, `editor`, `viewer`, plus scoped agent tokens). |
| Per-user SSH isolation | Keys stored per user (`0600`), `-F /dev/null`, `IdentitiesOnly=yes`, optional SHA-256 host key pinning. |
| Secrets at rest | Encrypted via Fernet (`SecretBox`) using `TEXBANG_SECRET_KEY` or an external `0600` `.secret.key`. |
| Build & script safety | Linux `bubblewrap` (`bwrap`) sandbox with `--unshare-net` and project-only writable bind. |
| Audit & backups | Append-only audit log and zero-downtime SQLite online backup (`./texbang-cli backup`). |

Full operational documentation: [docs/texbang-guide.md](docs/texbang-guide.md)
and [docs/guide.md#writing-it-with-somebody-else](docs/guide.md#writing-it-with-somebody-else).

## Choose your agent, or go manual

| | Lab OpenAI-compatible gateway | Personal API key | Claude CLI | External MCP Agent | Manual |
|---|---|---|---|---|---|
| **You need** | Configured once in Admin -> Settings | Per-user override in Access panel | Signed-in Claude CLI on host | Scoped `tb_agt_*` token | Nothing |
| **Your words go to** | Configured endpoint (OpenAI / Ollama / vLLM) | Your personal endpoint | Anthropic | Your remote coding agent | Nowhere |

Going manual is a first-class option. Everything else (live builds, Yjs
collaboration, comments, citations, SSH sync, export) works without an AI
provider configured.

> [!NOTE]
> Using AI writing in publications and academic work is your call, and your
> responsibility.

## Requirements

- **Python 3.10+** and **Node.js 20+** (for building the React/TypeScript frontend).
- **TeX Live** (`pdflatex`, `xelatex`, `lualatex`, `latexmk`, `biber` / `bibtex`).
- **git** for project version control.
- **bubblewrap** (`bwrap`, Linux) for compile, plot-script, and HTML-build sandboxing.

<details>
<summary><b>Optional tools and what each one is for</b></summary>
<br>

- `pandoc` for Word, HTML and Markdown downloads.
- `poppler-utils` (`pdftotext`, `pdftocairo`) for extracting references from a
  folder of PDFs and rendering figure/equation previews.
- `chktex` for LaTeX style linting and `latexdiff` for visual diffs.
- `openssh-client` (`ssh`, `ssh-keygen`, `ssh-keyscan`) for isolated SSH
  remote workspaces.
- Nginx or another TLS-terminating reverse proxy (see
  `deploy/nginx/tex.conf.example` and [docs/texbang-guide.md](docs/texbang-guide.md)).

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
| Your messages to the Web Agent | Anthropic or OpenAI (or your local/lab gateway) | When you send a message |
| A page the agent published | Google Fonts, if the page uses them | When you open the page |
| Reference searches | Crossref, OpenAlex, Semantic Scholar, arXiv, doi.org | When you search or verify references |
| A book's record, by ISBN | Open Library, then Google Books | When you add or check a book |
| A package for a figure | pypi.org | Only when you explicitly press Install |
| A spelling list | cdn.jsdelivr.net | Once, for German, French, Spanish or Portuguese |
| A paper or repository you bring in | arxiv.org, or the git host you typed | When you import its address |
| Invite emails & SSH sync | Your configured SMTP server or SSH remote hosts | Only when configured by your lab or user |

<details>
<summary><b>Every host by name, and what each request carries</b></summary>
<br>

1. **The Web Agent:** what you send goes to Anthropic or OpenAI, or to the
   custom OpenAI-compatible gateway / local Ollama server configured by your
   lab or personal account. A page the agent publishes opens in a sandbox that
   may load fonts from `fonts.googleapis.com` and `fonts.gstatic.com` and
   nothing else.
2. **References:** Crossref (`api.crossref.org`), OpenAlex (`api.openalex.org`),
   Semantic Scholar (`api.semanticscholar.org`), arXiv (`export.arxiv.org`),
   and `doi.org` / `dx.doi.org`. Book lookups by ISBN or title/author query
   `openlibrary.org`, and `www.googleapis.com` when Open Library has no record.
   No contact address is sent unless configured under **Contact for reference
   lookups** in Settings.
3. **Only if you agree:** `pypi.org`, when a figure script needs a Python
   package and you explicitly click Install.
4. **Only when you bring a project in:** `arxiv.org` for an arXiv source
   archive, and the git remote URL you enter.
5. **Only for German, French, Spanish or Portuguese:** that language's word
   list from `cdn.jsdelivr.net`, fetched once per server and verified against
   a SHA-256 hash shipped with TexBang.
6. **Lab infrastructure you configure:** optional SMTP server for invite
   emails, and user-configured SSH remote hosts.

That is the whole list, and `tests/test_cross_platform.py` fails if a new
outbound host appears in shipped Python code without being accounted for.

</details>

## Learn more

| Read | For |
|---|---|
| [Lab deployment guide](docs/texbang-guide.md) | Running TexBang for a lab: auth, invites, SSH, MCP agents, sandboxing, and backups. |
| [Your first session](docs/first-session.md) | A twenty-minute walk through the editor, with a deliberate mistake. |
| [The guide](docs/guide.md) | Every feature, explained in depth. |
| [Every shortcut](docs/keyboard.md) | The full keyboard reference. |
| [How it works inside](docs/architecture.md) | Layered architecture, router layout, and dependency rules. |
| [Testing guide](docs/testing.md) | Unit, API, Vitest, Playwright E2E, and benchmark tiers. |

There is also a tutorial inside the app, at the foot of the settings sheet.

## Found a bug?

On the projects screen, press **Report a problem**. It copies a diagnostics
report with every secret removed and opens the GitHub issue form. Paste it in,
and say what you expected. [What happens next →](docs/bug-reports.md)

## Licence

MIT. See [LICENSE](LICENSE).

TexBang builds on the NextTex and OmniTex open-source LaTeX editors to deliver
a self-hosted collaborative writing and AI-agent platform for research labs.
