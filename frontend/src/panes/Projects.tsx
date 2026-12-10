import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { optional } from "../Boundary";
import { forgetProject } from "../remember";
import api, {
  saveBlob,
  type ProjectSummary,
} from "../api";
import Logo from "../Logo";
import { downloadZip } from "../chrome";
import Settings from "./Settings";
import InstanceBadge from "./InstanceBadge";
import TopRightControls from "./TopRightControls";
import UserMenu, { type CurrentUserInfo } from "./UserMenu";
import { Button, IconButton } from "../ui/Button";
import { Empty, Field, Heading, Kbd, Pressable, Segmented } from "../ui/controls";
import { Menu, MenuDivider, MenuItem } from "../ui/Menu";
import { Sheet } from "../ui/Sheet";
import {
  ChevronDownIcon, ChevronLeftIcon, HelpIcon, MoreIcon, PlusIcon, ReportIcon, SearchIcon, ShareIcon, SparkIcon,
} from "../ui/icons";
import { atPointer, claimsRightClick, under, type Wanted } from "../place-menu";
import { toShell } from "../viewport";
import { agentName } from "../agent-name";
import { set, useStore } from "../store";
import { openedWords, projectLocation, rowAfterKey, rowMarks, stateWords } from "../project-row";
import { tabStopFor } from "../tree";
import {
  SORT_STORAGE, sortKeyFrom, viewCounts, visibleProjects, type ProjectView, type SortKey,
} from "../project-filter";
import { createLabel, installNeeds, type GuideInfo, type TemplateInfo } from "../templates";
import { APPEARANCE_CHANGED, readStored, writeStored } from "../appearance";
import { breakpoints } from "../layout";
import { viewportWidth } from "../viewport";
import { onFrame } from "../timing";

// Lazy, like the in-project tutorial: help text is not something a first
// visit should have to download before the project list appears.
const ScreenGuide = optional("ScreenGuide", () => import("./tutorial/ScreenGuide"));
// And the folder picker, which is behind a button most visits never press.
const FolderPicker = lazy(() => import("./FolderPicker"));
const SshProjectPicker = optional("SshProjectPicker", () => import("./SshProjectPicker"));
// The template browser is opened from one sheet's Change, so it waits
// for that press rather than riding in the projects screen's first load.
const TemplateBrowser = lazy(() =>
  import("./TemplateBrowser").then((module) => ({ default: module.TemplateBrowser })),
);
const LabShareSheet = optional("LabShareSheet", () => import("../lab/LabShareSheet"));
const AdminSheet = optional("AdminSheet", () => import("../lab/AdminSheet"));
const ReportSheet = optional("ReportSheet", () => import("./ReportSheet"));
import { classify } from "../arrive-source";
import { usePick } from "../i18n";

type Way = "create" | "add" | "bring" | "ssh";
const WAY_TITLES: Record<Way, { zh: string; en: string }> = {
  create: { zh: "新建项目", en: "New project" },
  add: { zh: "上传压缩包", en: "Upload a zip" },
  ssh: { zh: "打开 SSH 文件夹", en: "Open an SSH folder" },
  bring: { zh: "从外部导入", en: "Bring one from elsewhere" },
};
const OTHER_WAYS: { key: Way; labelZh: string; labelEn: string; noteZh: string; noteEn: string }[] = [
  { key: "add", labelZh: "上传压缩包", labelEn: "Upload a zip", noteZh: "上传本地 .zip 压缩包以创建新项目。", noteEn: "Upload a .zip archive from your computer to create a project." },
  { key: "ssh", labelZh: "打开 SSH 文件夹", labelEn: "Open an SSH folder", noteZh: "连接远程主机并选择 SSH 目录中的项目。", noteEn: "Connect to a host and select a remote project." },
  { key: "bring", labelZh: "从外部导入", labelEn: "Bring one from elsewhere", noteZh: "上传 .zip 压缩包，或通过 arXiv 编号 / Git 仓库链接导入。", noteEn: "Upload a .zip, or import an arXiv id or git URL." },
];

/** The project list.  Downloads live here as well as inside an open project:
 *  the moment a copy is most wanted is often before opening anything. */
