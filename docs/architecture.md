# TexBang Architecture

TexBang is a self-hosted, multi-user collaborative LaTeX workbench designed for
research laboratories. It combines an engine layer (`nexttex/`), a multi-user
lab platform layer (`texbang/`), a decomposed FastAPI HTTP/WebSocket server
(`server/`), and a TypeScript/React frontend (`frontend/`).

## Layered Dependency Rules

Dependencies flow strictly downward, enforced by AST tests in
`tests/texbang/test_architecture_boundaries.py`:

```
server/       (FastAPI assembly, runtime, middleware, domain routers, sessions, CRDT sync)
  |
  v
texbang/      (SQLite state, auth, invites, ACLs, Fernet encryption, SSH, MCP, web agent manager)
  |
  v
nexttex/      (LaTeX compile, SyncTeX, HTML webbuild, references, sandbox, SSH transport, agents)
```

- `nexttex/` never imports `texbang` or `server`.
- `texbang/` never imports `server`.
- `texbang_cli.py` imports `texbang.container` directly without booting the
  FastAPI server.
- `server/main.py` stays under 250 lines as pure FastAPI assembly and
  compatibility re-exports.
- Routers under `server/routers/` never import `server.main` and never import
  sibling routers.
- The runtime import graph also stays acyclic within each package. The
  architecture test includes function-local imports and allows type-only
  references. Git SSH receives session lookup, registry updates and the
  hook installation directory through `GitSyncContext`. A pre-receive hook
  can therefore validate a tree without starting the web runtime.
- The arXiv and dictionary clients share `nexttex/http_identity.py`. Project
  language validation can load dictionary metadata independently of the
  archive importer.

## Core Packages

### `nexttex/` (LaTeX Engine, Sandbox, Transport, Agents)

- `nexttex/compile.py`, `nexttex/passes.py`, `nexttex/latexlog.py`: LaTeX build
  scheduler (`pdflatex`, `xelatex`, `lualatex`, `latexmk`, `biber`/`bibtex`)
  with fast vs. full passes and structured diagnostics. Chapter previews
  use a private entry in the build directory, with a bare generated name
  passed to the engine even through latexmk. Ordered citations determine
  when a chapter preview needs a whole-document bibliography pass.
  Submission checks copy the settled PDF and log tail under the document
  lock. Poppler then reads the private copy while editing and compilation
  can continue. The copy retains the original build time.
- `nexttex/preamble_cache.py` and `nexttex/tex_inputs.py` use TeX recorder
  inputs to validate format caches. Background warming shares the global
  build limit, runs with the document's job name and has its own outputs.
  The recorder also identifies local dependencies of project-scoped SVGs.
  A missing or unusable recording prevents reuse.
- HTML workers mirror snapshot hashes into per-project working directories.
  Files are replaced atomically so assets hardlinked into old sites retain
  their original contents. New workers discard stale staging files. Project
  shutdown waits for process cleanup outside the event loop.
  `nexttex/webbuild.py` passes the project, bindings and source digests to
  the converter explicitly. Diagram and thesis patches unwind in reverse
  order before source-map verification, including on conversion failure.
- `nexttex/sandbox.py` and `nexttex/poppler.py`: Linux `bubblewrap` (`bwrap`)
  isolation engine (`resolve_bwrap_policy`, `build_bwrap_base_args`, `--unshare-net`,
  read-only OS mounts, and strict project-only writable bind) shared across
  `nexttex/compile.py`, `nexttex/plots.py`, `nexttex/webbuild.py`,
  `nexttex/harness/sandbox_exec.py`, and sandboxed Poppler runners (`pdftocairo`,
  `pdfinfo`, `pdfimages`, `pdftotext`, `pdffonts`).
