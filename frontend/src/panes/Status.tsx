import { useEffect, useMemo, useRef, useState } from "react";
import { isManualCompiling, useStore } from "../store";
import { referencesPending, statusFor } from "./status-dot";
import { labelFor } from "../words";
import { type WordScope } from "../api";
import { Announce, Pressable } from "../ui/controls";
import { Button } from "../ui/Button";
import { UpdateIcon } from "../ui/icons";
import { shortcut } from "../keys";
import { usePick } from "../i18n";

/** A short delay before background typing builds start breathing so
 *  instantaneous no-ops stay calm; explicit Rebuild / Ctrl-S starts
 *  breathing immediately. */
const WORD_SCOPE_ZH: Record<WordScope, string> = {
  document: "全文",
  file: "当前文件",
  section: "当前章节",
  selection: "选中区域",
};

const BREATHE_AFTER = 120;

export default function Status({
  onOpenBuild,
  onRebuild,
  words,
  wordScope,
  wordScopes,
  onToggleWordScope,
}: {
  /** Show the Build drawer. Never folds it: the count is a way in. */
  onOpenBuild: () => void;
  onRebuild: (full: boolean) => void;
  words: number | null;
  wordScope: WordScope;
  /** The scopes the control cycles, which is three or four depending on
   *  whether anything is selected: a scope that counts nothing is a stop
   *  on the cycle that reads as the control being broken. */
  wordScopes: string[];
  onToggleWordScope: () => void;
}) {
  const t = usePick();
  const compiling = useStore((s) => s.compiling);
  const manualBuilding = useStore(isManualCompiling);
  const stale = useStore((s) => s.stale);
  const result = useStore((s) => s.compile);
  const diagnostics = useStore((s) => s.diagnostics);
  const cursor = useStore((s) => s.cursor);
  const spellingNote = useStore((s) => s.spellingNote);
  const outdated = useStore((s) => s.outdated);
  const autocompile = useStore((s) => s.settings.autocompile);
  // A project asking for shell escape that this machine has not answered.
  // The question is drawn in the Build drawer, and the strip says so.
  const askShell = useStore((s) => s.settings.shellEscape) === "asked";
  const pageLimit = useStore((s) => s.settings.pageLimit);
  const projectId = useStore((s) => s.projectId);
  const [slow, setSlow] = useState(false);
  // Pages from the last build of the whole document: a fast build typesets
  // one chapter, and its page count is the chapter's, which against the
  // venue's limit would read as room the paper does not have.
  const [pages, setPages] = useState<number | null>(null);
  useEffect(() => {
    if (result && result.scope === "full" && typeof result.pages === "number") {
      setPages(result.pages);
    }
  }, [result]);
  useEffect(() => setPages(null), [projectId]);

  useEffect(() => {
    if (!compiling) {
      setSlow(false);
      return;
    }
    const timer = window.setTimeout(() => setSlow(true), BREATHE_AFTER);
    return () => window.clearTimeout(timer);
  }, [compiling]);

  // Counted once per build rather than twice per render. The strip
  // re-renders on the cursor moving, which is every keystroke.
  const [errors, warnings, transient] = useMemo(() => {
    let bad = 0;
    let iffy = 0;
    let half = 0;
    for (const item of diagnostics) {
      if (item.transient) half += 1;
      else if (item.severity === "error") bad += 1;
      else if (item.severity === "warning") iffy += 1;
    }
    // The server sends at most a few hundred rows and counts the rest.
    return [bad, iffy + (result?.omittedWarnings ?? 0), half];
  }, [diagnostics, result]);

  // `state` says the same thing as the dot's colour, in a form a test can
  // read.  Asserting on the colour class would pass on a dot that is the
  // right shade of nothing; asserting on the label would break the moment
  // the wording changes.
  const found = statusFor({
    compiling, slow: slow || manualBuilding, stale, result, errors, warnings, transient, autocompile,
  });
  const { state, dot, label } = found;
  const hint = askShell && !found.clickable ? t("此项目请求启用 shell escape", "This project asks for shell escape") : found.hint;
  // The duration is already in the label when a build succeeded; it earns a
  // segment of its own only when the label is saying something else.
  const showDuration = Boolean(result) && !compiling && !label.startsWith("Built") && !label.startsWith("已编译");

  // The label carries weight only when it is news: an error count is set
  // at 500 in the second ink, a clean build sits in the third like the
  // rest of the strip.
  const loud = state === "errors" || state === "failed" || state === "timeout";

  // What a screen reader hears: the strip's words once a build has
  // ended, and nothing while one runs, so a build every pause in typing
  // is one sentence at its end rather than two (Q-052).
  const [said, setSaid] = useState("");
  const heard = useRef<unknown>(null);
  useEffect(() => {
    if (compiling || !result || heard.current === result) return;
    heard.current = result;
    setSaid(label);
  }, [compiling, result, label]);

  return (
    // A container query, not a viewport one: this strip is as wide as the
    // editor pane, which the user drags.  Segments drop out in order of how
    // little they are missed.  The path, the git line and History left the
    // strip in the overhaul: the tab names the file, the Git drawer holds
    // the branch, and History is a drawer of its own.  28 px on the second
    // surface with no rule above it, as the direction page draws it.
    <div
      data-testid="status-strip"
      className="nx-foot @container t-meta flex h-7 shrink-0 items-center gap-4 overflow-hidden whitespace-nowrap bg-surround px-3 text-ink-2"
    >
      {/* The state words open the Build drawer in every state: it always
          has something to say, the build's state and the way to build
          again, so the control is never a dead stop on the way through. */}
      <Pressable
        data-testid="status"
        data-state={state}
        title={hint || undefined}
        className="flex shrink-0 items-center gap-1.5 hover:text-ink"
        onClick={onOpenBuild}
      >
        <span className={`h-2 w-2 shrink-0 rounded-full ${dot}`} />
        <span className={loud ? "font-medium text-ink" : "text-ink-2"}>{label}</span>
        {askShell ? (
          <span className="text-warn" data-testid="status-shell-escape">
            shell escape?
          </span>
        ) : null}
      </Pressable>
      {showDuration ? (
        <span className="tnum hidden shrink-0 @[480px]:inline">
          {((result?.durationMs ?? 0) / 1000).toFixed(2)} s
        </span>
      ) : null}
      {/* The caret's place goes before the word count does: the editor's
          gutter already numbers the lines, and a writer with a word limit
          has nowhere else to read the count. On a 1440 pixel laptop the
          source pane is about 420 px and the count was never shown (Q-064). */}
      <span className="tnum hidden shrink-0 @[560px]:inline" data-testid="caret">
        {t(`第 ${cursor.line} 行，第 ${cursor.column} 列`, `Ln ${cursor.line}, Col ${cursor.column}`)}
      </span>
      {spellingNote ? (
        <span className="hidden shrink-0 @[420px]:inline" data-testid="spelling-note">
          {spellingNote}
        </span>
      ) : null}
      {/* Which document the PDF beside this strip is actually showing, and
          only when it is not the whole one: a fast build typesets one
          chapter, and a reader who does not know that will think pages
          have gone missing.  A state, not a control: the action is Rebuild. */}
      {result && result.scope !== "full" ? (
        <span className="hidden shrink-0 @[500px]:inline">
          {t("仅当前章节", "This chapter")}
          {/* And whether the page still has `??` on it. A fast build is one
              pdflatex pass, which is what makes typing feel immediate and
              is also what cannot resolve a reference. */}
          {referencesPending(result, diagnostics) ? (
            <span className="text-warn">{t(" · 引用待解析", " · references pending")}</span>
          ) : null}
        </span>
      ) : null}
      <span className="min-w-0 flex-1" />
      <Announce text={said} testid="status-said" />
      {/* Permanent, not hover-only: it is one word, it is the answer when
          the preview looks stale, and a strip that gains a segment on hover
          is a strip that jitters.

          One control, not two.  With compile-as-you-type off this is the
          only way to build anything, so it says Compile and it stops being
          droppable at narrow widths.  Shift-click still forces a full
          build either way. */}
      <span
        className={
          autocompile
            ? "hidden shrink-0 items-center gap-4 @[420px]:flex"
            : "flex shrink-0 items-center gap-4"
        }
      >
        <Pressable
          className={`inline-flex items-center gap-1 hover:text-ink${compiling ? " text-warn" : ""}`}
          data-testid="status-rebuild"
          data-compiling={compiling || undefined}
          aria-busy={compiling || undefined}
          title={t(
            `点击或按 ${shortcut("Mod-S").both} 编译，按住 Shift 点击可全量重编`,
            `Click or press ${shortcut("Mod-S").both} to compile. Shift-click to rebuild everything`,
          )}
          onClick={(event) => onRebuild(event.shiftKey)}
        >
          <UpdateIcon size={12} className={compiling ? "nx-spin" : undefined} />
          {autocompile ? t("重新编译", "Rebuild") : t("编译", "Compile")}
        </Pressable>
        {/* A press rather than a modifier, when there is a reason to press
            it. Shift-click stays and was the only way to ask for a full
            build, written down in a `title` attribute: undiscoverable, and
            no use at all on a tablet. */}
        {referencesPending(result, diagnostics) ? (
          <Pressable
            className="hover:text-ink"
            data-testid="rebuild-everything"
            onClick={() => onRebuild(true)}
          >
            {t("全量重编", "Rebuild everything")}
          </Pressable>
        ) : null}
      </span>
      {/* Pages against the venue's limit, only once a limit is set, and
          dropped before the word count, which a writer checks more often. */}
      {pageLimit > 0 && pages !== null ? (
        <span
          className={`tnum hidden shrink-0 @[360px]:inline ${pages > pageLimit ? "font-medium text-warn" : ""}`}
          data-testid="page-count"
          data-over={pages > pageLimit || undefined}
          title={t("上次完整编译的页数，对比投稿检查中的页数上限", "Pages in the last full build, against the page limit in Before you submit")}
        >
          {t(
            `${pages.toLocaleString()} / ${pageLimit.toLocaleString()} 页`,
            `${pages.toLocaleString()} of ${pageLimit.toLocaleString()} ${pageLimit === 1 ? "page" : "pages"}`,
          )}
        </span>
      ) : null}
      {/* Dropped like every other segment when the pane is narrow, rather
          than clipped: the strip never reflows; it drops. */}
      <Pressable
        className="tnum hidden shrink-0 hover:text-ink @[300px]:inline"
        data-testid="word-count"
        title={t(
          `当前统计范围：${WORD_SCOPE_ZH[wordScope] ?? wordScope}。点击切换统计范围`,
          `Counting ${wordScope}. Click for the next of ${wordScopes.join(", ")}.`,
        )}
        onClick={onToggleWordScope}
      >
        {/* An en dash, matching the one the file name falls back to. A dash
            standing for "no value yet" in a field of numbers is not
            punctuation between clauses. */}
        {words === null ? t("\u2013 词", "\u2013 words") : labelFor(wordScope, words)}
      </Pressable>
      {/* The server was updated while this tab was open. The last thing
          on the strip to go: under 300 px the words leave and become
          Reload's title, and Reload stays. */}
      {outdated ? (
        <span className="flex shrink-0 items-center gap-2" data-testid="status-outdated">
          <span className="t-micro hidden text-warn @[300px]:inline">{t("TexBang 已更新", "TexBang was updated")}</span>
          <Button
            size="inline"
            title={t("当前页面打开期间 TexBang 已更新", "TexBang was updated while this tab was open")}
            onClick={() => window.location.reload()}
          >
            {t("刷新", "Reload")}
          </Button>
        </span>
      ) : null}
    </div>
  );
}
