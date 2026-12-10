import { useEffect, useMemo, useState } from "react";
import { orderRows, rowKey } from "./diagnostic-rows";
import { statusFor } from "./status-dot";
import { Button } from "../ui/Button";
import { UpdateIcon } from "../ui/icons";
import { get, set, useStore } from "../store";
import api from "../api";
import { usePick } from "../i18n";
import { Pressable, Select } from "../ui/controls";
import { hiddenBy, hideWarning, showWarnings } from "../hidden-warnings";

/** The Build drawer's body: the build's state, what to fix, and the way
 *  to build again.
 *
 *  It was a tray under the source pane with its own resize handle and a
 *  header bar that closed it, reached from the strip's count.  The writer
 *  asked for it on the bar: "make the compiler/warnings a drawer in the
 *  launcher too. put the compile/rebuild button in there too. as a
 *  shortcut, double clicking the compiler drawer icon should rebuild."
 *  So it is the drawer under the bar's Build button, as the direction page
 *  draws it: the state as the strip words it, the document choice when
 *  there is one, Start here, the rows, the raw log as one quiet line, and
 *  a foot with Rebuild and Rebuild everything.  The strip's count still
 *  opens it, and F8 shows it on the way to a row.
 */

/** The button that used to be a sentence: "run tlmgr install <name>".
 *
 *  Opened with the row, it asks the server which package provides the
 *  file, so the button can name it before anything is pressed; a file no
 *  package provides, or a TeX with no package manager, leaves the row as
 *  it was, with the sentence.  Two presses to install, the pip card's
 *  shape, because the install downloads from a mirror and unpacks what it
 *  downloads.  A failure shows the manager's own words under the row: a
 *  TinyTeX behind its mirror says "remote repository is newer than local",
 *  and that sentence is the whole of the fix.
 */