- `nexttex/ssh_transport.py`: Reusable SSH/SFTP error and subsystem primitives.
- `nexttex/texscan.py`, `nexttex/bibtex.py`, `nexttex/synctex.py`,
  `nexttex/poppler.py`, `nexttex/http_identity.py`: Shared TeX/LaTeX lexical
  scanning (`comment_start`, `strip_comments`, `balanced_group`,
  `index_environments`, `fold_alnum`), span-preserving BibTeX parsing and DOI
  normalization, raw `.synctex`/`.synctex.gz` record streaming, Poppler
  `-bbox-layout` extraction, and bounded HTTP downloads with `Retry-After`
  parsing.
- `nexttex/project.py`, `nexttex/config.py`, `nexttex/history.py`,
  `nexttex/trash.py`, `nexttex/synctex.py`, `nexttex/webbuild.py`,
  `nexttex/webworker.py`, `nexttex/webassets.py`, `nexttex/webdiagrams.py`,
  `nexttex/paperhtml.py`, `nexttex/venues.py`: Project layout, configuration,
  content-addressed version history, trash, SyncTeX, modular HTML paper preview
  pipeline (persistent sandboxed `latexml_oxide` worker pool with preamble
  caching and CLI fallback, overridable with `TEXBANG_LATEXML_OXIDE` and
  installed via `scripts/install-latexml-oxide.sh`; cached offline font/ZIP
  packaging; cached TeX-to-SVG complex diagram pre-rendering; and ar5iv HTML
  post-processing), and starter template manifests (combining shipped
  `nexttex/templates/` with optional deployment-local templates under
  `TEXBANG_LOCAL_TEMPLATES_DIR`).
- `nexttex/agent.py`, `nexttex/harness/registry.py`, `nexttex/harness/config_store.py`,
  `nexttex/harness/sandbox_exec.py`, `nexttex/harness/_pty_core.py`,
  `nexttex/harness/_locks.py`, `nexttex/harness/terminal_pty.py`,
  `nexttex/harness/pty_manager.py`, `nexttex/harness/dsh_web.py`,
  `nexttex/harness/pty_auth.py`, `nexttex/proctree.py`,
  `nexttex/scripted_agent.py`, `nexttex/providers.py`,
  `nexttex/permission_gate.py`: Interactive CLI coding agent harness sandboxing,
  shared POSIX PTY (`TIOCSWINSZ` plus `proctree.signal_tree` `SIGWINCH`
  forwarding across Bubblewrap `--new-session` namespaces), persistent
  background CLI session management (`HarnessSessionManager`, 256 KiB of
  terminal scrollback, 24-hour idle reaper), multi-slot native DSH WebUI lifecycle
  management (`DshWebManager`), process-tree termination primitives, per-user
  persistent config management, and tool gating.
- `nexttex/harness/gui_protocol/` converts Codex App Server JSON-RPC,
  Claude Code streaming JSON and Antigravity ACP into the same conversation
  events. Each adapter is a synchronous state machine for one native session.
  It separates child traffic from display events, assigns opaque ids to
  pending decisions and validates responses against the original request.
  Auto answers tool approvals for the active turn with a one-time grant.
  Questions and forms always wait for the writer. Ask forwards the native
  approval requests. Both modes keep the same project sandbox.
  Codex takes model, effort and approval policy on each turn. Claude Code
  acknowledges model and effort changes over its control channel. Agy
  returns the available levels with its ACP configuration options. A
  rejected setting leaves a queued prompt unsent. Every subscriber gets
  the confirmed controls and the current switch state with its snapshot.
  The adapters have no browser, process, filesystem or network dependencies.
- `nexttex/harness/gui_exec.py` stages a private home and the signed-in
  member's project credentials. `nexttex/harness/gui_session.py` owns the
  stdio process and fan-out. `nexttex/harness/gui_messages.py` checks
  attachments and bounds replay to 2 MiB or 4096 events, with pending
  decisions and advertised commands kept separately. Reconnection reads
  a snapshot. A client never resubmits a prompt on its own.
