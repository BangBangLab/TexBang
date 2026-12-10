import { useEffect, useMemo, useRef, useState } from "react";
import api, { type SearchHit, type SymbolKind } from "../api";
import { usePick } from "../i18n";
import { set, useStore } from "../store";
import { Button } from "../ui/Button";
import { Empty, Field, Input, Pressable } from "../ui/controls";
import { SearchIcon } from "../ui/icons";

/** Find, and replace, across the whole project.
 *
 *  The editor has always had CodeMirror's find and replace inside one
 *  file, and nothing at all across the project: renaming a label or a
 *  command meant opening every chapter and pressing Ctrl-F in each.
 *
 *  The results are grouped by file rather than listed flat, because the
 *  question a writer asks of a project search is "which files" at least as
 *  often as "which lines", and a flat list of forty hits in one file
 *  answers neither.
 */

/** Long enough to finish a word. The search walks every text file in the
 *  project and runs a regular expression over each, so a request per
 *  keystroke is the one thing this panel must not do. */
const SETTLE = 300;

function group(hits: SearchHit[]): [string, SearchHit[]][] {
  const byPath = new Map<string, SearchHit[]>();
  for (const hit of hits) {
    const rows = byPath.get(hit.path);
    if (rows) rows.push(hit);
    else byPath.set(hit.path, [hit]);
  }
  return [...byPath.entries()];
}

