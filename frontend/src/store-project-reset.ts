/** Single source of truth for resetting and parsing all project-scoped store
 *  fields when opening or switching projects. Kept in its own module so
 *  `store.ts`, lifecycle hooks, and unit tests stay cycle-free.
 */

import { countOf, engineOf, limitsOf, shellEscapeOf, type Engine, type ShellEscape } from "./api";
import { hiddenOf } from "./warning-shape";

export type ProjectSettings = {
  autocompile: boolean;
  markErrors: boolean;
  markWarnings: boolean;
  engine: Engine | "";
  shellEscape: ShellEscape;
  pageLimit: number;
  blind: boolean;
  pdfa: boolean;
  language: string;
  wordLimits: Record<string, number>;
  keepAllVersions: boolean;
  notShared: string[];
  notSharedDefaults: boolean;
  hiddenWarnings: Record<string, string[]>;
};

export function freshProjectSettings(): ProjectSettings {
  return {
    autocompile: true,
    markErrors: true,
    markWarnings: false,
    engine: "",
    shellEscape: "off",
    pageLimit: 0,
    blind: false,
    pdfa: false,
    language: "",
    wordLimits: {},
    keepAllVersions: false,
    notShared: [],
    notSharedDefaults: true,
    hiddenWarnings: {},
  };
}

/** Normalize a raw project/event payload into `ProjectSettings`. */
export function parseProjectSettings(raw: Record<string, unknown>): ProjectSettings {
  return {
    autocompile: raw.autocompile !== false,
    markErrors: raw.markErrors !== false,
    markWarnings: raw.markWarnings === true,
    engine: engineOf(raw.engine),
    shellEscape: shellEscapeOf(raw.shellEscape),
    pageLimit: countOf(raw.pageLimit),
    blind: raw.blind === true,
    pdfa: raw.pdfa === true,
    language: typeof raw.language === "string" ? raw.language : "",
    wordLimits: limitsOf(raw.wordLimits),
    keepAllVersions: raw.keepAllVersions === true,
    notShared: Array.isArray(raw.notShared)
      ? raw.notShared.filter((item): item is string => typeof item === "string")
      : [],
    notSharedDefaults: raw.notSharedDefaults !== false,
    hiddenWarnings: hiddenOf(raw.hiddenWarnings),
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