- `nexttex/harness/history.py` stores private conversation metadata and
  append-only display events in a SQLite database per member and project
  under the instance's `harness-history/` directory. The in-memory replay
  limit sets the page size for older messages. Open approvals and forms
  belong to a live process only. Closing a window, switching providers,
  losing access or retiring an idle process keeps the history intact.
- `nexttex/harness/native_history.py` binds only the current conversation's
  vendor directories into the staged home. Both transports resume the
  recorded native id. An unavailable thread fails explicitly. A recorded
  terminal offset marks the new text to index after exit or recovery.
  Only public user and assistant text is imported. The web index, other
  conversations and the original account directory stay outside the
  managed process. Back up the private history with the instance state.
- `nexttex/atomic.py` and `nexttex/auth.py`: Atomic temp-file commit helpers
  (`write_atomically`, `atomic_temp_path`) and thread-safe exponential backoff
  (`RateLimiter`) shared across server auth and multi-user lab auth.
- `nexttex/report.py`, `nexttex/diag.py`, `nexttex/lifeline.py`: Redacted bug
  reports, diagnostics logging, and process heartbeat/shutdown diagnostics.

### `texbang/` (Multi-User Lab Platform)

- `texbang/models.py`: Typed domain models and the shared `TexBangError`
  exception hierarchy mapped centrally to HTTP responses in
  `server/middleware.py`.
- `texbang/db.py`: SQLite WAL database (`texbang.db`) with foreign keys, schema
  migrations, and online backup (`sqlite3.Connection.backup`).
- `texbang/crypto.py`: Fernet authenticated encryption at rest (`SecretBox`),
  keyed by `TEXBANG_SECRET_KEY` or an external `0600` `.secret.key` file outside
  `texbang.db` so database backups never carry raw credentials.
- `texbang/container.py`: Dependency injection root (`LabContext`) wiring all
  lab services and registering the sandbox mode resolver on `nexttex.sandbox`.
- `texbang/auth_service.py`: Scrypt password hashing, per-browser HttpOnly
  sessions, email-bound single-use invites, ephemeral `bootstrap.token` for
  first-admin setup, trusted-proxy IP resolution, and exponential backoff rate
  limiting.
- `texbang/project_service.py`: Multi-user project registry, ownership and role
  memberships (`owner`, `editor`, `viewer`), path overlap conflict checks, and
  atomic project relocation. Project visibility and access follow explicit
  `project_members` membership for every user including lab administrators.
- `texbang/ssh_service.py`: Per-user isolated Ed25519 keys, host configs,
  SHA-256 host key fingerprint pinning (`ensure_pinned_host_key`), isolated
  Paramiko SFTP connections, and opt-in remote command execution.
- `texbang/agent_gateway.py`, `texbang/mcp_server.py`, `texbang/mcp_bridge.py`:
  Scoped external Agent tokens (`tb_agt_*`), Streamable HTTP JSON-RPC 2.0 MCP
  server (11 tools), live agent presence tracking, and zero-dependency stdio
  bridge.
- `texbang/web_agent_manager.py`: Shared and private project conversations,
  layered LLM credentials (personal override -> lab gateway -> server default),
  and opt-in remote SSH command execution.
