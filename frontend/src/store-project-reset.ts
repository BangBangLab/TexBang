/** Single source of truth for resetting all project-scoped store fields when
 *  opening or switching projects. Kept in its own leaf module so `store.ts`
 *  and unit tests can inspect and reset every project slice without cycles.
 */

export function freshProjectSettings() {
  return {
    autocompile: true,
    markErrors: true,
    markWarnings: false,
    engine: "" as const,
    shellEscape: "off" as const,
    pageLimit: 0,
    blind: false,
    pdfa: false,
    language: "",
    wordLimits: {} as Record<string, number>,
    keepAllVersions: false,
    notShared: [] as string[],
    notSharedDefaults: true,
    hiddenWarnings: {} as Record<string, string[]>,
  };
}

/** Build a fresh copy of every project-scoped state field.
 *
 *  Returning a new object each call guarantees nested collections (`tabs`,
 *  `builds`, `diagnosticsByDoc`, `owners`, `paperPdfs`, `settings`, ...) are
 *  never aliased across project switches.
 */
export function makeProjectResetSlice() {
  return {
    tree: null,
    tabs: [],
    activePath: null,
    pendingOpen: null,
    revealInTree: null,
    selected: null,
    viewing: null,
    history: [],
    trash: [],
    comments: [],
    openThread: null,
    script: null,
    markdown: null,
    markdownSource: null,
    previewShowing: "document" as const,
    previews: [],
    activePreview: "",
    candidates: [],
    owners: {},
    builds: {},
    diagnosticsByDoc: {},
    compiling: false,
    manualCompiling: false,
    compilingDocs: {},
    stale: false,
    compile: null,
    diagnostics: [],
    lint: [],
    pdfStamp: 0,
    selectedDiagnostic: null,
    chat: [],
    thinking: false,
    turnEdits: [],
    activity: null,
    awaitingPermission: false,
    session: null,
    git: null,
    contextDocs: [],
    contextStale: [],
    settings: freshProjectSettings(),
    library: null,
    paperPdfs: {},
    paperPdfsVersion: 0,
    cursor: { line: 1, column: 1 },
    shownPath: null,
    lineCount: 1,
    outline: [],
    symbolRequest: null,
    collaborators: [],
    historyFailed: false,
    historyChanged: null,
    trashFailed: false,
    gitFailed: false,
    share: null,
    shareVersion: 0,
    lostFolder: null,
    words: null,
    activeAgents: [],
    activeConversationId: null,
    error: null,
  };
}
