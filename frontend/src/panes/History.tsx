import { useEffect, useRef, useState } from "react";
import api, { type Version } from "../api";
import { pick, useLocale, usePick, type Locale } from "../i18n";
import { get, refreshHistory, set, useStore } from "../store";
import { download } from "../chrome";
import { Button, IconButton } from "../ui/Button";
import { Input, Pressable, Segmented, Switch, useLabelId } from "../ui/controls";
import { KEEP_ALL_OFF, KEEP_ALL_ON, setKeepAllVersions } from "../keep-all";
import { ChevronDownIcon, ChevronRightIcon, DownloadIcon } from "../ui/icons";
import { Menu, MenuDivider, MenuItem } from "../ui/Menu";
import { atPointer, claimsRightClick, type Wanted } from "../place-menu";
import { isRenderable, isText, isViewable } from "./file-kinds";
import { sizeOf } from "../size";

/** Whose version this is.
 *
 *  `by` is the role -- the person or their agent -- and `peer` is the
 *  install.  Both are needed: "you" on a shared project means you and not
 *  your collaborator, and their agent's edits have to read as theirs rather
 *  than as Claude in the abstract.
 *
 *  A version with no peer was written here, which is what every version made
 *  before a project was shared says, so an old history reads exactly as it
 *  did.
 */
export function who(version: Version, me: string): string {
  const mine = !version.peer || version.peer === me;
  // A change somebody made to the file on disk, outside NextTex: another
  // editor, a pull, another agent. Nobody here typed it, so it is the
  // disk's, and whose disk when it was a collaborator's.
  if (version.by === "outside") {
    if (mine) return pick("本地磁盘", "On disk");
    const them = version.who || `${version.peer!.slice(0, 6)}…`;
    return pick(`${them} 的磁盘`, `On ${them}'s disk`);
  }
  // The agent that made it, which a version records since 29 October
  // 2026; one recorded before that was Claude's, the only agent there was.
  const agent = version.agent || "Claude";
  if (mine) return version.by === "claude" ? agent : pick("你", "you");
  const them = version.who || `${version.peer!.slice(0, 6)}…`;
  return version.by === "claude"
    ? pick(`${them} 的 ${agent}`, `${them}'s ${agent}`)
    : them;
}

/** The author's ink: the agent's pen, the disk in the second ink, since
 *  nobody here wrote it, and a person in the first. */
export function whoInk(version: Version): string {
  return version.by === "claude" ? "text-pen" : version.by === "outside" ? "text-ink-2" : "text-ink";
}

/** What this file used to say.
 *
 *  Versions are listed newest first and grouped by day, because "some time
 *  on Tuesday" is how people remember losing a paragraph. */