- `texbang/highlights.py` stores one versioned SQLite annotation per project
  and stable ID. Schema 4 copies V3 highlights and keeps the old table for
  recovery. On first access, `server/annotations.py` imports manifest
  threads as discussions and commits the per-project checkpoint in the
  same transaction. Legacy data stays read-only. A removed thread cannot
  reappear on the next open. Yjs still supplies relative text positions.
  Replies, purpose changes, suggestions, Agent completions and resolution
  advance the same revision. Accepting a batch and undoing it each check
  every revision inside one transaction. The comments API and revision
  tools share these records. Only open, located discussions with messages
  contribute to a reply letter. The revision command requests
  `texbang_list_highlights` with `author="user"` across the project.
  `texbang_complete_highlight` checks purpose, status, revision and live
  replacement text before it advances the same thread. Only the writer
  can return a change for another round or archive it. Scoped comment
  tools can read discussions and append attributed replies.
  `server/highlights.py` joins the immutable preview layout in
  `nexttex/highlights/` to live CRDT anchors in `server/collab/highlights.py`.
  PDF positions join Poppler words to SyncTeX records after applying the
  declared origin and scale. HTML uses the existing private map and DOM
  text ranges. Baselines and paragraphs match in reading order, using
  locator columns to disambiguate repeated phrases. Both resolve to Unicode
  source offsets with element metadata, quotes and context for relocation.
  A surviving quote or two unique neighbours take priority over a partial
  match at a relative position. This keeps a rewritten paragraph from
  absorbing the rest of a file.
  For a source gesture, `frontend/src/highlights/source.ts` converts
  CodeMirror's UTF-16 offsets to one-based Unicode columns and sends
  each literal selection. The server checks all ranges against the live
  project input before committing one undoable mark. This needs no build.
  Only printed spans contained in that selection can project into a
  preview. A stale or missing projection leaves the source mark usable.
  Editor decorations follow transactions until the next anchor refresh.
  CSS handles hover on a source mark. CodeMirror decorates the full
  range when its card takes focus, keeping the click target stable
  while the pointer moves onto the mark.
  Both panes use `frontend/src/highlights/review.ts` for ordered writes
  and undo per manuscript and `frontend/src/highlights/cards.tsx` for
  comment and review actions. The account preference `highlight_presets`
  holds the writer's shortcuts. MCP receives the conversation,
  round and source ranges. Geometry and preset lists remain private.
  Poppler lines keep mixed fonts and superscripts in reading order. Paired
  SyncTeX math boundaries supply formula widths when they agree with the
  number of inline formulas on that source line. HTML measures MathML
  independently and reuses tokens across overlapping paragraph locators.
  Both readers join adjacent selected prose and inline formulas in source
  order, preserving delimiters and escapes in the quote.
  `nexttex/highlights/inline.py` keeps the printed token positions separate
  from the enclosing TeX calls. Only a fully selected argument grows to
  include its command and braces. The same rule applies recursively to
  nested formatting and user-defined wrappers. Escaped signs map to the
  entire escape. A generated value can identify a single intervening call
  when its neighbours match on both sides. The PDF aligner groups touching
  pieces of a command spelling while retaining their individual rectangles.
  For `\verb`, `\lstinline`, `\mintinline`, URLs and the class's `\clist`,
  the source index masks the literal argument before parsing comments,
  math and structure. Its printed tokens, including backslashes and braces,
  map to the whole invocation in either reader. PDF requires SyncTeX
  evidence from the invocation's own line. HTML excludes those tokens
  when aligning MathML and other separate structures.
  A wide drag must reach the horizontal centre of a neighbouring glyph
  to include it. Partial words and narrow selections remain possible.
  The layout key versions the hit indices separately from the preview
  digest. A saved rectangle can survive a mapping change. Reads can
  recover omitted commands in older drags when both saved contexts agree
  on the intervening text. Recovery keeps the original outer CRDT anchors.
  Resize uses those same ranges and undo retains the saved record.
  `nexttex/highlights/generated.py` records the printed occurrence of a
  definition, so a contents entry, chapter title and translated title can
  be addressed separately. Class-generated text without a unique definition
  carries its generating command and the printed text. The private HTML map
  also verifies indirect glossary inputs without creating navigation tags.
  `nexttex/highlights/pdf_regions.py` resolves contents baselines and grid
  boxes before the word pass. If Poppler joins adjacent table headings on
  one line, individual word positions must still validate the entire grid.
  Framed HTML lists use each inner paragraph's own source locator.
  Class-generated headings use their own
  source commands. Their PDF baselines are checked separately from running
  heads and folios. Only prose can extend a short HTML locator into the
  following lines. A grid locator for a caption is resolved within its
  containing float. A temporary example table needs a unique
  verified caption and matching grid contents. Scratch files are never
  offered as edit targets. A browser can reuse normalized drag coordinates
  only on the same layout and HTML dimensions. MCP exposes source anchors
  and text only.
  Reading or hovering over the tool prepares the layout for an editable
  preview. Readers of the same build share one pending computation. PDF
  text extraction runs concurrently with the SyncTeX pass. Large coordinate
  responses use gzip when supported. Create and resize return the committed
  mark for this layout so drawing can finish before the list refreshes.
  The local Harness bridge exposes the two highlight tools over a private
  session socket. External MCP calls use the same dispatcher and token scopes.