export default function SearchPanel({
  onOpen,
  focusNonce,
  takeHeld,
}: {
  onOpen: (path: string, line?: number) => void;
  /** Bumped when the shortcut asks for the caret. A number rather than a
   *  boolean nobody clears, the way the tree's filter row is asked for. */
  focusNonce: number;
  /** What was typed after the chord while this drawer's code arrived,
   *  taken once when it first draws (Q-067). */
  takeHeld?: () => string;
}) {
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const [query, setQuery] = useState("");
  const [regex, setRegex] = useState(false);
  const [matchCase, setMatchCase] = useState(false);
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [capped, setCapped] = useState(false);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [replacing, setReplacing] = useState(false);
  const [replacement, setReplacement] = useState("");
  const [confirming, setConfirming] = useState(false);
  const box = useRef<HTMLInputElement | null>(null);
  /** The name the editor asked about, when the panel is listing its
   *  references rather than searching.  Escape or typing a query leaves
   *  it. */
  const request = useStore((s) => s.symbolRequest);
  const [refs, setRefs] = useState<{ kind: SymbolKind; name: string; commented: number } | null>(null);
  const [newName, setNewName] = useState("");
  const [inComments, setInComments] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const renameBox = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (focusNonce) box.current?.select();
  }, [focusNonce]);

  // Letters typed before this drawer arrived go into its box, with the
  // caret after them, as if it had been there all along.
  useEffect(() => {
    const held = takeHeld?.() ?? "";
    if (!held) return;
    setQuery(held);
    requestAnimationFrame(() => {
      box.current?.focus();
      box.current?.setSelectionRange(held.length, held.length);
    });
    // Once, on first drawing.
  }, []);

  // A request from the editor: list the references and, when asked,
  // open the rename with the name filled in and selected.
  useEffect(() => {
    if (!request || !projectId) return;
    let cancelled = false;
    setQuery("");
    setProblem("");
    setBusy(true);
    setRefs({ kind: request.kind, name: request.name, commented: 0 });
    setNewName(request.name);
    setInComments(false);
    setRenaming(request.rename);
    setConfirming(false);
    api
      .references(projectId, request.kind, request.name)
      .then((answer) => {
        if (cancelled) return;
        setHits(answer.hits);
        setCapped(false);
        setRefs({ kind: answer.kind, name: answer.name, commented: answer.commented });
        if (request.rename) window.setTimeout(() => renameBox.current?.select(), 0);
      })
      .catch((error: any) => !cancelled && setProblem(error.message))
      .finally(() => !cancelled && setBusy(false));
    return () => {
      cancelled = true;
    };
  }, [request?.nonce, projectId]);

  const leaveReferences = () => {
    setRefs(null);
    setRenaming(false);
    setConfirming(false);
    setHits(null);
  };

  const renameAll = async () => {
    if (!projectId || !refs) return;
    const to = newName.trim();
    if (!to || to === refs.name) return;
    setConfirming(false);
    setBusy(true);
    try {
      const answer = await api.renameSymbol(projectId, refs.kind, refs.name, to, inComments);
      set({
        error: t(
          `已在 ${answer.files} 个文件中将 ${refs.name} 重命名为 ${to}。`,
          `Renamed ${refs.name} to ${to} in ${answer.files} ` +
            `${answer.files === 1 ? "file" : "files"}.`,
        ),
      });
      leaveReferences();
    } catch (error: any) {
      setProblem(error.message);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!projectId || !query) {
      // Not while the references are up: an empty query is how the
      // panel looks with a request in it.
      if (!refs) {
        setHits(null);
        setProblem("");
      }
      return;
    }
    setRefs(null);
    setRenaming(false);
    let cancelled = false;
    setBusy(true);
    const timer = setTimeout(() => {
      api
        .search(projectId, query, { regex, case: matchCase })
        .then((answer) => {
          if (cancelled) return;
          setHits(answer.hits);
          setCapped(answer.capped);
          setProblem("");
        })
        .catch((error: any) => {
          if (cancelled) return;
          setHits(null);
          setProblem(error.message);
        })
        .finally(() => !cancelled && setBusy(false));
    }, SETTLE);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      setBusy(false);
    };
  }, [projectId, query, regex, matchCase]);

  const grouped = useMemo(() => group(hits ?? []), [hits]);
  const files = grouped.length;

  const replaceAll = async () => {
    if (!projectId) return;
    setConfirming(false);
    setBusy(true);
    try {
      const answer = await api.replaceInProject(projectId, query, replacement, {
        regex,
        case: matchCase,
      });
      // What changed, and what did not: a file that could not be saved
      // is named with its reason, rather than the whole replace ending in a
      // bare error that said nothing of the files already changed (Q-025).
      const left = (answer.failed ?? [])
        .map((miss) =>
          t(
            `${miss.path} 保持原样：${miss.reason}。`,
            `${miss.path} was left as it was: ${miss.reason}.`,
          ),
        )
        .join(" ");
      set({
        error:
          t(
            `已在 ${answer.files} 个文件中替换 ${answer.replaced} 处匹配。`,
            `Replaced ${answer.replaced} ` +
              `${answer.replaced === 1 ? "match" : "matches"} in ${answer.files} ` +
              `${answer.files === 1 ? "file" : "files"}.`,
          ) + (left ? ` ${left}` : ""),
      });
      setHits([]);
    } catch (error: any) {
      setProblem(error.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    // The Search drawer as the page draws it: the kit's field with the
    // two switches inside it, the summary line with Replace beside it,
    // and the hits grouped under file rows with the match on the wash.
    <div className="flex min-h-0 flex-1 flex-col px-2 pb-1" data-testid="search-panel">
      <div className="flex shrink-0 flex-col gap-1.5 pb-1.5">
        <Field
          ref={box}
          frameClassName="w-full"
          leading={<SearchIcon size={14} />}
          placeholder={t("在项目中查找", "Find in project")}
          data-testid="project-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.stopPropagation();
              setQuery("");
            }
          }}
          trailing={
            // The two switches CodeMirror's own panel offers, in its own
            // shorthand, so the two find rows in this app do not disagree
            // about what a query means.
            <span className="flex shrink-0 gap-0.5">
              <Pressable
                className="nx-field-toggle"
                data-testid="search-case"
                aria-pressed={matchCase}
                title={t("区分大小写", "Match case")}
                onClick={() => setMatchCase(!matchCase)}
              >
                Aa
              </Pressable>
              <Pressable
                className="nx-field-toggle"
                data-testid="search-regex"
                aria-pressed={regex}
                title={t("使用正则表达式", "Use a regular expression")}
                onClick={() => setRegex(!regex)}
              >
                .*
              </Pressable>
            </span>
          }
        />
        {replacing ? (
          <Field
            frameClassName="w-full"
            placeholder={t("替换为", "Replace with")}
            data-testid="project-replace"
            value={replacement}
            onChange={(event) => setReplacement(event.target.value)}
          />
        ) : null}
      </div>

      {problem ? (
        <p className="nx-note !text-error" data-testid="search-problem">
          {problem}
        </p>
      ) : null}

      {refs && !problem ? (
        <div className="pb-1.25" data-testid="references">
          <div className="nx-line">
            <span className="flex-1 truncate" data-testid="references-summary">
              {hits === null
                ? t(`正在查找 ${refs.name}`, `Finding ${refs.name}`)
                : t(
                    `${refs.name} 在 ${files} 个文件中有 ${hits.length} 处引用` +
                      (refs.commented ? `，其中 ${refs.commented} 处在注释中` : ""),
                    `${hits.length} ${hits.length === 1 ? "use" : "uses"} of ${refs.name} in ${files} ` +
                      `${files === 1 ? "file" : "files"}` +
                      (refs.commented ? `, ${refs.commented} in ${refs.commented === 1 ? "a comment" : "comments"}` : ""),
                  )}
            </span>
            {!renaming ? (
              <Button
                size="inline"
                data-testid="references-rename"
                onClick={() => {
                  setRenaming(true);
                  window.setTimeout(() => renameBox.current?.select(), 0);
                }}
              >
                {t("重命名", "Rename")}
              </Button>
            ) : null}
            <Button size="inline" onClick={leaveReferences}>
              {t("关闭", "Close")}
            </Button>
          </div>
          {renaming ? (
            <div className="px-2 pt-1.25">
              <Field
                ref={renameBox}
                frameClassName="w-full"
                data-testid="rename-to"
                value={newName}
                onChange={(event) => setNewName(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && newName.trim() && newName.trim() !== refs.name) {
                    event.preventDefault();
                    setConfirming(true);
                  }
                  if (event.key === "Escape") {
                    event.stopPropagation();
                    leaveReferences();
                  }
                }}
              />
              {refs.commented ? (
                <label className="t-meta mt-1.5 flex items-center gap-1.5 text-ink-2">
                  <Input
                    type="checkbox"
                    data-testid="rename-comments"
                    checked={inComments}
                    onChange={(event) => setInComments(event.target.checked)}
                  />
                  {t(
                    "同时修改注释中的引用",
                    `Also in the ${refs.commented === 1 ? "comment" : "comments"}`,
                  )}
                </label>
              ) : null}
              {confirming ? (
                <div className="pt-1">
                  {/* The same sentence the replace shows, because it is
                      the same edit: across the project, and not one
                      Mod-Z can take back. */}
                  <p className="t-meta pb-1 text-ink-2">
                    {t(
                      `要在 ${files} 个文件中将 ${refs.name} 重命名为 ${newName.trim()} 吗？每个文件都会在历史中保留修改前的版本。`,
                      `Rename ${refs.name} to ${newName.trim()} in ${files} ${files === 1 ? "file" : "files"}? Each file keeps a version in its history.`,
                    )}
                  </p>
                  <div className="flex gap-0.5">
                    <Button
                      size="inline"
                      variant="danger"
                      data-testid="rename-confirm"
                      disabled={busy}
                      onClick={renameAll}
                    >
                      {t("全部重命名", "Rename everywhere")}
                    </Button>
                    <Button size="inline" onClick={() => setConfirming(false)}>
                      {t("取消", "Cancel")}
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="pt-1">
                  <Button
                    size="inline"
                    data-testid="rename-go"
                    disabled={!newName.trim() || newName.trim() === refs.name || hits === null}
                    onClick={() => setConfirming(true)}
                  >
                    {t("全部重命名", "Rename everywhere")}
                  </Button>
                </div>
              )}
            </div>
          ) : null}
        </div>
      ) : null}

      {hits === null && !problem && !refs ? (
        <Empty>{t("匹配结果按文件分组，按 Enter 可在编辑器中打开。", "Matches are grouped by file. Enter opens one in the editor.")}</Empty>
      ) : null}
      {hits !== null && !problem && !refs ? (
        <div className="nx-line">
          <span className="flex-1" data-testid="search-summary">
            {hits.length === 0
              ? busy
                ? t("正在搜索", "Searching")
                : t("未找到匹配项", "Nothing found")
              : t(
                  `${files} 个文件中共 ${hits.length} 处` + (capped ? "，仅显示前 500 处" : ""),
                  `${hits.length} in ${files} ${files === 1 ? "file" : "files"}` +
                    (capped ? ", showing the first 500" : ""),
                )}
          </span>
          {hits.length ? (
            <Button
              size="inline"
              data-testid="search-replace-toggle"
              onClick={() => setReplacing(!replacing)}
            >
              {replacing ? t("隐藏替换", "Hide replace") : t("替换", "Replace")}
            </Button>
          ) : null}
        </div>
      ) : null}

      {replacing && hits && hits.length ? (
        confirming ? (
          <div className="nx-line flex-wrap">
            {/* Where the writer decides is where the undo has to be
                written down: a replace across a project is the one edit
                Mod-Z cannot take back. */}
            <span className="w-full">
              {t(
                `要在 ${files} 个文件中替换这 ${hits.length} 处匹配吗？每个文件都会在历史中保留修改前的版本。`,
                `Replace ${hits.length} in ${files} ${files === 1 ? "file" : "files"}? Each file keeps a version in its history.`,
              )}
            </span>
            <Button
              size="inline"
              variant="danger"
              data-testid="search-replace-confirm"
              disabled={busy}
              onClick={replaceAll}
            >
              {t("全部替换", "Replace all")}
            </Button>
            <Button size="inline" onClick={() => setConfirming(false)}>
              {t("取消", "Cancel")}
            </Button>
          </div>
        ) : (
          <div className="nx-line">
            <Button
              size="inline"
              data-testid="search-replace-all"
              onClick={() => setConfirming(true)}
            >
              {t("全部替换", "Replace all")}
            </Button>
          </div>
        )
      ) : null}

      <div className="min-h-0 flex-1 overflow-auto">
        {grouped.map(([path, rows]) => {
          const name = path.split("/").pop() ?? path;
          const dot = name.lastIndexOf(".");
          return (
            <div key={path}>
              <div className="nx-group" data-testid="search-file" data-path={path}>
                <span className="min-w-0 truncate" title={path}>
                  {dot > 0 ? name.slice(0, dot) : name}
                  {dot > 0 ? <span className="nx-group-ext">{name.slice(dot)}</span> : null}
                </span>
                <span className="nx-group-count">{rows.length}</span>
              </div>
              {rows.map((hit) => (
                <Pressable
                  key={`${hit.line}:${hit.column}`}
                  className="nx-hit"
                  data-testid="search-hit"
                  data-path={hit.path}
                  data-line={hit.line}
                  onClick={() => onOpen(hit.path, hit.line)}
                >
                  <span className="nx-hit-line">{hit.line}</span>
                  <span className="nx-hit-text">
                    {hit.text.slice(0, hit.column - 1)}
                    <mark className="nx-found">
                      {hit.text.slice(hit.column - 1, hit.column - 1 + hit.length)}
                    </mark>
                    {hit.text.slice(hit.column - 1 + hit.length)}
                  </span>
                  {hit.commented ? (
                    <span className="nx-hit-comment" title={t("位于注释中", "In a comment")}>%</span>
                  ) : null}
                </Pressable>
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}