export default function Projects({
  onOpen,
  onClose,
  current,
  canClose,
  onChangeAgent,
}: {
  onOpen: (id: string) => Promise<void> | void;
  onClose?: () => void;
  /** The project this window came here from, which Back returns to.  Its
   *  row is never "open in another window": the window it is open in is
   *  this one, and the list fetched on the way here races the server
   *  noticing that this window's stream has closed, so without this the
   *  row the writer just left said so for as long as the screen stayed. */
  current?: string;
  canClose: boolean;
  /** Back to the screen that chose the agent. */
  onChangeAgent?: () => void;
}) {
  const t = usePick();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const backName = projects.find((project) => project.id === current)?.name ?? "";
  /** Where home is on the machine running NextTex, for the rows' paths. */
  const [home, setHome] = useState("");
  /** Ids a browser is holding open, as of the last fetch of the list. */
  const [watched, setWatched] = useState<string[]>([]);
  const [guide, setGuide] = useState(false);
  /** What is typed into the search box above the list. */
  const [query, setQuery] = useState("");
  const filterBox = useRef<HTMLInputElement | null>(null);
  const helpButton = useRef<HTMLButtonElement | null>(null);
  /** Whether the list has answered once.  The heading and the controls
   *  above the list wait for it, so the screen does not draw a count of
   *  nothing for the length of a fetch. */
  const [loaded, setLoaded] = useState(false);
  /** The list's order, kept per browser: somebody who sorts by name wants
   *  it that way tomorrow. */
  const [sort, setSort] = useState<SortKey>(() => sortKeyFrom(readStored(SORT_STORAGE)));
  const chooseSort = (key: SortKey) => {
    setSort(key);
    writeStored(SORT_STORAGE, key);
  };
  /** A failure that belongs to a row rather than to the form in the rail:
   *  a PDF that did not typeset, a remove the server refused. */
  const [listError, setListError] = useState<string | null>(null);
  // The shell's width, in its own pixels, the way `App.tsx` keeps it: on
  // a phone the rail is a strip and the ways in are a drawer behind New.
  const [width, setWidth] = useState(viewportWidth);
  useEffect(() => {
    const onResize = onFrame(() => setWidth(viewportWidth()));
    window.addEventListener("resize", onResize);
    window.addEventListener(APPEARANCE_CHANGED, onResize);
    return () => {
      onResize.cancel();
      window.removeEventListener("resize", onResize);
      window.removeEventListener(APPEARANCE_CHANGED, onResize);
    };
  }, []);
  const phone = breakpoints(width).phone;
  /** The menu of the other ways in, and where it goes. */
  const [waysOpen, setWaysOpen] = useState(false);
  const [waysAt, setWaysAt] = useState<Wanted | null>(null);
  const waysButton = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (!waysOpen) return;
    const box = waysButton.current?.getBoundingClientRect();
    if (box) setWaysAt({ left: toShell(box.right) - 280, top: toShell(box.bottom) + 4, flip: toShell(box.top) - 4 });
  }, [waysOpen]);
  /** The row whose More menu is open, and where the menu goes.  The row
   *  shows Share and More under the pointer; the downloads and the ways of
   *  putting a project away, used rarely, are in the menu. */
  const [more, setMore] = useState<{ id: string; at: Wanted | null } | null>(null);
  const moreButton = useRef<HTMLElement | null>(null);
  /** Which way in the sheet is open for, or none. */
  const [way, setWay] = useState<Way | null>(null);
  const mode: Way = way ?? "create";
  const openWay = (chosen: Way) => {
    setError(null);
    setWaysOpen(false);
    setBrowsing(false);
    setZipFile(null);
    setSource("");
    setNewName("");
    setWay(chosen);
  };
  const closeWay = () => {
    setWay(null);
    setBrowsing(false);
    setZipFile(null);
    setSource("");
    setNewName("");
    setError(null);
  };
  /** The problem report sheet, opened from the app bar. */
  const [reportOpen, setReportOpen] = useState(false);
  const [version, setVersion] = useState("");
  const [authInfo, setAuthInfo] = useState<CurrentUserInfo | null>(null);
  const [adminOpen, setAdminOpen] = useState(false);
  useEffect(() => {
    api.instance().then((self) => setVersion(self.version ?? "")).catch(() => undefined);
    api.auth().then((who) => {
      setAuthInfo({
        role: who.user?.role === "admin" ? "admin" : "member",
        name: who.displayName || who.user?.displayName || who.user?.email || "",
        email: who.user?.email || "",
        sessions: Array.isArray(who.sessions) ? who.sessions.length : undefined,
      });
    }).catch(() => undefined);
  }, []);
  const isLabAdmin = authInfo?.role === "admin";
  const visibleOtherWays = OTHER_WAYS;
  /** Import source (arXiv id, git URL, or selected .zip filename) and chosen zip file. */
  const [source, setSource] = useState("");
  const [zipFile, setZipFile] = useState<File | null>(null);
  const zipInput = useRef<HTMLInputElement | null>(null);
  const [newName, setNewName] = useState("");
  /** What to fill a new project with. The route listing these has always
   *  existed and nothing ever called it, so every project started as an
   *  article whether or not the writer was writing one. */
  const [templates, setTemplates] = useState<TemplateInfo[]>([]);
  const [guides, setGuides] = useState<GuideInfo[]>([]);
  const [template, setTemplate] = useState("basic");
  /** Whether the create sheet is showing the template browser in place
   *  of its form, which Change opens and a choice or Back closes. */
  const [browsing, setBrowsing] = useState(false);
  /** The package being installed for the chosen template, for the
   *  button's label while it runs. */
  const [installing, setInstalling] = useState<string | null>(null);
  const chosen = templates.find((t) => t.name === template);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [forgetting, setForgetting] = useState<string | null>(null);
  // Which list is showing: the projects, the archived ones, or the trash.
  // Archived is out of the way and kept; the trash is on the way out.
  // Opening a project from either makes it active again, which the
  // server does; "Delete" in the trash is what "Remove" was, the entry
  // forgotten and the files left where they are.
  const [view, setView] = useState<ProjectView>("active");
  // The row whose name is a field, and the name as typed so far.  The
  // name is the project's own, in its nexttex.toml; the folder keeps its
  // name whatever this one becomes.
  const [naming, setNaming] = useState<{ id: string; text: string } | null>(null);
  // Whether the folder picker is open over a moved folder's Find it.
  const [seeking, setSeeking] = useState(false);
  const [emptying, setEmptying] = useState(false);
  const counts = viewCounts(projects);
  // The project whose share sheet is open, from its row.  The routes open
  // a session on demand, so the project itself stays closed.
  const [sharing, setSharing] = useState<ProjectSummary | null>(null);
  // Saying where a folder went, keyed by the entry's old path.  The error
  // belongs to the row rather than to the screen: the shared message at the
  // bottom sits under the create form, where it reads as a create error.
  const [relocating, setRelocating] = useState<string | null>(null);
  const [movedTo, setMovedTo] = useState("");
  const [rowError, setRowError] = useState<string | null>(null);

  // Each time the New project sheet opens, since a package installed
  // for one project changes which templates need one.  The chooser is
  // hidden when there is only one template, so an install that has had
  // its templates trimmed to the article looks exactly as it did.
  useEffect(() => {
    if (way !== "create") return;
    api
      .templates()
      .then((answer) => {
        setTemplates(answer.templates);
        setGuides(answer.guides ?? []);
      })
      .catch(() => {
        setTemplates([]);
        setGuides([]);
      });
  }, [way]);
  // The strapline names whichever agent is configured, and says nothing
  // about one at all when the writer chose to work on their own.
  const provider = useStore((s) => s.agent?.provider);
  const agentReady = useStore((s) => s.agent?.ready);
  // Why the editor just closed on its own: the folder went away from
  // under it.  The row below says the folder is missing, as it does for
  // one that went while the server was down, but not that this is the
  // project the writer was in a moment ago.
  const lost = useStore((s) => s.lostFolder);
  const agentCopy =
    provider === "none"
      ? t(
          "新项目将从下方所选模板开始，打开即可写作。",
          "A new project starts from one of the documents below, ready to write in.",
        )
      : t(
          `新项目将从下方所选模板开始。之后可将期刊模板或投稿指南交给 ${agentName(provider)}，由其协助整理项目结构。`,
          `A new project starts from one of the documents below. Give ${agentName(provider)} your journal's template or handbook afterwards and it will shape the project around it.`,
        );

  const refresh = async () => {
    try {
      const result = await api.projects();
      setProjects(result.projects);
      setHome(result.home ?? "");
      setWatched(result.watched ?? []);
      // Cleared on success rather than on the way in, so a message does not
      // flicker off and straight back on. This screen holds its error as one
      // string written from five places, and only two of them ever cleared
      // it: a PDF that failed to typeset left its message sitting under the
      // create form until the page was reloaded, and if the writer switched
      // to the Join tab it sat under that instead, where it read as a join
      // error. The notice list in store.ts exists for exactly this, but the
      // region that draws it is mounted after the early return that shows
      // this screen, so it cannot be reached from here.
      setError(null);
      setListError(null);
      setLoaded(true);
    } catch (problem: any) {
      setError(problem.message);
    } finally {
      setBusy(null);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  // `/` reaches the search box from anywhere on the screen that is not
  // already a field, the way it does in a browser's own find and on most
  // sites with a list worth searching.  Not while a sheet is open: the
  // box is behind it then, and Escape is its key.
  useEffect(() => {
    if (way || reportOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable]")) return;
      event.preventDefault();
      filterBox.current?.focus();
      filterBox.current?.select();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [way, reportOpen]);
  // Filtered and then sorted, in `project-filter.ts`: the one list the
  // screen draws and the arrow keys walk.
  const shown = visibleProjects(projects, query, sort, view);
  /** Copy a project beside itself and open the copy, which is what the
   *  writer copying a folder by hand was doing it for. */
  const duplicate = async (project: ProjectSummary) => {
    try {
      const copy = await api.duplicateProject(project.id);
      onOpen(copy.id);
    } catch (problem: any) {
      set({ error: problem?.message ?? String(problem) });
    }
  };

  const setState = async (project: ProjectSummary, state: ProjectView) => {
    setListError(null);
    try {
      await api.setProjectState(project.id, state);
      await refresh();
    } catch (problem: any) {
      setListError(`${project.name}: ${problem.message}`);
    }
  };
  const forget = async (project: ProjectSummary) => {
    setForgetting(null);
    // No guard on the id: a registry entry has one whether or not its
    // folder is still there.  Caught, so a refusal is said rather than
    // swallowed.
    try {
      await api.forgetProject(project.id);
      forgetProject(project.id);
      await refresh();
    } catch (problem: any) {
      setListError(`${project.name}: ${problem.message}`);
    }
  };
  const emptyTrash = async () => {
    setEmptying(false);
    for (const project of projects) {
      if ((project.state ?? "active") !== "trashed") continue;
      try {
        await api.forgetProject(project.id);
        forgetProject(project.id);
      } catch (problem: any) {
        setListError(`${project.name}: ${problem.message}`);
      }
    }
    await refresh();
  };
  // A roving tabindex, the file tree's idiom: the list is one Tab stop and
  // the arrow keys move inside it. `focusId` remembers the row that had
  // focus; `tabStopFor` falls back to the first openable row when that
  // one is gone, which the filter does on every keystroke, so a stale
  // preference is ignored rather than leaving the list with no stop at
  // all (the lesson recorded over `tabStopFor`). The rows' own buttons
  // stay in the tab order, as the tree's do.
  const [focusId, setFocusId] = useState<string | null>(null);
  const order = view === "trashed"
    ? []
    : shown.filter((project) => !project.missing).map((p) => p.id);
  const tabStop = tabStopFor([focusId, order[0]], new Set(order));
  const moveFocus = (id: string) => {
    setFocusId(id);
    // Now, not on the next frame: the row is already drawn, and a second
    // arrow pressed before a deferred focus had landed was delivered to
    // the row that still had it, so two presses moved one row.
    document
      .querySelector<HTMLElement>(`[data-project-id="${CSS.escape(id)}"]`)
      ?.focus();
  };

  const add = async () => {
    if (busy === "add") return;
    const uploadingZip = mode === "add" || (mode === "create" && zipFile !== null);
    if (mode === "add" && !zipFile) {
      setError(t("请选择要上传的 .zip 压缩包。", "Choose a .zip file to upload."));
      return;
    }
    if (mode === "create" && !zipFile && !newName.trim()) {
      setError(t("请输入项目名称，或浏览选择一个 .zip 文件。", "Enter a project name, or browse a .zip file."));
      return;
    }
    if (mode === "bring" && !classify(source, zipFile)) {
      setError(t("请输入 arXiv 编号、Git 仓库链接，或选择一个 .zip 压缩包。", "Type an arXiv id or a git URL, or choose a zip."));
      return;
    }
    setError(null);
    setBusy("add");
    try {
      if (mode === "bring" || uploadingZip) {
        const arrived = await api.arrive(newName.trim(), zipFile ? "" : source.trim(), zipFile);
        setNewName("");
        setSource("");
        setZipFile(null);
        setWay(null);
        await refresh();
        if (arrived.id) onOpen(arrived.id);
        const left = arrived.skipped ?? [];
        if (left.length) {
          const named = left.slice(0, 6).join(", ") + (left.length > 6 ? t(` 等共 ${left.length} 项`, ` and ${left.length - 6} more`) : "");
          set({ error: t(`已跳过压缩包中的不安全或越界条目：${named}。`, `Left out of the archive because it would run or leave the folder: ${named}.`) });
        }
        return;
      }
      const project = await api.createProject("", newName.trim(), template);
      if (project.id) {
        try {
          await api.loadTemplate(project.id, template);
        } catch (problem: any) {
          setError(t(`项目已创建，但模板未能加载：${problem.message}`, `The project was made, but the template did not: ${problem.message}`));
        }
        const problem = await installNeeds(
          project.id, chosen?.missing ?? [],
          (packages) => setInstalling(
            !packages ? null
              : packages.length > 2 ? t(`${packages.length} 个宏包`, `${packages.length} packages`) : packages.join(t(" 和 ", " and ")),
          ),
        );
        if (problem) set({ error: t(`项目已创建，但${problem}`, `The project was made, but ${problem}`) });
      }
      setNewName("");
      setWay(null);
      await refresh();
      if (project.id) onOpen(project.id);
    } catch (problem: any) {
      setError(problem.message);
    } finally {
      setBusy(null);
    }
  };

  const saveName = async () => {
    if (!naming) return;
    const { id, text } = naming;
    setNaming(null);
    const project = projects.find((entry) => entry.id === id);
    const clean = text.split(/\s+/).filter(Boolean).join(" ");
    // An empty name is not kept, and an unchanged one is not written.
    if (!project || !clean || clean === project.name) return;
    setListError(null);
    try {
      await api.renameProject(id, clean);
      await refresh();
    } catch (problem: any) {
      setListError(problem.message);
    }
  };

  const relocate = async (project: ProjectSummary) => {
    const where = movedTo.trim();
    if (!where) return;
    setRowError(null);
    try {
      await api.relocateProject(project.id, where);
      setRelocating(null);
      setMovedTo("");
      await refresh();
    } catch (problem: any) {
      setRowError(problem.message);
    }
  };

  const takePdf = async (project: ProjectSummary) => {
    setBusy(project.id);
    setListError(null);
    try {
      // The PDF may need building first, so this is a fetch rather than a
      // plain link: a failed build should say why, not download an error.
      const response = await fetch(
        api.downloadUrl(project.id, { format: "pdf" }),
        { credentials: "same-origin" },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || t("该项目未能完成排版编译", "the project did not typeset"));
      }
      // Named after the document the server chose, the one it last had in
      // front, rather than after the project.
      const header = response.headers.get("content-disposition") ?? "";
      const named = /filename="?([^";]+)"?/.exec(header)?.[1];
      saveBlob(await response.blob(), named || `${project.name}.pdf`);
    } catch (problem: any) {
      setListError(`${project.name}: ${problem.message}`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div
      className="nx-projects h-full bg-surround"
      // Whether this is a phone is decided in shell pixels, the way the
      // editor decides its narrow layouts, so the interface size counts
      // (`layout.ts`, `BREAKPOINTS.phone`).  A media query would judge the
      // window and be wrong by the zoom.
      data-phone={phone ? "" : undefined}
    >
      {/* The app bar: the mark, the name and the version at the left; at
          the right the agent, and icon buttons for everything the foot
          used to hold, each naming itself on hover and by its label. The
          list is the screen; nothing else takes a column. */}
      <div className="nx-appbar" aria-label="TexBang">
        <h1 className="flex items-center gap-2">
          <Logo size={20} />
          <span className="t-ui font-semibold text-ink">TexBang</span>
          {version ? <span className="t-meta tnum text-ink-3">{version}</span> : null}
          <InstanceBadge />
        </h1>
        <span className="flex-1" />
        {authInfo && (authInfo.name || authInfo.email) ? (
          <UserMenu user={authInfo} />
        ) : null}
        {isLabAdmin ? (
          <Button
            variant="quiet"
            size="sm"
            data-testid="open-admin-sheet"
            onClick={() => setAdminOpen(true)}
          >
            {t("管理", "Admin")}
          </Button>
        ) : null}
        {onChangeAgent ? (
          <Pressable
            type="button"
            className="nx-appbar-agent"
            aria-label={
              provider === "none"
                ? t("配置写作助手", "Set up a writing agent")
                : t(`当前写作助手：${agentName(provider)}，点击更改`, `Writing agent: ${agentName(provider)}. Change it.`)
            }
            title={
              provider === "none"
                ? t("配置写作助手", "Set up a writing agent")
                : t(`正在使用 ${agentName(provider)} 写作，点击更改`, `Writing with ${agentName(provider)}. Change it.`)
            }
            data-testid="set-up-agent"
            onClick={onChangeAgent}
          >
            <SparkIcon size={14} />
            {provider === "none" ? t("未启用助手", "No agent") : agentReady === false ? t("未配置", "Not set up") : agentName(provider)}
            <ChevronDownIcon size={11} />
          </Pressable>
        ) : null}
        <IconButton
          label={t("反馈问题", "Report a problem")}
          data-testid="report-problem"
          on={reportOpen}
          onClick={() => setReportOpen((open) => !open)}
        >
          <ReportIcon size={18} />
        </IconButton>
        <IconButton
          ref={helpButton}
          label={t("关于此页面", "About this screen")}
          aria-haspopup="dialog"
          aria-expanded={guide}
          on={guide}
          data-testid="about-screen"
          onClick={() => setGuide((open) => !open)}
        >
          <HelpIcon size={18} />
        </IconButton>
        {guide ? (
          <Suspense fallback={null}>
            <ScreenGuide anchor={helpButton} onClose={() => setGuide(false)} />
          </Suspense>
        ) : null}
        <Settings onChangeAgent={onChangeAgent} />
        <TopRightControls />
      </div>

      <main className="nx-projects-main" aria-label={t("项目列表", "Projects")}>
        {loaded ? (
          <div className="nx-projects-head" data-view={view}>
            <h2 className="t-display text-ink">{t("项目", "Projects")}</h2>
            <span className="flex-1" />
            <form
              role="search"
              autoComplete="off"
              className="nx-projects-find-form"
              onSubmit={(event) => event.preventDefault()}
            >
              <Field
                ref={filterBox}
                type="search"
                id="nx-project-search"
                name="texbang-project-search"
                autoComplete="off"
                autoCorrect="off"
                autoCapitalize="off"
                spellCheck={false}
                inputMode="search"
                enterKeyHint="search"
                data-lpignore="true"
                data-1p-ignore="true"
                data-bwignore="true"
                data-form-type="search"
                frameClassName="nx-projects-find"
                leading={<SearchIcon size={16} />}
                trailing={<Kbd>/</Kbd>}
                value={query}
                placeholder={t("搜索项目", "Find a project")}
                aria-label={t("搜索项目", "Find a project")}
                data-testid="project-filter"
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    if (query) setQuery("");
                    else event.currentTarget.blur();
                  }
                  if (event.key === "Enter") {
                    const first = shown[0];
                    if (first && !first.missing) onOpen(first.id);
                  }
                  if (event.key === "ArrowDown" && order[0]) {
                    event.preventDefault();
                    moveFocus(order[0]);
                  }
                }}
              />
            </form>
            {view === "active" ? (
            <Button
              variant="pen"
              size="md"
              icon={<PlusIcon />}
              data-testid="new-project"
              onClick={() => openWay("create")}
            >
              {t("新建项目", "New project")}
            </Button>
            ) : null}
            {view === "active" ? (
            <div className="relative">
              <Button
                ref={waysButton}
                variant="quiet"
                size="md"
                aria-haspopup={phone ? "dialog" : "menu"}
                aria-expanded={waysOpen}
                data-on={waysOpen || undefined}
                data-testid="ways-open"
                onClick={() => setWaysOpen((open) => !open)}
              >
                {t("其他方式", "Other ways in")} <ChevronDownIcon size={12} />
              </Button>
              {waysOpen && !phone ? (
                <Menu
                  open
                  wanted={waysAt}
                  anchor={waysButton}
                  label={t("其他方式", "Other ways in")}
                  testid="ways-menu"
                  width={280}
                  onClose={() => setWaysOpen(false)}
                >
                  {visibleOtherWays.map((item) => (
                    <MenuItem key={item.key} note={t(item.noteZh, item.noteEn)} onClick={() => openWay(item.key)}>
                      {t(item.labelZh, item.labelEn)}
                    </MenuItem>
                  ))}
                </Menu>
              ) : null}
            </div>
            ) : null}
            {canClose ? (
              <Button variant="quiet" size="md" onClick={onClose} data-testid="back-to-project">
                <ChevronLeftIcon size={12} />
                {backName ? t(`返回「${backName}」`, `Back to ${backName}`) : t("返回", "Back")}
              </Button>
            ) : null}
          </div>
        ) : null}
        {waysOpen && phone ? (
          <Sheet open onClose={() => setWaysOpen(false)} label={t("其他方式", "Other ways in")} testid="ways-menu" width={420} list>
            {OTHER_WAYS.map((item) => (
              <MenuItem key={item.key} role="none" note={t(item.noteZh, item.noteEn)} onClick={() => openWay(item.key)}>
                {t(item.labelZh, item.labelEn)}
              </MenuItem>
            ))}
          </Sheet>
        ) : null}
        <div className="nx-projects-list" data-testid="project-list">
          {loaded ? (
            <div className="nx-projects-line">
              <Segmented
                label={t("项目分类", "Which projects")}
                testid="project-views"
                value={view}
                options={(["active", "archived", "trashed"] as const).map((key) => ({
                  value: key,
                  testid: key === "active" ? "view-active" : key === "archived" ? "view-archived" : "view-trash",
                  label: (
                    <>
                      {key === "active" ? t("进行中", "Projects") : key === "archived" ? t("已归档", "Archived") : t("回收站", "Trash")}
                      <span className="nx-segment-count t-micro">{counts[key]}</span>
                    </>
                  ),
                }))}
                onChange={(key) => setView(key)}
              />
              <span className="flex-1" />
              {counts[view] ? (
              <Segmented
                size="sm"
                label={t("排序方式", "Sort projects")}
                testid="project-sort"
                value={sort}
                options={[
                  { value: "recent", label: t("最近打开", "Last opened"), testid: "sort-recent" },
                  { value: "name", label: t("按名称", "Name"), testid: "sort-name" },
                ]}
                onChange={(key) => chooseSort(sortKeyFrom(key))}
              />
              ) : null}
            </div>
          ) : null}
          {lost ? (
            <div role="status" data-testid="folder-lost" className="nx-confirm !mt-0 mb-3 flex items-start gap-3">
              <div className="t-ui min-w-0 flex-1 text-ink">
                {lost.name
                  ? t(`项目「${lost.name}」的磁盘文件夹已不存在，现已自动关闭。`, `The folder for ${lost.name} is gone from this disk, so it was closed.`)
                  : t("该项目的磁盘文件夹已不存在，现已自动关闭。", "The folder for that project is gone from this disk, so it was closed.")}
                {lost.shared
                  ? t(" 协作者的副本不受影响，未被删除。", " Your collaborators still have their copies; nothing was deleted for them.")
                  : ""}{" "}
                {t("若您移动了文件夹，可在下方项目行中重新定位。", "If you moved it, point TexBang at where it is now from its row below.")}
              </div>
              <Button variant="quiet" onClick={() => set({ lostFolder: null })}>
                {t("知道了", "Dismiss")}
              </Button>
            </div>
          ) : null}
          {listError ? (
            <p className="t-meta mb-2 text-error" data-testid="list-error">{listError}</p>
          ) : null}
          {loaded && view !== "active" && !counts[view] ? (
            <Empty data-testid="view-empty">
              {view === "archived" ? t("暂无已归档的项目。", "Nothing is archived.") : t("回收站为空。", "The trash is empty.")}
            </Empty>
          ) : null}
          {loaded && view === "active" && !counts.active ? (
            <Empty
              action={
                <Button variant="pen" onClick={() => openWay("create")}>
                  {t("新建项目", "New project")}
                </Button>
              }
            >
              {projects.length
                ? t("当前列表为空，其余项目位于「已归档」或「回收站」中。", "Nothing here at the moment; the rest is archived or in the trash.")
                : t("还没有项目。点击新建项目、上传压缩包或导入外部仓库开始写作。", "Nothing here yet. Start something, open a folder that already holds a document, or join a project somebody shared.")}
            </Empty>
          ) : null}
          {loaded && !projects.length ? (
            <p className="t-ui hidden text-ink-2" data-testid="no-projects">{t("暂无项目。", "Nothing here yet.")}</p>
          ) : null}
          {query.trim() && counts[view] && !shown.length ? (
            <div className="t-meta px-4 py-3 text-ink-3" data-testid="no-match">
              {t(`没有匹配「${query.trim()}」的项目`, `Nothing matches “${query.trim()}”`)}
            </div>
          ) : null}
          {shown.map((project) => (
            <div
              key={project.path}
              data-testid="project-row"
              data-project-id={project.id}
              role={!project.missing && view !== "trashed" ? "button" : undefined}
              tabIndex={
                !project.missing && view !== "trashed"
                  ? tabStop === project.id
                    ? 0
                    : -1
                  : undefined
              }
              onFocus={(event) => {
                if (event.target === event.currentTarget) setFocusId(project.id);
              }}
              className={`nx-project-row nx-project-card group ${
                !project.missing && view !== "trashed" ? "cursor-pointer" : ""
              }`}
              onClick={(event) => {
                if (view === "trashed") return;
                if ((event.target as HTMLElement).closest("button, input")) return;
                if (!project.missing) onOpen(project.id);
              }}
              onContextMenu={(event) => {
                if (!claimsRightClick(event)) return;
                if ((event.target as HTMLElement).closest("button, input, textarea, a")) return;
                event.preventDefault();
                const button = event.currentTarget.querySelector<HTMLElement>('[data-testid="row-more"]');
                moreButton.current = button;
                setMore({ id: project.id, at: atPointer(event, button ?? event.currentTarget, 220) });
              }}
              onKeyDown={(event) => {
                if (event.target !== event.currentTarget) return;
                const next = rowAfterKey(order, project.id, event.key);
                if (next) {
                  event.preventDefault();
                  moveFocus(next);
                  return;
                }
                if (event.key !== "Enter" && event.key !== " ") return;
                event.preventDefault();
                if (!project.missing && view !== "trashed") onOpen(project.id);
              }}
            >
              <div className="nx-project-name">
                {naming?.id === project.id ? (
                  <Field
                    autoFocus
                    frameClassName="nx-project-name-field"
                    aria-label={t("项目名称", "The project's name")}
                    data-testid="project-rename"
                    value={naming.text}
                    maxLength={80}
                    onFocus={(event) => event.currentTarget.select()}
                    onChange={(event) => setNaming({ id: project.id, text: event.target.value })}
                    onBlur={() => void saveName()}
                    onClick={(event) => event.stopPropagation()}
                    onKeyDown={(event) => {
                      event.stopPropagation();
                      if (event.key === "Enter") (event.target as HTMLInputElement).blur();
                      if (event.key === "Escape") setNaming(null);
                    }}
                  />
                ) : (
                  <span
                    data-testid="project-name"
                    className={`min-w-0 truncate ${project.missing ? "text-ink-3" : "text-ink"}`}
                  >
                    {project.name}
                  </span>
                )}
                {rowMarks({ ...project, open: watched.includes(project.id) && project.id !== current }).map((mark) => (
                  <span key={mark} className="nx-project-mark">
                    {mark === "shared" || mark === "已共享" ? <ShareIcon size={12} /> : null}
                    {mark}
                  </span>
                ))}
              </div>
              <div className="nx-project-where" title={projectLocation(project)}>
                {project.missing ? (
                  <span className="text-warn">
                    {t("该文件夹已不存在。", "This folder is no longer there.")}{" "}
                    {isLabAdmin && relocating !== project.path ? (
                      <Pressable
                        type="button"
                        className="text-ink-2 hover:text-ink"
                        data-testid="find-project"
                        onClick={() => {
                          setRowError(null);
                          setMovedTo("");
                          setSeeking(false);
                          setRelocating(project.path);
                        }}
                      >
                        {t("重新定位", "Find it")}
                      </Pressable>
                    ) : null}
                  </span>
                ) : (
                  projectLocation(project, home)
                )}
                {view !== "active" ? (
                  <span className="nx-project-stamp" data-testid="row-state">
                    {" "}· {stateWords(project.state, project.stateAt)}
                  </span>
                ) : null}
              </div>
              {relocating === project.path ? (
                <div className="nx-project-form">
                  <div className="flex gap-2">
                    <Field
                      autoFocus
                      frameClassName="min-w-0 flex-1"
                      value={movedTo}
                      placeholder={t("当前路径，例如 ~/Papers/thesis", "Where is it now? e.g. ~/Papers/thesis")}
                      className="nx-field-mono"
                      data-testid="relocate-path"
                      onChange={(event) => setMovedTo(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") relocate(project);
                        if (event.key === "Escape") setRelocating(null);
                      }}
                      trailing={
                        <Button
                          variant="quiet"
                          size="inline"
                          aria-haspopup="dialog"
                          aria-expanded={seeking}
                          data-testid="relocate-browse"
                          onClick={() => setSeeking((open) => !open)}
                        >
                          {t("浏览…", "Browse…")}
                        </Button>
                      }
                    />
                    <Button
                      variant="ghost"
                      size="md"
                      data-testid="confirm-relocate"
                      onClick={() => relocate(project)}
                    >
                      {t("使用此文件夹", "Use this folder")}
                    </Button>
                    <Button variant="quiet" size="md" onClick={() => setRelocating(null)}>
                      {t("取消", "Cancel")}
                    </Button>
                  </div>
                  {rowError ? <p className="t-meta mt-1 text-error">{rowError}</p> : null}
                  {seeking ? (
                    <Suspense fallback={null}>
                      <FolderPicker
                        mode="add"
                        name=""
                        typed={movedTo || project.path}
                        onPick={(path) => {
                          setMovedTo(path);
                          setSeeking(false);
                        }}
                        onClose={() => setSeeking(false)}
                      />
                    </Suspense>
                  ) : null}
                </div>
              ) : null}
              {forgetting === project.path ? (
                <div className="nx-project-tail flex items-center gap-2" data-testid="row-actions">
                  <span className="t-meta text-ink-2">
                    {t("从 TexBang 中移除？磁盘上的文件会保留原位。", "Delete from TexBang? The files stay where they are.")}
                  </span>
                  <Button
                    size="inline"
                    className="!text-error"
                    data-testid="confirm-delete"
                    onClick={() => forget(project)}
                  >
                    {t("删除", "Delete")}
                  </Button>
                  <Button size="inline" onClick={() => setForgetting(null)}>
                    {t("保留", "Keep")}
                  </Button>
                </div>
              ) : (
              <div className="nx-row-tail nx-project-tail">
                <span className="nx-row-when t-meta tnum text-ink-3" data-testid="row-opened">
                  {view === "active"
                    ? openedWords(project.lastOpened)
                    : stateWords(project.state, project.stateAt)}
                </span>
                <div
                  className="nx-row-actions flex items-center gap-0.5"
                  data-testid="row-actions"
                  data-always={
                    project.missing || busy === project.id || more?.id === project.id ? "" : undefined
                  }
                >
                  {view === "archived" ? (
                    <Button
                      size="inline"
                      disabled={project.missing}
                      data-testid="row-open"
                      onClick={() => onOpen(project.id)}
                    >
                      {t("打开", "Open")}
                    </Button>
                  ) : null}
                  {view === "active" && busy === project.id ? (
                    <span className="t-meta px-1.5 text-ink-3" data-testid="row-typesetting">
                      {t("正在排版", "Typesetting")}
                    </span>
                  ) : null}
                  {view === "active" ? (
                    <Button
                      size="inline"
                      disabled={project.missing}
                      data-testid="row-share"
                      onClick={() => setSharing(project)}
                    >
                      {t("共享", "Share")}
                    </Button>
                  ) : null}
                  {view === "active" ? (
                    <IconButton
                      label={t("更多操作", "More")}
                      title={t("下载、归档或移至回收站", "Download, archive or put in the trash")}
                      data-testid="row-more"
                      aria-haspopup="menu"
                      aria-expanded={more?.id === project.id}
                      on={more?.id === project.id}
                      onClick={(event) => {
                        if (more?.id === project.id) {
                          setMore(null);
                          return;
                        }
                        moreButton.current = event.currentTarget;
                        setMore({ id: project.id, at: under(event.currentTarget, 220, "right") });
                      }}
                    >
                      <MoreIcon size={16} />
                    </IconButton>
                  ) : (
                    <Button
                      size="inline"
                      data-testid="row-restore"
                      onClick={() => setState(project, "active")}
                    >
                      {t("还原", "Restore")}
                    </Button>
                  )}
                  {view === "archived" ? (
                    <Button
                      size="inline"
                      data-testid="row-trash"
                      onClick={() => setState(project, "trashed")}
                    >
                      {t("移入回收站", "Trash")}
                    </Button>
                  ) : view === "trashed" ? (
                    <Button
                      size="inline"
                      className="!text-error"
                      data-testid="row-delete"
                      onClick={() => setForgetting(project.path)}
                    >
                      {t("删除", "Delete")}
                    </Button>
                  ) : null}
                </div>
              </div>
              )}
            </div>
          ))}
          {loaded && view === "trashed" && counts.trashed ? (
            <div className="nx-projects-under" data-testid="projects-under">
              {emptying ? (
                <span className="inline-flex items-center gap-2">
                  <span className="text-ink-2">
                    {counts.trashed === 1
                      ? t("从 TexBang 移除这 1 个项目？磁盘上的文件会保留原位。", "Delete this project from TexBang? The files stay where they are.")
                      : t(`从 TexBang 移除这 ${counts.trashed} 个项目？磁盘上的文件会保留原位。`, `Delete these ${counts.trashed} projects from TexBang? The files stay where they are.`)}
                  </span>
                  <Button size="inline" className="!text-error" data-testid="confirm-empty-trash" onClick={emptyTrash}>
                    {t("删除", "Delete")}
                  </Button>
                  <Button size="inline" onClick={() => setEmptying(false)}>
                    {t("保留", "Keep")}
                  </Button>
                </span>
              ) : (
                <Pressable type="button" className="nx-projects-link" data-testid="empty-trash" onClick={() => setEmptying(true)}>
                  {t("清空回收站", "Empty the trash")}
                </Pressable>
              )}
            </div>
          ) : null}
        </div>
      </main>

      {way === "ssh" ? (
        <SshProjectPicker onClose={closeWay} onOpen={async (id) => {
          await onOpen(id);
          closeWay();
        }} />
      ) : way ? (
        <Sheet open onClose={closeWay} label={t(WAY_TITLES[way].zh, WAY_TITLES[way].en)} testid="way-form" width={520}>
          {way === "create" && browsing ? (
            <>
              <Heading level={2} display>{t("选择起始模板", "Start from")}</Heading>
              <Suspense fallback={null}>
              <TemplateBrowser
                templates={templates}
                guides={guides}
                chosen={template}
                onChoose={(name) => {
                  setTemplate(name);
                  setBrowsing(false);
                }}
                onBack={() => setBrowsing(false)}
              />
              </Suspense>
              <div className="nx-sheet-foot">
                <Button variant="quiet" className="mr-auto" data-testid="template-back" onClick={() => setBrowsing(false)}>
                  {t("返回", "Back")}
                </Button>
              </div>
            </>
          ) : (
          <>
          <Heading level={2} display>{t(WAY_TITLES[way].zh, WAY_TITLES[way].en)}</Heading>
          <p className="t-meta mt-1 text-ink-2">
            {way === "create"
              ? agentCopy
              : way === "add"
              ? t(
                  "上传本地 .zip 压缩包。TexBang 会将其解压为新的服务端托管项目，自动跳过编译产物与不安全条目。",
                  "Upload a .zip archive from your computer. TexBang unpacks it into a new server-managed project; build files and unsafe entries are skipped.",
                )
              : t(
                  "上传本地 .zip 压缩包，或通过 arXiv 编号、Git 仓库链接导入为新的服务端托管项目。",
                  "Upload a .zip archive from your computer, or import an arXiv id or git URL into a new server-managed project.",
                )}
          </p>
          <input
            ref={zipInput}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            data-testid="bring-zip"
            onChange={(event) => {
              const pickedFile = event.target.files?.[0] ?? null;
              setZipFile(pickedFile);
              if (pickedFile) {
                if (way === "bring") setSource(pickedFile.name);
                if (!newName.trim()) setNewName(pickedFile.name.replace(/\.zip$/i, ""));
              }
              event.target.value = "";
            }}
          />
          {way === "create" ? (
            <>
              <div className="nx-sheet-label">{t("项目名称", "Name")}</div>
              <Field
                autoFocus
                frameClassName="w-full"
                value={newName}
                placeholder={t("为新项目取个名字", "What is it called?")}
                onChange={(event) => setNewName(event.target.value)}
                onKeyDown={(event) => event.key === "Enter" && add()}
              />
              <div className="nx-sheet-label">{t("上传压缩包（可选）", "Upload a zip (optional)")}</div>
              <Field
                readOnly
                frameClassName="min-w-0 w-full"
                value={zipFile ? zipFile.name : ""}
                placeholder={t("留空将使用模板，或点击浏览选择 .zip", "Leave blank for a template, or browse a .zip")}
                className="nx-field-mono"
                onClick={() => zipInput.current?.click()}
                trailing={
                  <span className="flex items-center gap-1">
                    {zipFile ? (
                      <Button
                        variant="quiet"
                        size="inline"
                        data-testid="clear-zip"
                        onClick={(event) => {
                          event.stopPropagation();
                          setZipFile(null);
                        }}
                      >
                        {t("清除", "Clear")}
                      </Button>
                    ) : null}
                    <Button
                      variant="quiet"
                      size="inline"
                      data-testid="browse-folder"
                      onClick={(event) => {
                        event.stopPropagation();
                        zipInput.current?.click();
                      }}
                    >
                      {t("浏览…", "Browse…")}
                    </Button>
                  </span>
                }
              />
            </>
          ) : null}
          {way === "add" ? (
            <>
              <div className="nx-sheet-label">{t("压缩包文件", "Zip archive")}</div>
              <Field
                readOnly
                autoFocus
                frameClassName="min-w-0 w-full"
                value={zipFile ? zipFile.name : ""}
                placeholder={t("从本机选择一个 .zip 压缩包", "Choose a .zip archive from your computer")}
                className="nx-field-mono"
                onClick={() => zipInput.current?.click()}
                trailing={
                  <span className="flex items-center gap-1">
                    {zipFile ? (
                      <Button
                        variant="quiet"
                        size="inline"
                        data-testid="clear-zip"
                        onClick={(event) => {
                          event.stopPropagation();
                          setZipFile(null);
                        }}
                      >
                        {t("清除", "Clear")}
                      </Button>
                    ) : null}
                    <Button
                      variant="quiet"
                      size="inline"
                      data-testid="browse-folder"
                      onClick={(event) => {
                        event.stopPropagation();
                        zipInput.current?.click();
                      }}
                    >
                      {t("浏览…", "Browse…")}
                    </Button>
                  </span>
                }
              />
              <div className="nx-sheet-label">{t("项目名称（可选）", "Project name (optional)")}</div>
              <Field
                frameClassName="w-full"
                value={newName}
                placeholder={t("默认使用压缩包文件名", "Defaults to the zip file name")}
                onChange={(event) => setNewName(event.target.value)}
                onKeyDown={(event) => event.key === "Enter" && add()}
              />
            </>
          ) : null}
          {way === "bring" ? (
            <>
              <div className="nx-sheet-label">{t("导入来源", "What to bring")}</div>
              <Field
                autoFocus
                frameClassName="min-w-0 w-full"
                value={source}
                placeholder={t("2301.01234、https://github.com/you/paper 或浏览 .zip", "2301.01234, https://github.com/you/paper, or browse a .zip")}
                aria-label={t("arXiv 编号、Git 仓库链接或通过浏览选择的压缩包", "An arXiv id, a git URL, or a zip chosen with Browse")}
                data-testid="bring-source"
                className="nx-field-mono"
                onChange={(event) => {
                  setSource(event.target.value);
                  if (zipFile) setZipFile(null);
                }}
                onKeyDown={(event) => event.key === "Enter" && add()}
                trailing={
                  <Button
                    variant="quiet"
                    size="inline"
                    data-testid="browse-folder"
                    onClick={() => zipInput.current?.click()}
                  >
                    {t("浏览…", "Browse…")}
                  </Button>
                }
              />
              <div className="nx-sheet-label">{t("项目名称（可选）", "Project name (optional)")}</div>
              <Field
                frameClassName="w-full"
                value={newName}
                placeholder={t("默认使用压缩包、arXiv 编号或仓库名", "Defaults to the archive, arXiv id, or repo name")}
                onChange={(event) => setNewName(event.target.value)}
                onKeyDown={(event) => event.key === "Enter" && add()}
              />
            </>
          ) : null}
          {way === "create" && !zipFile && templates.length > 1 ? (
            <>
              <div className="nx-sheet-label">{t("起始模板", "Start from")}</div>
              <div className="nx-template-chosen" data-testid="template-chosen">
                <span className="nx-template-text">
                  <span className="nx-template-title">{chosen?.title ?? template}</span>
                  <span className="nx-template-line text-small">
                    {chosen ? chosen.venue || chosen.summary : ""}
                  </span>
                </span>
                <Button variant="ghost" data-testid="template-change" onClick={() => setBrowsing(true)}>
                  {t("更换", "Change")}
                </Button>
              </div>
              {chosen?.missing?.length ? (
                <p className="nx-template-hint t-meta" data-testid="template-needs">
                  {t(
                    `当前 TeX 环境尚未安装 ${chosen.missing.join(", ")}，创建项目时将自动安装。`,
                    `This TeX does not have ${chosen.missing.join(", ")} yet. TexBang installs ${chosen.missing.length === 1 ? "it" : "them"} when the project is made.`,
                  )}
                </p>
              ) : null}
            </>
          ) : null}
          {error ? <p className="t-meta mt-3 text-error">{error}</p> : null}
          <div className="nx-sheet-foot">
            <Button variant="quiet" onClick={closeWay}>{t("取消", "Cancel")}</Button>
            <Button variant="pen" onClick={add} disabled={busy === "add"}>
              {busy === "add" && (way === "add" || zipFile)
                ? t("正在上传…", "Uploading…")
                : busy === "add" && way === "bring"
                ? t("正在导入…", "Bringing…")
                : installing
                ? t(`正在安装 ${installing}…`, `Installing ${installing}…`)
                : way === "add" || (way === "create" && zipFile)
                ? t("上传压缩包", "Upload zip")
                : way === "create"
                ? createLabel(chosen)
                : t("开始导入", "Bring it")}
            </Button>
          </div>
          </>
          )}
        </Sheet>
      ) : null}
      {(() => {
        const project = more ? projects.find((entry) => entry.id === more.id) : undefined;
        if (!more || !project) return null;
        const act = (fn: () => void) => () => {
          setMore(null);
          fn();
        };
        return (
          <Menu
            open
            wanted={more.at}
            anchor={moreButton}
            label={t(`${project.name} 的更多操作`, `More for ${project.name}`)}
            testid="row-menu"
            width={220}
            onClose={() => setMore(null)}
          >
            {view !== "trashed" && !project.missing ? (
              <>
                <MenuItem
                  data-testid="row-rename"
                  onClick={act(() => setNaming({ id: project.id, text: project.name }))}
                >
                  {t("重命名", "Rename")}
                </MenuItem>
                <MenuDivider />
              </>
            ) : null}
            {view === "active" ? (
              <>
              {!project.missing ? (
                <>
                  <MenuItem
                    data-testid="row-zip"
                    onClick={act(() => void downloadZip(project.id, `${project.name}.zip`))}
                  >
                    {t("下载为 zip 压缩包", "Download as a zip")}
                  </MenuItem>
                  <MenuItem
                    data-testid="row-pdf"
                    disabled={busy === project.id}
                    onClick={act(() => void takePdf(project))}
                  >
                    {t("下载 PDF", "Download the PDF")}
                  </MenuItem>
                  <MenuItem data-testid="row-duplicate" onClick={act(() => void duplicate(project))}>
                    {t("创建副本", "Duplicate")}
                  </MenuItem>
                </>
              ) : null}
              <MenuDivider />
              <MenuItem data-testid="row-archive" onClick={act(() => void setState(project, "archived"))}>
                {t("归档", "Archive")}
              </MenuItem>
              <MenuItem danger data-testid="row-trash" onClick={act(() => void setState(project, "trashed"))}>
                {t("移至回收站", "Move to the trash")}
              </MenuItem>
              </>
            ) : view === "archived" ? (
              <>
                <MenuItem disabled={project.missing} onClick={act(() => onOpen(project.id))}>
                  {t("打开", "Open")}
                </MenuItem>
                <MenuItem onClick={act(() => void setState(project, "active"))}>{t("还原", "Restore")}</MenuItem>
                <MenuDivider />
                <MenuItem danger onClick={act(() => void setState(project, "trashed"))}>
                  {t("移至回收站", "Move to the trash")}
                </MenuItem>
              </>
            ) : (
              <>
                <MenuItem onClick={act(() => void setState(project, "active"))}>{t("还原", "Restore")}</MenuItem>
                <MenuDivider />
                <MenuItem danger onClick={act(() => setForgetting(project.path))}>
                  {t("永久移除…", "Delete…")}
                </MenuItem>
              </>
            )}
          </Menu>
        );
      })()}
      {/* Share from a row: the same sheet the workspace uses, over the list.
          The list is read again when it closes, so the row's mark says
          "shared" the moment it is. */}
      {sharing ? (
        <Suspense fallback={null}>
          <LabShareSheet
            projectId={sharing.id}
            name={sharing.name}
            onClose={() => {
              setSharing(null);
              void refresh();
            }}
            onLeft={() => void refresh()}
          />
        </Suspense>
      ) : null}
      {adminOpen ? (
        <Suspense fallback={null}>
          <AdminSheet onClose={() => setAdminOpen(false)} />
        </Suspense>
      ) : null}
      {reportOpen ? (
        <Suspense fallback={null}>
          <ReportSheet onClose={() => setReportOpen(false)} />
        </Suspense>
      ) : null}
    </div>
  );
}