- `texbang/audit.py`: Append-only structured audit trail.

### `server/` (Decomposed FastAPI Server, Real-Time Collab, Agent Runtimes)

- `server/run.py`: Uvicorn entrypoint supporting `--host`, `--port`,
  `--instance`, `--version`, `--report`, and `--log-to-state`.
- `server/main.py`: Pure FastAPI application assembly (~155 lines) mounting
  middleware, lifespan, exception handlers, static frontend assets, and all
  domain routers.
- `server/revocation.py`: Centralized session/role revocation registry closing
  live WebSockets, SSE streams, and per-user DSH WebUI processes cleanly.
- `server/runtime.py`: Shared `AppRuntime` facade, project session lifecycle,
  filesystem watcher, idle session reaper, live CRDT text overlay
  (`live_project_texts`), instruction synchronization, and safe file/template
  helpers.
- `server/middleware.py`: Security/CSP headers, CSRF origin enforcement,
  centralized authentication and ACL gate, shared `authorise_websocket` /
  `open_ws_session` helpers, `TexBangError` and validation exception handlers,
  and the `/api/projects/{project_id}/sync/{doc_id}` WebSocket handler.
- `server/acl.py`: Centralized default-deny route permission matrix with
  coverage verification (`collect_api_routes`, `uncovered_routes`,
  `phantom_rules`). Every project-scoped route (including admin-only project
  routes and Git-SSH) enforces explicit project membership without implicit
  lab-administrator bypasses.
- `server/deps.py`: Request principal dependencies, trusted-proxy client IP,
  and trusted external base URL builder.
- `server/auth_pages.py`: Strict-CSP standalone HTML pages for sign-in,
  invite registration (`/register`), and first-admin bootstrap (`/bootstrap`).
- `server/session.py`: Per-project live session (`ProjectSession`), file
  watching, compile queue, WebSocket sync, and SSE event broadcasting.
  The initial `project_access` event and subsequent `members_changed` events
  carry `myRole` and `canEdit` computed separately for each subscriber.
- `server/events.py` handles queue overflow and background task errors.
  File events resolve document ownership before delivery. The PDF and HTML
  previews share that result when their ordered document lists agree.
- `server/paper_links.py` owns the lazy citation index, serialized refreshes,
  debouncing and background PDF readers for a project. The session supplies
  bibliography inputs and stops the reader when the project closes.
- `server/project_writes.py` serializes web writes and Git application.
  A push checks the live tree, stages exact blobs and modes, and installs
  them without overwriting new paths. Git receives the final status after
  the tree and branch have been updated. CRDT operations stay on the loop.
- `server/agent_runtime.py`: Per-conversation isolated `ConversationRuntime`
  and `AgentRuntimeManager` enabling concurrent multi-user turns and isolated
  per-user LLM providers.
- `server/agent_windows.py`: Per-user, per-project multi-window Coding Agent
  coordinator (`AgentWindowRegistry`) tracking up to 4 ordered agent windows
  per project (`codex`, `agy`, `claude`, `dsh`, including duplicate harnesses),
  enforcing a combined 16-process per-user cap with LRU eviction across
  `HarnessSessionManager` and `DshWebManager`, assigning isolated DSH slots, and
  coordinating explicit window close, 24-hour idle reaping, and revocation
  cleanup. The graphical socket and interface switch require project
  write access and a window belonging to the requesting user. Credential
  changes retire that user's affected processes before further use.
