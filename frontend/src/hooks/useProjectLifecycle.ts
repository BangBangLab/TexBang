/** Project open / leave / return lifecycle with monotonic sequence guards.
 *
 *  Guarantees that:
 *  - Leaving a project closes collab sockets & SSE cleanly; returning to it
 *    re-runs `openProject(id)` so SSE, Yjs collab, and live buffers reconnect
 *    properly (never stranding the UI in an offline zombie state).
 *  - Switching projects resets every project-scoped store slice and module-level
 *    build/stream cache via `resetProjectState()`.
 *  - Out-of-order async opens are discarded by a monotonic `openSeq` counter.
 */

import { useCallback, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import api, {
  countOf,
  engineOf,
  limitsOf,
  shellEscapeOf,
  type SshProjectSource,
  type TreeNode,
} from "../api";
import type { Widths } from "../layout";
import { forget, keep, recall, recallText } from "../remember";
import {
  connect,
  disconnect,
  get,
  reconcile,
  refreshComments,
  refreshContext,
  refreshPaperPdfs,
  replayTranscript,
  resetProjectState,
  set,
  setActivePreview,
  type Tab,
} from "../store";
import { hiddenOf } from "../warning-shape";

export type AppView = "loading" | "offline" | "projects" | "editor";

export const LAST_PROJECT_KEY = "nexttex.lastProject";

function pathsIn(node: TreeNode | null | undefined): string[] {
  if (!node) return [];
  const here = node.type === "file" && node.path ? [node.path] : [];
  const below = (node.children ?? []).flatMap(pathsIn);
  return [...here, ...below];
}

export type ProjectLifecycleOptions<TDrawer extends string, TFold extends object> = {
  defaultWidths: Widths;
  defaultDrawer: TDrawer;
  validDrawers: readonly TDrawer[];
  stillLayout: MutableRefObject<boolean>;
  setView: Dispatch<SetStateAction<AppView>>;
  setSshSource: Dispatch<SetStateAction<SshProjectSource | null>>;
  setDrawerId: Dispatch<SetStateAction<TDrawer>>;
  setFolded: Dispatch<SetStateAction<TFold>>;
  setWidths: Dispatch<SetStateAction<Widths>>;
  openFile: (path: string) => Promise<void>;
};

export function useProjectLifecycle<TDrawer extends string, TFold extends object>({
  defaultWidths,
  defaultDrawer,
  validDrawers,
  stillLayout,
  setView,
  setSshSource,
  setDrawerId,
  setFolded,
  setWidths,
  openFile,
}: ProjectLifecycleOptions<TDrawer, TFold>) {
  const openSeq = useRef(0);
  const closingCollab = useRef<Promise<void>>(Promise.resolve());

  const leaveProject = useCallback(() => {
    openSeq.current += 1;
    try {
      forget(LAST_PROJECT_KEY);
    } catch {
      /* nothing was remembered anyway */
    }
    closingCollab.current = import("../collab")
      .then((module) => module.closeCollab())
      .catch(() => undefined);
    disconnect();
    set({ collaborators: [], share: null, connection: "offline" });
    setView("projects");
  }, [setView]);

  const openProject = useCallback(
    async (id: string) => {
      const seq = ++openSeq.current;
      // Drain any prior leave/close before opening the next project so a stale
      // dynamic import can never close the newly created collab session.
      disconnect();
      await closingCollab.current;
      if (openSeq.current !== seq) return;
      try {
        (await import("../collab")).closeCollab();
      } catch {
        /* ignore collab unload failure */
      }
      if (openSeq.current !== seq) return;

      const project = await api.open(id);
      if (openSeq.current !== seq) return;

      setSshSource(project.source?.kind === "ssh" ? project.source : null);
      resetProjectState({
        projectId: id,
        previewFormat: recallText(`nexttex.previewFormat.${id}`) === "html" ? "html" : "pdf",
        projectName: project.name ?? "",
        projectRoot: typeof project.root === "string" ? project.root : "",
        projectRole: (project as any).myRole ?? "owner",
        canEdit: (project as any).canEdit !== false,
        connection: "connecting",
        tree: project.tree,
        settings: {
          autocompile: project.autocompile !== false,
          markErrors: project.markErrors !== false,
          markWarnings: project.markWarnings === true,
          engine: engineOf(project.engine),
          shellEscape: shellEscapeOf(project.shellEscape),
          pageLimit: countOf(project.pageLimit),
          blind: project.blind === true,
          pdfa: project.pdfa === true,
          language: typeof project.language === "string" ? project.language : "",
          wordLimits: limitsOf(project.wordLimits),
          keepAllVersions: project.keepAllVersions === true,
          notShared: Array.isArray((project as any).notShared) ? (project as any).notShared : [],
          notSharedDefaults: (project as any).notSharedDefaults !== false,
          hiddenWarnings: hiddenOf((project as any).hiddenWarnings),
        },
      });
      replayTranscript(project.transcript ?? [], { running: Boolean(project.agentBusy) });
      void reconcile();
      connect(id);
      void refreshContext(id);
      void refreshComments(id);
      void refreshPaperPdfs(id);
      setView("editor");

      try {
        keep(LAST_PROJECT_KEY, id);
      } catch {
        /* private browsing: the app works, it just forgets */
      }

      const remembered = recall(`nexttex.drawer.${id}`, { open: defaultDrawer }).open;
      setDrawerId(
        validDrawers.includes(remembered as TDrawer) ? (remembered as TDrawer) : defaultDrawer,
      );
      stillLayout.current = true;
      window.requestAnimationFrame(() =>
        window.requestAnimationFrame(() => {
          stillLayout.current = false;
        }),
      );
      setFolded((current) => recall(`nexttex.folded.${id}`, current));
      setWidths(recall(`nexttex.widths.${id}`, defaultWidths));

      const open = recall(`nexttex.open.${id}`, { tabs: [], active: "" } as {
        tabs: unknown;
        active: unknown;
      });
      const reopened: string[] = Array.isArray(open.tabs)
        ? (open.tabs as string[]).filter((t) => typeof t === "string").slice(0, 12)
        : [];
      const front = typeof open.active === "string" ? open.active : "";
      const previewed: string[] = (project as any).previews ?? [];
      const visible: string = (project as any).visible || previewed[0] || "";
      const inTree = new Set(pathsIn(project.tree));
      const active = inTree.has(front) ? front : visible;
      const strip = reopened.filter((path) => inTree.has(path));
      if (active && !strip.includes(active)) strip.push(active);
      setActivePreview(previewed.includes(active) ? active : visible, {
        tabs: strip.map((path): Tab => ({ path })),
        previews: previewed,
        candidates: (project as any).candidates ?? [],
        owners: (project as any).owners ?? {},
      });
      if (active) openFile(active).catch(() => undefined);
      for (const name of previewed) {
        api.compile(id, false, name, "open").catch(() => undefined);
      }
    },
    [
      defaultDrawer,
      defaultWidths,
      openFile,
      setDrawerId,
      setFolded,
      setSshSource,
      setView,
      setWidths,
      stillLayout,
      validDrawers,
    ],
  );

  const returnToProject = useCallback(() => {
    const id = get().projectId;
    if (!id) {
      setView("projects");
      return;
    }
    void openProject(id).catch(() => {
      setView("projects");
    });
  }, [openProject, setView]);

  return { leaveProject, openProject, returnToProject };
}