function InstallPackage({ file }: { file: string }) {
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const [found, setFound] = useState<{ package: string; manager: string } | null>(null);
  const [installing, setInstalling] = useState<"" | "asked" | "running" | "done">("");
  const [said, setSaid] = useState("");
  /** Another project's package, while this one waits for it (Q-020). */
  const [behind, setBehind] = useState("");

  useEffect(() => {
    let live = true;
    setFound(null);
    setInstalling("");
    setSaid("");
    if (!projectId) return;
    api.texPackage(projectId, file)
      .then((answer) => live && setFound(answer))
      // A failed question shows nothing rather than claim no manager.
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [projectId, file]);

  if (!projectId || !found) return null;
  if (!found.manager) {
    // The explanation above promises a button, so its absence is said.
    return (
      <p className="t-meta mt-2 text-ink-3" data-testid="tex-install-unmanaged">
        {t(
          `当前编译所用的 TeX 旁未找到包管理器，请按上述方式手动安装 ${file}。`,
          `No package manager was found beside the TeX your builds use, so install ${file} by hand as above.`,
        )}
      </p>
    );
  }
  if (!found.package) {
    return (
      <p className="t-meta mt-2 text-ink-3" data-testid="tex-install-none">
        {t(
          `镜像源中未找到提供 ${file} 的宏包，请检查拼写。`,
          `No package on the mirror provides ${file}; check the spelling.`,
        )}
      </p>
    );
  }
  const pkg = found.package;

  const install = async () => {
    if (installing !== "asked") {
      setInstalling("asked");
      return;
    }
    setInstalling("running");
    // TeX's packages are installed one at a time for the whole computer, so
    // this may queue behind another project's; asked while it waits, so the
    // button can say why nothing is happening.
    const asking = window.setInterval(() => {
      api.texInstalling()
        .then((now) => setBehind(now.package && now.package !== pkg ? now.package : ""))
        .catch(() => undefined);
    }, 1000);
    try {
      const answer = await api.texInstall(projectId, pkg);
      if (answer.ok) {
        setInstalling("done");
      } else {
        setSaid(answer.err || t(`无法安装 ${pkg}。`, `${pkg} could not be installed.`));
        setInstalling("");
      }
    } catch (problem: any) {
      setSaid(problem?.message ?? String(problem));
      setInstalling("");
    } finally {
      window.clearInterval(asking);
      setBehind("");
    }
  };

  return (
    <div className="mt-2 flex flex-wrap items-center gap-3">
      {installing === "done" ? (
        <span className="t-meta text-ink-2" data-testid="tex-install-done">
          {t(`${pkg} 已安装，正在重新编译。`, `${pkg} is installed; building again.`)}
        </span>
      ) : (
        <Button
          variant="ghost"
          size="inline"
          data-testid="tex-install"
          disabled={installing === "running"}
          onClick={(event) => {
            event.stopPropagation();
            void install();
          }}
        >
          {installing === "running"
            ? behind
              ? t(`等待安装 ${pkg}`, `Waiting to install ${pkg}`)
              : t(`正在安装 ${pkg}`, `Installing ${pkg}`)
            : installing === "asked"
              ? t(`确认安装 ${pkg}`, `Yes, install ${pkg}`)
              : t(`安装 ${pkg}`, `Install ${pkg}`)}
        </Button>
      )}
      {installing === "asked" ? (
        <span className="t-meta text-ink-2">
          {t(
            `使用 tlmgr 从 CTAN 镜像源下载 ${pkg}，随后重新编译。`,
            `Downloads ${pkg} from a CTAN mirror with tlmgr, then builds again.`,
          )}
        </span>
      ) : null}
      {installing === "running" && behind ? (
        <span className="t-meta w-full text-ink-3" data-testid="tex-install-waiting">
          {t(
            "本机上的另一个项目正在安装宏包，完成后将自动开始此项安装。",
            "Another project on this computer is installing a package. This one starts when that finishes.",
          )}
        </span>
      ) : null}
      {said ? (
        <pre
          className="t-code-sm max-h-18 w-full overflow-auto whitespace-pre-wrap text-error"
          data-testid="tex-install-error"
        >
          {said}
        </pre>
      ) : null}
    </div>
  );
}

export default function Diagnostics({
  onJump,
  onFix,
  onRebuild,
}: {
  onJump: (file: string, line: number) => void;
  /** Hands an error to the agent; absent when there is no agent, and then
   *  the row offers Copy alone. */
  onFix?: (text: string) => void;
  onRebuild: (full: boolean) => void;
}) {
  const t = usePick();
  const built = useStore((s) => s.diagnostics);
  // Warnings a document hides by nexttex.toml. The server leaves them out
  // of each build; the ones a Hide has just added are left out here too,
  // so the row goes at once rather than at the next build.
  const hiddenTable = useStore((s) => s.settings.hiddenWarnings);
  const [compile, hiddenHere] = useMemo(() => {
    const counted: Record<string, number> = {};
    const kept = built.filter((item) => {
      const document = item.document ?? "";
      const shapes = hiddenTable[document] ?? [];
      if (item.severity !== "warning" || !shapes.length) return true;
      if (!hiddenBy(item.message ?? "", shapes)) return true;
      counted[document] = (counted[document] ?? 0) + 1;
      return false;
    });
    return [kept, counted] as const;
  }, [built, hiddenTable]);
  // Written by the server with no model involved: which error is the cause
  // and which are its consequences.  A writer running NextTex without an
  // agent still gets told where to start.
  const summary = useStore((s) => s.compile?.summary);
  const lint = useStore((s) => s.lint);
  const activePath = useStore((s) => s.activePath);
  const compiling = useStore((s) => s.compiling);
  const stale = useStore((s) => s.stale);
  const result = useStore((s) => s.compile);
  const autocompile = useStore((s) => s.settings.autocompile);
  // Keyed by what the diagnostic is, not by where it is in the list. These
  // were indices, and the list is rebuilt from scratch on every build: a
  // build that reordered it left the open row and the selection bar on
  // whichever diagnostics had landed in those two slots, which is a row
  // the writer never opened and never chose.
  const [expanded, setExpanded] = useState<string | null>(null);
  // In the store, because F8 steps through these from anywhere in the app
  // and the drawer is not always the thing with the keyboard.
  const selected = useStore((s) => s.selectedDiagnostic);
  const setSelected = (key: string | null) => set({ selectedDiagnostic: key });
  const previews = useStore((s) => s.previews);
  /** Which document's errors to show, when several are previewed. Empty
   *  means all of them, which is what this drawer always did and is right
   *  for a project with one document. */
  const [only, setOnly] = useState("");
  const [rawLog, setRawLog] = useState<Record<string, string>>({});
  // The project's request for shell escape, and this machine's answer.
  // "asked" is the only state drawn here: the question sits above the
  // list because the build that ran without the flag is what filled it.
  const shellEscape = useStore((s) => s.settings.shellEscape);
  const [allowing, setAllowing] = useState<"" | "asked" | "running">("");
  // A .bib row's repair in flight, by the row's key; the row goes when
  // the file it rewrote is checked again, which the editor does on the
  // change arriving.
  const [repairing, setRepairing] = useState<string | null>(null);
  const repair = async (key: string, file: string, fix: { kind: string; key: string }) => {
    const projectId = get().projectId;
    if (!projectId) return;
    setRepairing(key);
    try {
      // The rows are checked again when the change comes back as
      // files_changed, as for any change made outside this editor.
      await api.fixBibliography(projectId, file, fix.kind, fix.key);
    } catch (error: any) {
      set({ error: t(`无法修复此条目：${error?.message ?? error}`, `Could not repair the entry: ${error?.message ?? error}`) });
    } finally {
      setRepairing(null);
    }
  };
  const [allowSaid, setAllowSaid] = useState("");

  const allowShellEscape = async () => {
    const projectId = get().projectId;
    if (!projectId) return;
    // Two presses, the pip card's shape: the first says what it would do
    // and the second does it.  A build that runs programs is the one thing
    // in NextTex that must not happen on a slip.
    if (allowing !== "asked") {
      setAllowing("asked");
      return;
    }
    setAllowing("running");
    try {
      const body = await api.allowShellEscape(projectId, true);
      set({ settings: { ...get().settings, shellEscape: body.shellEscape } });
      setAllowing("");
    } catch (problem: any) {
      setAllowSaid(problem?.message ?? String(problem));
      setAllowing("");
    }
  };

  const all = useMemo(() => orderRows(compile, lint), [compile, lint]);
  const rows = useMemo(
    () => (only ? all.filter((row) => row.document === only) : all),
    [all, only],
  );
  // Offered only where it is a question. One previewed document is the
  // ordinary case and a filter with one option is furniture.
  const documents = useMemo(
    () => previews.filter((name) => all.some((row) => row.document === name)),
    [previews, all],
  );
  // The state line, worded as the strip words it, so the drawer and the
  // strip never disagree about the same build.
  const [errors, warnings, transient] = useMemo(() => {
    let bad = 0;
    let iffy = 0;
    let half = 0;
    for (const item of compile) {
      if (item.transient) half += 1;
      else if (item.severity === "error") bad += 1;
      else if (item.severity === "warning") iffy += 1;
    }
    return [bad, iffy + (result?.omittedWarnings ?? 0), half];
  }, [compile, result]);
  const status = statusFor({
    compiling, slow: compiling, stale, result, errors, warnings, transient, autocompile,
  });
  const showDuration = Boolean(result) && !compiling && !(errors === 0 && warnings === 0 && (status.state === "built" || status.state === "stale"));

  /** One row of the list; `half` for an error from half an edit, which
   *  keeps the row's shape with a `--line` stripe and the second ink. */
  const renderRow = (item: (typeof rows)[number], half = false) => {
          const bar = half ? "bg-line" : item.severity === "error" ? "bg-error" : "bg-warn";
          const key = rowKey(item);
          const open = expanded === key;
          const lit = open || selected === key;
          return (
            // The row is a grid: the severity bar, the line in the mono,
            // the message, and at the right the file (only when it is not
            // the one in front) at rest or Fix and Copy under the pointer.
            // A plain div holding siblings rather than a role="button" with
            // buttons inside it, which is axe's `nested-interactive`: the
            // row's own job, opening the diagnostic and jumping to it,
            // belongs to a real button over the line and the message.
            <div
              key={key}
              data-selected={selected === key ? "true" : undefined}
              className={`group grid grid-cols-[3px_28px_1fr_auto] items-start gap-x-2 py-1.25 pl-1.5 pr-2 text-small leading-4.25 text-ink-2 hover:bg-wash ${
                lit ? "bg-wash" : ""
              }`}
            >
              <span className={`h-full min-h-4.25 w-0.75 rounded-xs ${bar}`} />
              <Pressable
                className="col-span-2 grid min-w-0 cursor-pointer grid-cols-[28px_1fr] gap-x-2 text-left"
                aria-expanded={open}
                onClick={() => {
                  setSelected(key);
                  setExpanded(open ? null : key);
                  if (item.file && item.line) onJump(item.file, item.line);
                }}
              >
                <span className="t-code-sm text-right text-ink-3 tnum">{item.line ?? ""}</span>
                <span className={`min-w-0 ${half ? "text-ink-2" : "text-ink"}`}>
                  {item.message}
                  {item.file && item.file !== activePath ? (
                    <span className="t-code-sm ml-2 text-ink-3">{item.file.split("/").pop()}</span>
                  ) : null}
                </span>
              </Pressable>
              {/* Fix and Copy under the pointer, and always on a finger,
                  which has no pointer to reveal with. */}
              <span className="flex items-center gap-0.5 hoverable:opacity-0 hoverable:group-hover:opacity-100 hoverable:focus-within:opacity-100">
                {onFix && !half ? (
                <Pressable
                  className="px-1.5 text-small text-ink-2 hover:text-ink"
                  data-testid="diagnostic-fix"
                  onClick={(event) => {
                    event.stopPropagation();
                    onFix(
                      t(`请修复：${item.message}`, `Fix: ${item.message}`) +
                        (item.file ? ` (${item.file}:${item.line ?? 0})` : ""),
                    );
                  }}
                >
                  {t("修复", "Fix")}
                </Pressable>
                ) : null}
                {/* The one thing a writer does with an error message that
                    NextTex cannot do for them: take it somewhere else, to
                    a search or to a colleague. It was selectable text
                    inside a button, which means selecting it opened the
                    row and jumped the editor. */}
                <Pressable
                  className="px-1.5 text-small text-ink-2 hover:text-ink"
                  data-testid="diagnostic-copy"
                  onClick={(event) => {
                    event.stopPropagation();
                    const where = item.file
                      ? `${item.file}:${item.line ?? 0}: `
                      : "";
                    void navigator.clipboard
                      ?.writeText(`${where}${item.message ?? ""}`)
                      .catch(() => undefined);
                  }}
                >
                  {t("复制", "Copy")}
                </Pressable>
              </span>
              {/* A .bib row's own repair, on a line of its own under the
                  message and there at rest: it is what the row is for, and
                  a verb in the right-hand column would hold that column
                  open at its width and squeeze every message beside it. */}
              {item.fix && item.file ? (
                <div className="col-span-2 col-start-3 -ml-1.5">
                  <Button
                    size="inline"
                    data-testid="diagnostic-repair"
                    disabled={repairing === key}
                    onClick={(event) => {
                      event.stopPropagation();
                      void repair(key, item.file!, item.fix!);
                    }}
                  >
                    {item.fix.verb}
                  </Button>
                </div>
              ) : null}
              {/* A consistency row's other form, as a way there: the
                  place in the code face, a quiet button on the repair's
                  line. */}
              {item.other ? (
                <div className="col-span-2 col-start-3 -ml-1.5">
                  <Button
                    size="inline"
                    className="nx-place"
                    data-testid="diagnostic-other"
                    title={t("跳转到另一处写法", "Go to the other form")}
                    onClick={(event) => {
                      event.stopPropagation();
                      onJump(item.other!.file, item.other!.line);
                    }}
                  >
                    {item.other.file}:{item.other.line}
                  </Button>
                </div>
              ) : null}
              {open ? (
                <div className="col-span-2 col-start-3 mt-0.5 text-small leading-4.25 text-ink-2">
                  {item.explain ? (
                    <>
                      <p className="font-medium text-ink">{item.explain.title}</p>
                      <p>{item.explain.detail}</p>
                      <p className="mt-1">
                        <span className="font-medium text-ink">{t("建议操作：", "What to do: ")}</span>
                        {item.explain.fix}
                      </p>
                      {/* Not on the row Start here is about: the card
                          carries that one's button, and two would ask
                          the mirror twice. */}
                      {item.missingFile && item.missingFile !== summary?.missingFile ? (
                        <InstallPackage file={item.missingFile} />
                      ) : null}
                    </>
                  ) : null}
                  {item.context ? (
                    <pre className="t-code-sm mt-1 max-h-13.5 overflow-auto rounded-control bg-surface px-2 py-1 text-ink-2">
                      {item.context}
                    </pre>
                  ) : null}
                  {/* A build warning the writer has seen and set aside, such
                      as hyperref's empty-target links in a chapter that
                      numbers itself: hidden for its document, with its
                      kind, in nexttex.toml. Here in the opened row rather
                      than beside Fix and Copy, whose column every row
                      keeps at its width: a third verb there squeezed every
                      message in the drawer. Never an error, never a
                      check's row. */}
                  {item.severity === "warning" && !(item as { source?: string }).source && !half && item.document ? (
                    <Button
                      variant="quiet"
                      size="inline"
                      className="-ml-1.5 mt-1"
                      data-testid="diagnostic-hide"
                      title={t("在此文档中隐藏此类警告", "Hide warnings like this in this document")}
                      onClick={(event) => {
                        event.stopPropagation();
                        const projectId = get().projectId;
                        if (projectId) void hideWarning(projectId, item.document!, item.message ?? "");
                      }}
                    >
                      {t("隐藏此类警告", "Hide warnings like this")}
                    </Button>
                  ) : null}
                </div>
              ) : null}
            </div>
          );
  };

  /** Per document that hides any, how many it hid: the ones this drawer
   *  left out since the last build and the ones that build left out. */
  const hiddenNotes = Object.keys(hiddenTable)
    .map((document) => ({
      document,
      count:
        (hiddenHere[document] ?? 0) +
        (result?.document === document ? (result?.hiddenWarnings ?? 0) : 0),
    }))
    .filter(({ document, count }) => count > 0 && (!only || only === document));

  // Errors from half an edit at the foot, apart from the rest; see renderRow.
  const steady = rows.filter((row) => !row.transient);
  const halfEdit = rows.filter((row) => row.transient);

  /** The document whose raw log the quiet line at the foot shows: the
   *  chosen one, else the one the rows are about, else the first preview. */
  const logDocument = only || rows[0]?.document || previews[0] || "";

  const showLog = async (document: string) => {
    const projectId = get().projectId;
    if (!projectId) return;
    // Marked as asked before the answer arrives, so the button does not
    // sit there inviting a second press through a slow read.
    setRawLog((current) => ({ ...current, [document]: "" }));
    try {
      const answer = await api.buildLog(projectId, document);
      // The engine's version as the log's first line, so a build that
      // differs between two machines can be explained without asking.
      const head = answer.engineVersion ? `${answer.engineVersion}\n\n` : "";
      setRawLog((current) => ({ ...current, [document]: head + answer.text }));
    } catch (error: any) {
      setRawLog((current) => ({ ...current, [document]: error.message }));
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="diagnostics" data-state={status.state}>
      {/* The state as the strip words it: the dot, the words, the time. */}
      <div className="nx-build-state" data-testid="build-state">
        <span className={`h-2 w-2 shrink-0 rounded-full ${status.dot}`} />
        <span className="text-ink">{status.label}</span>
        {showDuration ? (
          <span className="t-meta tnum text-ink-3">{((result?.durationMs ?? 0) / 1000).toFixed(2)} s</span>
        ) : rows.length === 0 && !compiling && result ? (
          <span className="t-meta text-ink-3">{t("无错误，无警告", "no errors, no warnings")}</span>
        ) : null}
      </div>
      {documents.length > 1 ? (
        /* One flat list of every previewed document's diagnostics, with
           nothing saying which was which. Offered only where it is a
           question: one previewed document is the ordinary case and a
           filter with one option is furniture. */
        <div className="nx-line justify-end">
          <Select
            value={only}
            aria-label={t("筛选文档", "Which document")}
            data-testid="diagnostics-document"
            className="rounded-control bg-transparent text-ink-2 hover:text-ink"
            onChange={(event) => setOnly(event.target.value)}
          >
            <option value="">{t("全部文档", "Every document")}</option>
            {documents.map((name) => (
              <option key={name} value={name}>
                {name.split("/").pop()}
              </option>
            ))}
          </Select>
        </div>
      ) : null}
      {shellEscape === "asked" ? (
        <div
          className="mx-2 mb-1 mt-1 shrink-0 rounded-card bg-surface px-3 py-2 text-compact leading-4.5"
          data-testid="shell-escape-ask"
        >
          <p className="text-ink">
            {t(
              "此项目请求启用 shell escape，允许编译过程运行外部程序。",
              "This project asks for shell escape, which lets the build run programs.",
            )}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-3">
            <Button
              variant="ghost"
              size="inline"
              data-testid="shell-escape-allow"
              disabled={allowing === "running"}
              onClick={() => void allowShellEscape()}
            >
              {allowing === "running"
                ? t("正在允许", "Allowing")
                : allowing === "asked"
                  ? t("确认在本机允许", "Yes, allow it on this computer")
                  : t("允许", "Allow")}
            </Button>
            <span className="t-meta text-ink-2">
              {allowing === "asked"
                ? t(
                    "在你在设置中撤销前，本机每次编译此项目时都将允许运行文档指定的外部程序。",
                    "Every build of this project here may run any program the document names, until you revoke it in Settings.",
                  )
                : t(
                    "由 nexttex.toml 请求，本机每个项目仅需确认一次。",
                    "Asked in nexttex.toml; answered once per project, on this computer.",
                  )}
            </span>
            {allowSaid ? <span className="t-meta text-error">{allowSaid}</span> : null}
          </div>
        </div>
      ) : null}
      {summary ? (
        <div
          className="mx-2 mb-1 mt-1 shrink-0 rounded-card bg-surface px-3 py-2 text-small leading-4.25 text-ink-2"
          data-testid="build-summary"
        >
          <p>
            <span className="font-medium text-error">{t("从这里开始：", "Start here. ")}</span>
            {summary.headline}
            {summary.file ? (
              <Pressable
                className="ml-2 text-ink-3 hover:text-ink"
                onClick={() =>
                  summary.file && onJump(summary.file, summary.line ?? 1)
                }
              >
                {summary.file.split("/").pop()}
                {summary.line ? `:${summary.line}` : ""}
              </Pressable>
            ) : null}
          </p>
          {/* Deliberately not `summary.detail`: it is the same sentence the
              row's own expansion shows, and repeating it here cost the
              list the room it needed to show the row. */}
          {summary.fix ? (
            <p>
              <span className="text-ink-3">{t("建议操作：", "What to do: ")}</span>
              {summary.fix}
            </p>
          ) : null}
          {/* The fix says "the Install button here", so here it is,
              rather than inside a row the writer has to open first. */}
          {summary.missingFile ? <InstallPackage file={summary.missingFile} /> : null}
          {summary.note ? (
            <p className="t-meta mt-1 text-ink-3">{summary.note}</p>
          ) : null}
        </div>
      ) : null}
      {rows.length === 0 && !summary && shellEscape !== "asked" ? (
        /* Nothing to fix: what building is, as the page draws it, so the
           drawer says something on a clean project too. */
        <div className="nx-empty" data-testid="build-empty">
          <p>
            {autocompile
              ? t(
                  "自动编译已开启：停止输入约一秒后将自动编译当前修改的部分。按「重新编译」或 Mod-S 可立即编译，双击侧边栏的排版图标也可以。",
                  "Compile as you type is on: a build starts about a second after you pause, and only the part you are in. Press Rebuild or Mod-S to compile now; double-clicking the bar's button does the same.",
                )
              : t(
                  "自动编译已关闭：点击此处或状态栏中的「重新编译」，或按 Mod-S 开始编译。双击侧边栏的排版图标也可以重新编译。",
                  "Compile as you type is off: nothing builds until you press Rebuild, here or in the strip, or Mod-S. Double-clicking the bar's button rebuilds too.",
                )}
          </p>
        </div>
      ) : null}
      <div className="min-h-0 flex-1 overflow-auto">
        {steady.map((item) => renderRow(item))}
        {halfEdit.length ? (
          <div data-testid="build-transient" className="mt-3">
            <p className="t-meta px-2 text-ink-3">{t("编译期间文件已更改", "The file changed while this was building")}</p>
            <p className="t-meta px-2 text-ink-3">{t("下次编译将读取完整修改。", "The next build reads the whole edit.")}</p>
            {halfEdit.map((item) => renderRow(item, true))}
          </div>
        ) : null}
      </div>
      {hiddenNotes.map(({ document, count }) => (
        <p className="nx-note flex items-baseline gap-1" data-testid="build-hidden" key={document}>
          <span>
            {t(
              `${previews.length > 1 ? document : "此文档"}已隐藏 ${count} 条警告。`,
              `${count} ${count === 1 ? "warning" : "warnings"} hidden in ${previews.length > 1 ? document : "this document"}.`,
            )}
          </span>
          <Button
            variant="quiet"
            size="inline"
            data-testid="build-hidden-show"
            onClick={() => {
              const projectId = get().projectId;
              if (!projectId) return;
              // The server left them out of the last build, so only a
              // build can bring them back.
              void showWarnings(projectId, document).then((ok) => ok && onRebuild(false));
            }}
          >
            {t("显示", "Show")}
          </Button>
        </p>
      ))}
      {result?.omittedWarnings ? (
        <p className="nx-note" data-testid="build-omitted">
          {t(
            `另有 ${result.omittedWarnings.toLocaleString("zh-CN")} 条警告未在此列出，可在原始日志中查看全部内容。`,
            `And ${result.omittedWarnings.toLocaleString("en")} more ${result.omittedWarnings === 1 ? "warning" : "warnings"}, not listed here. The raw log has every one.`,
          )}
        </p>
      ) : null}
      {/* The raw log, one quiet line above the foot, as the page draws it.
          Section 7 of the design document rejects a bottom console with
          Problems, Output and Terminal tabs; this is what keeping the log
          reachable looks like without one. */}
      {logDocument ? (
        rawLog[logDocument] === undefined ? (
          <Pressable
            className="nx-note self-start text-left hover:text-ink"
            data-testid="show-raw-log"
            onClick={() => void showLog(logDocument)}
          >
            {t("查看原始日志", "Show the raw log")}
          </Pressable>
        ) : (
          <pre className="t-code-sm mx-2 mb-1 max-h-55 shrink-0 overflow-auto whitespace-pre-wrap rounded-control bg-surface px-2 py-1 text-ink-3" data-testid="raw-log">
            {rawLog[logDocument] || t("日志为空。", "The log is empty.")}
          </pre>
        )
      ) : null}
      <div className="nx-drawer-foot">
        <Button
          variant="ghost"
          size="sm"
          icon={<UpdateIcon size={13} className={compiling ? "nx-spin" : undefined} />}
          data-testid="build-rebuild"
          data-compiling={compiling || undefined}
          aria-busy={compiling || undefined}
          className={compiling ? "nx-rebuilding" : undefined}
          onClick={() => onRebuild(false)}
        >
          {t("重新编译", "Rebuild")}
        </Button>
        <Button variant="quiet" size="sm" data-testid="build-rebuild-everything" onClick={() => onRebuild(true)}>
          {t("全部重新编译", "Rebuild everything")}
        </Button>
      </div>
    </div>
  );
}