- `server/collab/store.py`, `server/collab/sync.py`, `server/collab/comments.py`,
  `server/collab/paragraphs.py`: Server-hosted Yjs CRDT (`pycrdt`) document
  store, WebSocket room hub, legacy comment reader, and paragraph merge.
- `server/routers/`: Independent domain routers include
  - Lab & identity: `auth.py`, `admin.py`, `projects.py`, `ssh.py`
  - Agent integration: `agent_api.py`, `agent_pages.py`, `web_agent.py`,
    `harness_cli.py`, `dsh_web_proxy.py`
  - Editor & build workbench: `build.py`, `comments.py`, `context.py`,
    `export.py`, `files.py`, `git.py`, `highlights.py`, `history.py`,
    `library.py`, `system.py`, `templates.py`, `trash.py`

### `frontend/` (React, TypeScript, CodeMirror 6, Yjs)

- `frontend/src/http.ts`: Shared low-level HTTP request helper (`ApiError`,
  `PdfSplitField`, `requestRaw`, `request`, `json`) consumed by
  `frontend/src/api.ts`, `frontend/src/lab/api.ts`, and attachment downloads.
- `frontend/src/latex-syntax.ts`: Shared dependency-free LaTeX lexical
  constants and line-scanning helpers (`SECTION_LEVELS`,
  `VERBATIM_ENVIRONMENTS`, `MATH_ENVIRONMENTS`, `isEscaped`, `commentStart`,
  `stripComment`) consumed by outline, folding, syntax coloring, environment
  matching, spell scanning, and math hover.
- `frontend/src/remember.ts`, `frontend/src/copy-path.ts`,
  `frontend/src/hooks/useCopyFeedback.ts`, `frontend/src/when.ts`,
  `frontend/src/panes/html-frame.ts`, and `frontend/src/use-editor-theme.ts`:
  Single-source storage (`localStorage` and `sessionStorage`), clipboard with
  off-screen fallback, locale-aware date formatters, HTML iframe helpers, and
  memoized appearance selectors.
- `frontend/src/App.tsx` and `frontend/src/panes/`: Workbench layout,
  CodeMirror 6 editor with Yjs live collaboration (`y-codemirror.next`), PDF
  and HTML previews, multi-window AI agent panel (`Chat.tsx`,
  `AgentTabBar.tsx`, `agent-windows.ts`), comments, history, and drawers.
  The lazy `agent-gui/` components render chat, decisions and changes.
  Live chat and history group adjacent tool and patch rows in the view
  after the reducer has merged status updates by id. Text, errors and
  turn boundaries separate groups. Only calls count toward the summary.
  A Codex edit can supply several project-relative paths for a single
  patch. The first remains the file link.
  Each composer shares a short title and activity state with `Chat.tsx`
  for the project conversation menu. The composer starts a conversation
  with a `new` command on its existing socket. The header arrow opens the
  provider chooser for an independent window. Selecting an existing window
  changes visibility and focus while its draft and socket stay mounted.
  The history sheet reads past conversations without taking a process slot.
  Its list, transcript and resume routes require project write access and
  resolve conversation ids inside the authenticated user's partition.
  `GuidedLogin.tsx` follows a per-attempt event stream in the agent sheet.
- `frontend/src/ui/tooltips.ts` delegates mouse and keyboard hints for the
  whole shell. Native popovers keep the hint above scrolling panes and
  sheets. Only the active control is observed for size or label changes.
- `frontend/src/build-events.ts` projects compile events onto individual
  documents. A reconnect resets build numbers, older completions cannot
  replace a newer result, and mid-build edits remain stale. The store
  publishes the visible document and dispatches UI callbacks.