export default function History({
  onView,
  onOpen,
  onCompare,
  onClose,
  docked,
}: {
  onView: (sha: string | null) => void;
  /** Show the patch between the version being viewed and this one.
   *  Offered on every other row of the same file while a version is on
   *  screen, because a version on screen is the only thing there is to
   *  compare against. */
  onCompare?: (version: Version) => void;
  /** Bring a file to the front. Only the whole-project list needs it: a
   *  version belongs to a file, and reading one means being in that file. */
  onOpen: (path: string) => void | Promise<void>;
  onClose: () => void;
  /** Docked beside the editor when there is room; over it when there is not. */
  docked: boolean;
}) {
  const t = usePick();
  const locale = useLocale();
  const versions = useStore((s) => s.history);
  const failed = useStore((s) => s.historyFailed);
  const viewing = useStore((s) => s.viewing);
  const activePath = useStore((s) => s.activePath);
  const projectId = useStore((s) => s.projectId);
  const compile = useStore((s) => s.compile);
  const latexdiff = useStore((s) => Boolean(s.git?.latexdiff));
  const document = useStore((s) => s.activePreview);
  const [labelling, setLabelling] = useState<string | null>(null);
  /** The version whose marked-up PDF is being built, by its sha. */
  const [marking, setMarking] = useState<string | null>(null);
  /** The document now against the project as it stood at this version,
   *  marked up by latexdiff, in a tab of its own, opened at the press so a
   *  browser that refuses a window opened later still gives this one. */
  const changesAsPdf = async (version: Version, path: string) => {
    if (!projectId) return;
    const tab = window.open("", "_blank");
    setMarking(version.sha);
    try {
      const answer = await api.historyChangesPdf(projectId, path, version.sha, document ?? "");
      if (tab) tab.location.href = answer.url;
      else window.location.assign(answer.url);
    } catch (problem: any) {
      tab?.close();
      set({ error: problem?.message ?? String(problem) });
    } finally {
      setMarking(null);
    }
  };
  /** A version row's right-click menu: which version, and where. */
  const [rowMenu, setRowMenu] = useState<{ sha: string; at: Wanted } | null>(null);
  // A figure has no text to read, so selecting one of its versions opens
  // it in place here instead of parking the editor in a viewing mode that
  // would have nothing to show and nothing to diff.
  const [opened, setOpened] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  /** Which question this panel is answering. "file" is what this file used
   *  to say; "project" is what I changed this afternoon, which was
   *  previously only answerable by opening every file in turn. */
  const [scope, setScope] = useState<"file" | "project">("file");
  const [timeline, setTimeline] = useState<(Version & { path: string })[]>([]);
  const [timelineFailed, setTimelineFailed] = useState(false);
  // Whether the list has had its first answer, per scope: an empty list
  // before it means nothing is known yet, not "Nothing yet", and the
  // sentence is drawn only once it is true.
  const [fileKnown, setFileKnown] = useState(false);
  const [timelineKnown, setTimelineKnown] = useState(false);
  const [held, setHeld] = useState("");
  /** Which folded row, by its stamp, is showing the files it holds. */
  const [unfolded, setUnfolded] = useState<string | null>(null);
  const binary = Boolean(activePath) && !isText(activePath!);
  const blobUrl = (sha: string, download = false) =>
    projectId && activePath
      ? api.historyBlobUrl(projectId, activePath, sha, download)
      : "";

  // A new file is unknown until its first answer; a build on the same
  // file keeps what is known while the list is read again.
  useEffect(() => {
    setFileKnown(false);
  }, [projectId, activePath]);
  useEffect(() => {
    if (!projectId || !activePath) return;
    let dropped = false;
    void refreshHistory(projectId, activePath).then(() => {
      if (!dropped) setFileKnown(true);
    });
    return () => {
      dropped = true;
    };
  }, [projectId, activePath, compile]);

  // And whenever the server says a file's log gained a version.  A build
  // was the only trigger, which is right for a `.tex` and nothing else:
  // a `.md` typed into never builds, so its versions were recorded and
  // the panel went on showing the list from when it opened.  The size
  // and the timeline follow the same event, since both can have grown.
  const changed = useStore((s) => s.historyChanged);
  const [grown, setGrown] = useState(0);
  useEffect(() => {
    if (!changed || !projectId) return;
    if (activePath && changed.paths.includes(activePath)) {
      refreshHistory(projectId, activePath);
    }
    setGrown(changed.at);
  }, [changed]);

  // What the whole history costs on disk. Read with the panel and again
  // after a build, which is when it can have grown.
  useEffect(() => {
    if (!projectId) return;
    let dropped = false;
    api
      .historySize(projectId)
      .then((answer) => !dropped && setHeld(sizeOf(answer.bytes)))
      .catch(() => !dropped && setHeld(""));
    return () => {
      dropped = true;
    };
  }, [projectId, compile, grown]);

  // Read on the way into the whole-project view and again after a build,
  // which is the same trigger the per-file list uses: a build is the point
  // at which a session's typing has become versions.
  useEffect(() => {
    if (scope !== "project" || !projectId) return;
    let dropped = false;
    api
      .timeline(projectId)
      .then((answer) => {
        if (dropped) return;
        setTimeline(answer.versions);
        setTimelineFailed(false);
      })
      .catch(() => {
        if (!dropped) setTimelineFailed(true);
      })
      .finally(() => {
        if (!dropped) setTimelineKnown(true);
      });
    return () => {
      dropped = true;
    };
  }, [scope, projectId, compile, grown]);

  /** What the list is showing. Both shapes are versions; the project one
   *  carries the file each belongs to, which is the only difference. */
  const rows: (Version & { path?: string })[] =
    scope === "project" ? timeline : versions;
  const name = activePath?.split("/").pop() ?? "";
  // Which install this is, so a version can say "you" rather than a name.
  const me = useStore((s) => s.peerId);

  const choose = async (version: Version & { path?: string }, selected: boolean) => {
    const sha = version.sha;
    // A row in the whole-project list belongs to a file that may not be
    // the one on screen. Reading it means being in that file, so the file
    // comes to the front and the panel goes back to answering the
    // per-file question, which is the one it can answer from there.
    if (scope === "project" && version.path && version.path !== activePath) {
      await onOpen(version.path);
      setScope("file");
      if (projectId) await refreshHistory(projectId, version.path);
    }
    // Two versions of a file open in two different places, and which of
    // them applies is a question about the file rather than the version.
    //
    // A picture or a PDF opens in the pane that shows the file, at the size
    // the writer chooses, with the same zoom and the same page controls as
    // the current one.  Judging a figure is the whole reason to open an old
    // one, and a 180px thumbnail inside a 264px panel is not judging it --
    // and a PDF figure, which is the format figures are kept in precisely
    // because it scales, had no preview here at all.
    //
    // What still opens in place is a version this machine does not hold,
    // which has nothing to show anywhere, and a file neither viewer can
    // draw, where the honest offer is the download.
    const shown = Boolean(activePath) && isViewable(activePath!);
    if (version.here === false || (binary && !shown)) {
      setConfirming(null);
      setOpened((current) => (current === sha ? null : sha));
      return;
    }
    onView(selected ? null : sha);
  };

  const restore = async (sha: string) => {
    const projectId = get().projectId;
    if (!projectId || !activePath) return;
    try {
      await api.restoreVersion(projectId, activePath, sha);
      setConfirming(null);
      setOpened(null);
      refreshHistory(projectId, activePath);
      // The pane showing the file is keyed on this, so the restored figure
      // appears rather than the browser's cached copy of the old one.
      set({ pdfStamp: Date.now() });
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  // The keyboard arrives with the panel.  Opened from the status strip or
  // the tree's row menu, the panel took focus nowhere, so Escape and Tab
  // did nothing until somebody clicked into it; the design record has said
  // since the agent shortcut landed that this panel owns Escape while it
  // is open, and for a long time only the banner did.
  const root = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    root.current?.focus({ preventScroll: true });
  }, []);

  return (
    <div
      ref={root}
      tabIndex={-1}
      data-testid="history-panel"
      // On the second surface with no rule at its edge: the step of tone
      // is the separation, as the page draws every drawer.  The bar and
      // the one drawer come with the activity bar; until then the panel
      // keeps its dock beside the editor and its overlay over it.
      className={`outline-none ${
        docked
          ? "nx-arrive flex h-full w-full min-w-0 shrink-0 flex-col bg-surface-2"
          : "nx-arrive absolute right-0 top-0 z-20 flex h-full w-66 flex-col bg-surface-2 shadow-float"
      }`}
      onKeyDown={(event) => {
        // Escape leaves one level at a time, the way it does on the agent
        // screen: a version being viewed goes back to now first, which the
        // banner's own listener answers, and the next press closes the
        // panel.  The naming input stops its own Escape before it gets
        // here, so cancelling a name does not close anything, and so does
        // a row's right-click menu, which marks the key as its own.
        if (event.key !== "Escape" || viewing || event.defaultPrevented) return;
        event.preventDefault();
        onClose();
      }}
    >
      {/* Two rows.  The first version put the title, the scope toggle,
          the file name, the size and the close chevron in one 32px row,
          and everything but the name was shrink-0: about 300px of it in a
          264px panel, so the name was squeezed to nothing and the chevron
          was drawn over the size.  The first row is the handle: the
          title, the file, and the one control that closes it.  The
          second is a toolbar, which is a different kind of thing and does
          not close on a click. */}
      {/* The drawer's heading row, as the page draws every drawer: the
          title, the file it is about in the third ink, and the one
          control that closes it.  The row is the handle. */}
      <div
        className="flex shrink-0 cursor-pointer items-center gap-2 pb-1.5 pl-3.5 pr-2 pt-2.5"
        title={t("关闭历史", "Close the history")}
        data-testid="history-header"
        onClick={(event) => {
          if ((event.target as HTMLElement).closest("button")) return;
          onClose();
        }}
      >
        <span className="t-ui-lg shrink-0 text-ink">{t("历史", "History")}</span>
        {scope === "file" && name ? (
          <span className="t-meta min-w-0 flex-1 truncate text-ink-3" title={activePath ?? undefined}>
            {name}
          </span>
        ) : (
          <span className="flex-1" />
        )}
        {/* The file's whole history as an audit trail: a ZIP the server
            builds when asked.  Only while one file is shown, since the
            trail is a file's. */}
        {scope === "file" && activePath && projectId ? (
          <IconButton
            label={t("将此文件的历史打包下载为 ZIP", "Download this file's history as a ZIP")}
            data-testid="history-export"
            onClick={() =>
              void download(api.historyExportUrl(projectId, activePath), `${name}-history.zip`, t("历史记录", "the history"))
            }
          >
            <DownloadIcon />
          </IconButton>
        ) : null}
        <IconButton label={t("关闭历史", "Close the history")} onClick={onClose}>
          <ChevronRightIcon />
        </IconButton>
      </div>
      <div
        className="flex h-8 shrink-0 items-center justify-between px-2"
        data-testid="history-toolbar"
      >
        {/* Two questions, not two panels: what this file used to say, and
            what I changed this afternoon.  The second was answerable only
            by opening every file in turn. */}
        <Segmented
          tone="drawer"
          label={t("查看范围", "Which versions")}
          value={scope}
          options={[
            {
              value: "file",
              label: t("当前文件", "This file"),
              title: t("当前编辑文件的版本历史", "Versions of the file in the editor"),
            },
            {
              value: "project",
              label: t("整个项目", "Whole project"),
              title: t("所有文件的版本历史，按最新优先排列", "Every file's versions, newest first"),
            },
          ]}
          onChange={setScope}
        />
        {/* What the project's history is holding, before anybody decides
            whether to empty it. */}
        {held ? (
          <span
            className="t-meta shrink-0 pr-2 text-ink-3"
            data-testid="history-size"
            title={t("该项目历史记录占用的磁盘空间", "What this project's history holds on disk")}
          >
            {t(`已保留 ${held}`, `${held} kept`)}
          </span>
        ) : null}
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-2">
        {rows.length === 0 && (scope === "file" ? failed : timelineFailed) ? (
          <p className="t-meta p-2 text-ink-2" data-testid="history-unavailable">
            {scope === "file"
              ? t(
                  "无法读取此文件的版本历史。文件并未丢失，这只是连接服务器时出现问题。",
                  "Could not read the versions of this file. Nothing has been lost; this is about reaching the server, not about the file.",
                )
              : t(
                  "无法读取该项目的版本历史。文件并未丢失，这只是连接服务器时出现问题。",
                  "Could not read the project's versions. Nothing has been lost; this is about reaching the server.",
                )}
          </p>
        ) : null}
        {rows.length === 0 && (scope === "file" ? fileKnown && !failed : timelineKnown && !timelineFailed) ? (
          <p className="t-meta p-2 text-ink-2">
            {scope === "project"
              ? t(
                  "该项目尚无历史记录。文件首次修改后将自动保留版本。",
                  "Nothing yet in this project. Versions are kept from the moment a file is first changed.",
                )
              : binary
                ? t(
                    `${name} 尚无历史记录。首次替换该文件后将自动保留版本。`,
                    `Nothing yet for ${name}. Versions are kept from the moment it is first replaced.`,
                  )
                : t(
                    `${name || "此文件"}尚无历史记录。首次修改后将自动保留版本。`,
                    `Nothing yet for ${name || "this file"}. Versions are kept from the moment you first change it.`,
                  )}
          </p>
        ) : null}
        {rows.map((version, index) => {
          const day = dayOf(version.at, locale);
          const first = index === 0 || dayOf(rows[index - 1].at, locale) !== day;
          const selected = viewing?.sha === version.sha;
          // Listed, and not on this disk. A collaborator's version arrives
          // as a line and its contents come when somebody asks for them.
          const elsewhere = version.here === false;
          // Whose file this row is about. In the per-file list that is
          // always the file on screen; in the project list it is whatever
          // the row says, and the thumbnail and the extension have to
          // follow the row rather than the editor.
          const rowPath = version.path ?? activePath ?? "";
          const rowBinary = Boolean(rowPath) && !isText(rowPath);
          // A tick's row stands for several files, so the controls that
          // belong to one version, naming and comparing, are not drawn on
          // it; they are reached through the file's own list.
          const folded = scope === "project" && (version.count ?? 1) > 1;
          // A row that has been chosen, by viewing its version or by
          // opening a figure's in place.  Its controls are drawn without
          // a pointer over it: hover is the only way they appeared, and a
          // finger has no hover, nor does a keyboard.  Focus inside the
          // row shows them too, for the same reason.
          const lit = selected || opened === version.sha;
          const reveal = lit
            ? "flex"
            : "hidden group-hover:flex group-focus-within:flex";
          // Compare is offered against the version on screen, of the same
          // text file, and never on a tick that stands for several.
          const comparable = Boolean(
            !folded &&
              onCompare &&
              viewing?.version &&
              viewing.version.sha !== version.sha &&
              viewing.path === rowPath &&
              !rowBinary,
          );
          return (
            <div key={`${version.sha}-${version.at}`}>
              {first ? (
                <div className="t-meta sticky top-0 bg-surface-2 px-2 pb-0.5 pt-2.5 text-ink-3">
                  {day}
                </div>
              ) : null}
              {/* A plain div with a click handler, not `role="button"`.
                  The role turned the row into a widget with a naming
                  input and a row menu inside it, which is the axe rule
                  `nested-interactive`, impact serious: assistive
                  technology is told the row is one button and the
                  controls in it are folded into its name or unreachable.
                  Without the role it is a clickable region, and the
                  keyboard route is the real button below, which carries
                  the row's name. The keydown guard that used to be here,
                  ignoring keys aimed at children, was the same problem
                  seen from the inside: every space typed into a name was
                  swallowed by the row's own Space handler and toggled the
                  version on the way past. Real controls do not need it. */}
              <div
                data-testid="version"
                data-sha={version.sha}
                data-by={version.by}
                // `bg-surface`, not `bg-surface-2`: the panel's own ground
                // is surface-2, so a hover or a selection drawn in it was
                // invisible and the pen bar was all that marked the row.
                // The file tree draws the same rule one step off its own
                // ground, which is what this is.
                // As the page draws a version: the time in the third ink,
                // who in the first (the pen for Claude), the size at the
                // right giving way to Compare and Rename under the pointer,
                // and the reason or the name as a second line.  The chosen
                // row and the hovered row take the wash.
                className={`group relative flex cursor-pointer flex-col gap-0.5 rounded-control px-2 py-1.25 text-compact leading-4.5 text-ink-2 hover:bg-wash ${
                  lit ? "bg-wash" : ""
                }`}
                onClick={() => choose(version, selected)}
                onContextMenu={(event) => {
                  // The row's click, Compare and Name it at the pointer.  Not on a
                  // tick for several files, which has neither, and not in
                  // the naming field, which keeps its Cut and Paste.
                  if (folded || !claimsRightClick(event)) return;
                  if ((event.target as HTMLElement).closest("input, button:not(.pointer-events-none)")) return;
                  event.preventDefault();
                  setRowMenu({ sha: version.sha, at: atPointer(event, event.currentTarget, 200) });
                }}
              >
                {rowMenu?.sha === version.sha ? (
                  // A child of the row, so a press on an item is kept from
                  // reaching the row's own click, which would choose it.
                  <div onClick={(event) => event.stopPropagation()}>
                    <Menu
                      open
                      wanted={rowMenu.at}
                      onClose={() => setRowMenu(null)}
                      label={t("版本", "Version")}
                      testid="version-row-menu"
                      width={200}
                    >
                      {/* What a click on the row does, first, so the menu
                          always holds the row's two things to do rather
                          than Name it alone when there is nothing to
                          compare with. */}
                      <MenuItem
                        onClick={() => {
                          setRowMenu(null);
                          void choose(version, selected);
                        }}
                      >
                        {selected ? t("返回当前版本", "Back to now") : t("查看此版本", "Show this version")}
                      </MenuItem>
                      <MenuDivider />
                      {comparable ? (
                        <MenuItem
                          onClick={() => {
                            setRowMenu(null);
                            onCompare?.(version);
                          }}
                        >
                          {t("对比", "Compare")}
                        </MenuItem>
                      ) : null}
                      <MenuItem
                        onClick={() => {
                          setRowMenu(null);
                          setLabelling(version.sha);
                        }}
                      >
                        {version.label ? t("重命名", "Rename") : t("命名", "Name it")}
                      </MenuItem>
                      {latexdiff && !rowBinary ? (
                        <MenuItem
                          onClick={() => {
                            setRowMenu(null);
                            void changesAsPdf(version, rowPath);
                          }}
                        >
                          {t("变更标注 PDF", "Changes as PDF")}
                        </MenuItem>
                      ) : null}
                    </Menu>
                  </div>
                ) : null}
                {/* The keyboard's way in, and the row's accessible name.
                    `pointer-events-none` so a click is the row's, once:
                    the row above already answers the pointer, and a
                    button stacked over it would answer the same press a
                    second time and toggle the version straight back. */}
                <Pressable
                  className="pointer-events-none absolute inset-0"
                  aria-label={t(
                    `${who(version, me)} 于 ${timeOf(version.at, locale)} 保存的版本`,
                    `Version from ${who(version, me)} at ${timeOf(version.at, locale)}`,
                  )}
                  onClick={() => choose(version, selected)}
                />
                <div className="relative z-10 flex flex-col gap-0.5">
                <div className="flex items-center gap-2.5">
                  {rowBinary ? (
                    <span
                      aria-hidden
                      className="mr-1 flex h-6 w-6 shrink-0 items-center justify-center self-center overflow-hidden rounded-mark bg-surface-3"
                    >
                      {isRenderable(rowPath) && !elsewhere ? (
                        <img
                          src={blobUrl(version.sha)}
                          alt=""
                          className="h-full w-full object-contain"
                        />
                      ) : (
                        <span className="nx-mono-11 text-ink-3">
                          {rowPath.split(".").pop()?.slice(0, 3)}
                        </span>
                      )}
                    </span>
                  ) : null}
                  <span className="t-meta tnum whitespace-nowrap text-ink-3">{timeOf(version.at, locale)}</span>
                  <span className={whoInk(version)} data-testid="version-who">
                    {who(version, me)}
                  </span>
                  <span className="flex-1" />
                  {/* The controls take the size's place on hover rather
                      than sitting on top of it. */}
                  <span
                    className={`t-meta tnum text-ink-3 ${
                      lit ? "hidden" : "group-hover:hidden group-focus-within:hidden"
                    }`}
                    title={
                      elsewhere
                        ? t("此版本仅存于协作者设备中", "Only a collaborator has this one")
                        : undefined
                    }
                  >
                    {elsewhere ? t("在别处", "elsewhere") : size(version.bytes)}
                  </span>
                  <span className={`items-center gap-0.5 ${reveal}`}>
                    {comparable ? (
                      <Button
                        size="inline"
                        title={t(
                          "显示当前查看版本与此版本之间的差异",
                          "Show what changed between the version on screen and this one",
                        )}
                        data-testid="version-compare"
                        onClick={(event) => {
                          event.stopPropagation();
                          onCompare?.(version);
                        }}
                      >
                        {t("对比", "Compare")}
                      </Button>
                    ) : null}
                    {!folded && !(latexdiff && version.label && !rowBinary) ? (
                      <Button
                        size="inline"
                        title={t("为该版本命名，使其永久保留不被精简", "Name this version so it is never thinned away")}
                        onClick={(event) => {
                          event.stopPropagation();
                          setLabelling(version.sha);
                        }}
                      >
                        {version.label ? t("重命名", "Rename") : t("命名", "Name it")}
                      </Button>
                    ) : null}
                    {/* On a named version, "submitted v1", in Rename's place,
                        since it is the reason a version is named and the
                        row cannot hold both at the drawer's narrowest;
                        Rename and it are in every version's menu. */}
                    {latexdiff && version.label && !folded && !rowBinary ? (
                      <Button
                        size="inline"
                        title={t(
                          "生成当前文档与该历史版本的修订对照 PDF",
                          "The document now against the project as it stood at this version, marked up",
                        )}
                        data-testid="version-changes-pdf"
                        disabled={marking === version.sha}
                        onClick={(event) => {
                          event.stopPropagation();
                          void changesAsPdf(version, rowPath);
                        }}
                      >
                        {marking === version.sha ? t("正在生成", "Building") : t("变更标注 PDF", "Changes as PDF")}
                      </Button>
                    ) : null}
                  </span>
                </div>
                {scope === "project" && !folded ? (
                  <span
                    className="t-meta truncate text-ink-3"
                    data-testid="history-scope-path"
                    title={version.path}
                  >
                    {version.path}
                  </span>
                ) : null}
                {folded ? (
                  /* One watcher tick, many files: a `git pull`. The row
                     says how many and unfolds to name them, and each name
                     is the way into that file's own history, which is
                     where a version can be opened, named or restored. */
                  <div className="flex flex-col gap-0.5" data-testid="history-tick">
                    <Pressable
                      className="flex items-center gap-1 self-start text-small text-ink-3 hover:text-ink"
                      aria-expanded={unfolded === version.source}
                      data-testid="history-tick-toggle"
                      onClick={(event) => {
                        event.stopPropagation();
                        setUnfolded((current) =>
                          current === version.source ? null : version.source ?? null,
                        );
                      }}
                    >
                      {unfolded === version.source ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
                      {t(`${version.why}，共 ${version.count} 个文件`, `${version.why}, ${version.count} files`)}
                    </Pressable>
                    {unfolded === version.source
                      ? version.paths!.map((path) => (
                          <Pressable
                            key={path}
                            className="t-meta truncate pl-4 text-left text-ink-3 hover:text-ink"
                            data-testid="history-tick-path"
                            onClick={(event) => {
                              event.stopPropagation();
                              void choose({ ...version, path }, false);
                            }}
                          >
                            {path}
                          </Pressable>
                        ))
                      : null}
                  </div>
                ) : version.label ? (
                  <span className="text-small text-ink">{version.label}</span>
                ) : version.why ? (
                  <span className="truncate text-small text-ink-3" title={version.why}>
                    {version.why}
                  </span>
                ) : null}
                {elsewhere && opened === version.sha ? (
                  <div className="mt-1" data-testid="version-elsewhere">
                    <span className="t-meta text-ink-2">
                      {t(
                        "此版本仅存于协作者的设备中，待对方下次上线后将自动同步。",
                        "Only a collaborator has this one. It arrives when they are next online.",
                      )}
                    </span>
                  </div>
                ) : null}
                {binary && !elsewhere && opened === version.sha ? (
                  <div className="mt-2" data-testid="version-open">
                    {/* No thumbnail here any more.  A file that reaches this
                        branch is one neither viewer can draw, so there was
                        never a picture to show; the ones that can be drawn
                        now open in the pane. */}
                    <div className="flex flex-wrap items-center gap-2">
                      {confirming === version.sha ? (
                        <>
                          <span className="t-meta text-ink-2">
                            {t("要用此版本替换当前文件吗？", "Replace the file with this?")}
                          </span>
                          <Button
                            size="inline"
                            variant="danger"
                            onClick={(event) => {
                              event.stopPropagation();
                              void restore(version.sha);
                            }}
                          >
                            {t("恢复", "Restore")}
                          </Button>
                          <Button
                            size="inline"
                            onClick={(event) => {
                              event.stopPropagation();
                              setConfirming(null);
                            }}
                          >
                            {t("保留", "Keep")}
                          </Button>
                        </>
                      ) : (
                        <Button
                          size="inline"
                          onClick={(event) => {
                            event.stopPropagation();
                            setConfirming(version.sha);
                          }}
                        >
                          {t("恢复此版本", "Restore this")}
                        </Button>
                      )}
                      <Button
                        size="inline"
                        onClick={(event) => {
                          event.stopPropagation();
                          void download(blobUrl(version.sha, true), name, t("该版本", "the version"));
                        }}
                      >
                        {t("下载", "Download")}
                      </Button>
                    </div>
                  </div>
                ) : null}
                {labelling === version.sha ? (
                  <Input
                    autoFocus
                    defaultValue={version.label ?? ""}
                    placeholder={t("为此版本命名", "Name this version")}
                    className="t-meta mt-1 w-full border-b border-pen bg-transparent text-ink outline-none"
                    onClick={(event) => event.stopPropagation()}
                    onBlur={() => setLabelling(null)}
                    onKeyDown={async (event) => {
                      if (event.key === "Escape") {
                        // The name is cancelled and nothing else: the
                        // panel's own Escape would close it otherwise.
                        event.stopPropagation();
                        setLabelling(null);
                      }
                      if (event.key !== "Enter") return;
                      const value = event.currentTarget.value.trim();
                      setLabelling(null);
                      const id = get().projectId;
                      if (!id || !activePath) return;
                      // A name that did not stick used to say nothing at
                      // all: the input closed on Enter whatever happened,
                      // and the refusal was an unhandled rejection.
                      try {
                        await api.labelVersion(id, activePath, version.sha, value);
                      } catch (error: any) {
                        set({ error: error.message });
                      }
                      refreshHistory(id, activePath);
                    }}
                  />
                ) : null}
                </div>
              </div>
            </div>
          );
        })}
      </div>
      {projectId ? <KeepEvery projectId={projectId} /> : null}
    </div>
  );
}

/** Keep every version, at the drawer's foot: the project's switch that
 *  stops its history thinning old versions.  The same switch is on the
 *  settings sheet's This project group. */
function KeepEvery({ projectId }: { projectId: string }) {
  const t = usePick();
  const keeping = useStore((s) => s.settings.keepAllVersions);
  const id = useLabelId();
  return (
    <div className="nx-drawer-switch shrink-0" data-testid="history-keep-all">
      <div className="nx-drawer-switch-text">
        <span id={id}>{t("保留所有版本", "Keep every version")}</span>
        <small>
          {keeping
            ? t(
                "保留每一次保存的版本。90 秒内的连续输入仍合并为一个版本，历史占用空间会增长更快。",
                KEEP_ALL_ON,
              )
            : t(
                "旧版本在一天后按每小时保留一个，一周后按每天保留一个，90 天后按每周保留一个。",
                KEEP_ALL_OFF,
              )}
        </small>
      </div>
      <Switch
        checked={keeping}
        aria-labelledby={id}
        onChange={(on) => setKeepAllVersions(projectId, on)}
        data-testid="history-keep-all-switch"
      />
    </div>
  );
}

/** The strip that says you are not looking at now.
 *
 *  It has to be unmistakably not the tab bar: read-only, historical text
 *  in the editor is the single most consequential state this app has, and
 *  announcing it in the same fill as more toolbar is how somebody types
 *  into last Tuesday and wonders why nothing happens. */
export function ViewingBanner({
  version,
  onRestore,
  onBack,
  onToggleChanges,
  showingChanges,
  onDownload,
}: {
  version: Version;
  onRestore: () => void;
  onBack: () => void;
  /** One control for what changed, where there were two: the shading in
   *  the editor that marks what is gone, in place, and the unified patch
   *  under the banner that shows what arrived as well.  They answer one
   *  question, so "What changed" turns both on and "Hide what changed"
   *  both off, as the page draws it. */
  onToggleChanges: () => void;
  showingChanges: boolean;
  /** Present when what is being viewed is a figure rather than text.
   *
   *  Two things follow from it, and they are the same fact twice: there is
   *  no diff to show, so the toggle that offers one goes; and the panel's
   *  own download button went with the thumbnail it sat under, so it comes
   *  back here, where the version it applies to is the one on screen. */
  onDownload?: () => void;
}) {
  const t = usePick();
  const locale = useLocale();
  const [confirming, setConfirming] = useState(false);
  const me = useStore((s) => s.peerId);

  // Escape leaves, as it does everywhere else in the app.
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      const active = document.activeElement as HTMLElement | null;
      if (active?.tagName === "TEXTAREA" || active?.tagName === "INPUT") return;
      onBack();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onBack]);

  // A row that wraps rather than one that tears.  The banner was a fixed
  // 26px with nothing said about wrapping, and the editor pane beside a
  // docked history panel is narrow enough that the buttons' own labels
  // broke across two lines inside it, "Show what's" over "gone", with
  // the second line drawn outside the bar.  Each control keeps its rule
  // with it, so a second row, when there has to be one, starts with a
  // label rather than a stray line.
  // As the page draws it: a 32 px strip in the pen wash for Claude's
  // version and the hint wash for a person's, the time, who, the reason,
  // and at the right What changed, Restore and Back to now, with no rules
  // between them.  It wraps rather than tears in a narrow pane.
  return (
    <div
      className={`nx-arrive t-meta flex min-h-8 shrink-0 flex-wrap items-center gap-x-3 whitespace-nowrap px-3 ${
        version.by === "claude" ? "bg-pen-wash" : "bg-hint-wash"
      }`}
      data-testid="viewing-banner"
    >
      <span className="h-8 leading-8 text-ink">
        {t(`正在查看 ${timeOf(version.at, locale)}`, `Viewing ${timeOf(version.at, locale)}`)}
      </span>
      <span className={whoInk(version)}>{who(version, me)}</span>
      {version.label || version.why ? (
        <span
          className="min-w-0 flex-1 truncate text-ink-2"
          title={version.label || version.why}
        >
          {version.label || version.why}
        </span>
      ) : (
        <span className="flex-1" />
      )}
      <span className="flex h-8 items-center gap-0.5">
        {onDownload ? (
          <Button size="inline" onClick={onDownload}>
            {t("下载", "Download")}
          </Button>
        ) : (
          <Button size="inline" onClick={onToggleChanges} data-testid="toggle-patch">
            {showingChanges ? t("隐藏改动", "Hide what changed") : t("查看改动", "What changed")}
          </Button>
        )}
        {confirming ? (
          <>
            <span className="px-1 text-ink-2">{t("要用此版本替换当前文件吗？", "Replace the file with this?")}</span>
            <Button
              size="inline"
              variant="danger"
              onClick={() => {
                setConfirming(false);
                onRestore();
              }}
            >
              {t("恢复", "Restore")}
            </Button>
            <Button size="inline" onClick={() => setConfirming(false)}>
              {t("保留", "Keep")}
            </Button>
          </>
        ) : (
          <Button size="inline" onClick={() => setConfirming(true)}>
            {t("恢复此版本", "Restore this")}
          </Button>
        )}
        <Button size="inline" className="!text-ink" onClick={onBack}>
          {t("返回当前", "Back to now")}
        </Button>
      </span>
    </div>
  );
}

function timeOf(at: number, locale: Locale): string {
  return new Date(at).toLocaleTimeString(locale === "zh-CN" ? "zh-CN" : [], {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function dayOf(at: number, locale: Locale): string {
  const date = new Date(at);
  const today = new Date();
  const yesterday = new Date(Date.now() - 86_400_000);
  if (date.toDateString() === today.toDateString()) return pick("今天", "Today", locale);
  if (date.toDateString() === yesterday.toDateString()) return pick("昨天", "Yesterday", locale);
  return date.toLocaleDateString(locale === "zh-CN" ? "zh-CN" : [], {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

// Moved to `../size`, where the file tree and this panel can share one
// answer: two formatters would round the same number two ways.
const size = sizeOf;

