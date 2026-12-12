import type { CompileResult, Diagnostic } from "./api";
import type { DocBuild } from "./tabs";

export const NO_BUILD: DocBuild = {
  compiling: false, stale: false, result: null, pdfStamp: 0,
};

type Builds = Record<string, DocBuild>;
type BuildState = { builds: Builds; activePreview: string; diagnosticsByDoc: Record<string, Diagnostic[]> };
type Patch = { builds: Builds; diagnosticsByDoc?: Record<string, Diagnostic[]> };
type BuildEvent =
  | { type: "compile_state"; documents?: { document: string; build?: number; compiling: boolean }[] }
  | { type: "compile_start"; document?: string; build?: number }
  | ({ type: "compile_done" } & CompileResult);

export function markDocumentsStale(builds: Builds, names: string[]): Builds | undefined {
  let next: Builds | undefined;
  for (const name of names) {
    const current = builds[name] ?? NO_BUILD;
    if (current.stale) continue;
    next ??= { ...builds };
    next[name] = { ...current, stale: true };
  }
  return next;
}

/** Build numbers are local to a document and its live session. A reconnect
 * updates the running jobs without discarding the last readable results. */
export function applyBuildEvent(state: BuildState, event: BuildEvent): Patch | undefined {
  const { builds, activePreview: active } = state;
  if (event.type === "compile_state") {
    const next = { ...builds };
    for (const row of event.documents ?? []) {
      next[row.document] = {
        ...(next[row.document] ?? NO_BUILD), compiling: Boolean(row.compiling), buildNumber: row.build,
      };
    }
    return { builds: next };
  }

  const name = event.document ?? active;
  const current = builds[name] ?? NO_BUILD;
  if (event.type === "compile_start") {
    // An edit made during the build must still be stale when it finishes.
    return { builds: { ...builds, [name]: { ...current, compiling: true, stale: false, buildNumber: event.build } } };
  }
  const latest = current.buildNumber;
  if (event.outcome === "cancelled") {
    if (event.build == null || event.build !== latest) return;
    return { builds: { ...builds, [name]: { ...current, compiling: false } } };
  }
  if (event.build != null && latest != null && event.build < latest) return;
  return {
    builds: { ...builds, [name]: { ...current, compiling: false, result: event, buildNumber: event.build, pdfStamp: Date.now() } },
    diagnosticsByDoc: { ...state.diagnosticsByDoc, [name]: event.diagnostics ?? [] },
  };
}