- `frontend/src/pane-resize.ts` and `frontend/src/hooks/useTerminalDock.ts`
  share `frontend/src/hooks/usePointerDrag.ts` for horizontal and vertical
  pointer drags, blur/unmount cleanup and `pointerup` commits.
  `frontend/src/hooks/useViewport.ts` shares one zoomed viewport
  subscription across resize and appearance updates,
  `frontend/src/hooks/usePeek.ts` drives both edge peeks, and
  `frontend/src/hooks/useStableHooks.ts` keeps terminal, iframe, editor,
  preview and handle callbacks stable across resizes and re-renders.
- `frontend/src/lab/`: Lazy-loaded multi-user lab UI (`AdminSheet.tsx`,
  `LabShareSheet.tsx`, `SshKeysSheet.tsx`, `AgentConnectSheet.tsx`,
  `UserLlmCard.tsx`, `ConversationBar.tsx`, `api.ts`).
- `frontend/src/themes.ts`, `frontend/src/panes/TopRightControls.tsx`,
  `frontend/src/panes/ThemeGallery.tsx`, `frontend/src/panes/ThemePreviewThumb.tsx`,
  `frontend/src/Logo.tsx`: 16 WCAG-verified flat colour-block 2.5D themes
  (12 light, 4 dark), lazy-loaded top-right theme gallery with pure-HTML
  abstract WebUI thumbnails, and the flat-facet 2.5D SVG starburst mark.
- `frontend/src/i18n/`: Zero-dependency Simplified Chinese (`zh-CN`, default)
  and English (`en`) localization catalog with live top-right switching and
  storage persistence.
- `frontend/src/ui/`: Shared design-system primitive kit tested by unit tests
  and `e2e/specs/kit.spec.ts`.
- `frontend/src/no-cycles.test.ts`: Static AST import-graph check enforcing
  zero circular module dependencies across `frontend/src/`.

## Writing and preview state

The editor and detached readers keep the HTML reading position and scale
in window memory. The iframe saves visible text and its offset before a
format or document switch. A new build restores that text after fonts load,
unless the reader has already moved or followed an explicit link.

A detached reader can scroll its PDF as soon as the page boxes are in
place. The viewer records which document owns those boxes before PDF.js
finishes painting, so switching formats during that first paint still
saves the page and offset.

A terminal connection never requests keyboard focus on its own. Opening
the pane by shortcut waits for the visible input unless the writer moves
on. Prompts from the editor wait for that terminal's socket to open and
are discarded if the terminal is replaced. An explicit terminal sign-in
opens a focused terminal in the agent sheet. Both login and project
terminals resolve the monospace font before xterm measures it on a canvas.
The fit add-on reads the host's content box, and a resize updates the same
PTY when the window or the space above the prompt changes.

The watcher ignores managed directory events, including creation of the
assistant command mirrors. Each file change lists the affected documents,
including implicit inputs such as images. A build clears staleness when it
starts so an edit made while TeX is running remains visible as a pending
change.

Each mounted reader uses `useHtmlBookmark` to retain the last 32 document
positions and zoom levels in its current project. Switching projects drops
the cache. The frame records its position during layout cleanup, while the
document is still attached. A frame whose URL has changed but whose root
element is still missing leaves the old bookmark intact. A delayed font
load cannot overwrite a new scroll or fragment jump. An empty article
accompanied by conversion errors leaves the previous readable build in place.

The XJTU thesis adapter in `nexttex/webthesis.py` applies only to the
local class with bilingual title and author definitions. It gives those
commands temporary names of equal length in the conversion snapshot and
restores both files byte for byte before source mapping. The class lays out
its own covers. Missing contents lists link to rendered headings, using
literal English titles from mapped sources where available. HTML reflows as
a writing aid. Review the compiled PDF for pagination and anonymization.
