import { useEffect, useMemo, useState } from "react";
import { Button } from "../ui/Button";
import { Empty, Field, Pressable, Switch } from "../ui/controls";
import api, { type SubmitFinding, type SubmitReport } from "../api";
import { isZh, pick, useLocale, usePick } from "../i18n";
import { set, useStore } from "../store";

/** Before you submit: what a venue would send back, off the last build.
 *
 *  A rail footer section beside the papers and the context.  It reads the
 *  last build's log and PDF and the sources as they are now, and lists
 *  what the drawer never says because none of it stops a build: a
 *  `\today`, a note to self, a duplicate label, an entry nobody cites, a
 *  font that is not embedded, a figure at 75 ppi, and, when the review is
 *  blind, the author block.  Every row that has a place goes there: a
 *  file and line through the editor, a page through the PDF pane.  A row
 *  with neither opens to say what to do.
 *
 *  The three venue facts, the page limit, whether the review is blind and
 *  whether the venue wants PDF/A, are set here rather than on the
 *  settings sheet because they are read here, and they go into
 *  `nexttex.toml` so a co-author's check agrees.
 */

type Group = { kind: string; title: string; rows: SubmitFinding[] };

/** The order the groups are drawn in: what a reviewer notices first. */
const ORDER = [
  "pages", "retracted", "published", "blind", "pdfa", "undefined", "missing", "font", "image", "metadata", "alt",
  "today", "todo", "duplicate-label", "overfull", "commented", "uncited", "unused-label",
  "tool",
];

function grouped(findings: SubmitFinding[]): Group[] {
  const byKind = new Map<string, Group>();
  for (const row of findings) {
    const group = byKind.get(row.kind) ?? {
      kind: row.kind,
      title: row.explain?.title ?? row.kind,
      rows: [],
    };
    group.rows.push(row);
    byKind.set(row.kind, group);
  }
  return [...byKind.values()].sort(
    (a, b) => (ORDER.indexOf(a.kind) + 1 || 99) - (ORDER.indexOf(b.kind) + 1 || 99),
  );
}

/** "12 pages, built 3 minutes ago with pdflatex". */
export function headline(report: SubmitReport, now = Date.now()): string {
  const zh = isZh();
  const parts: string[] = [];
  if (report.pages != null) {
    parts.push(zh ? `${report.pages} 页` : `${report.pages} page${report.pages === 1 ? "" : "s"}`);
  }
  if (report.built) {
    const seconds = Math.max(0, Math.round(now / 1000 - report.built));
    if (zh) {
      const ago =
        seconds < 60 ? "刚刚"
        : seconds < 3600 ? `${Math.round(seconds / 60)} 分钟前`
        : seconds < 86400 ? `${Math.round(seconds / 3600)} 小时前`
        : `${Math.round(seconds / 86400)} 天前`;
      parts.push(`${ago}${report.engine ? `由 ${report.engine} ` : ""}编译`);
    } else {
      const ago =
        seconds < 60 ? "just now"
        : seconds < 3600 ? `${Math.round(seconds / 60)} min ago`
        : seconds < 86400 ? `${Math.round(seconds / 3600)} h ago`
        : `${Math.round(seconds / 86400)} d ago`;
      parts.push(`built ${ago}${report.engine ? ` with ${report.engine}` : ""}`);
    }
  }
  return parts.join(zh ? "，" : ", ");
}

/** The lines Copy all puts on the clipboard: what a mail to a co-author
 *  needs and nothing the panel draws for itself. */
export function asText(report: SubmitReport): string {
  return report.findings
    .map((row) => {
      const where = row.file
        ? `${row.file}:${row.line ?? 0}: `
        : row.page
          ? pick(`第 ${row.page} 页：`, `page ${row.page}: `)
          : "";
      return `${where}${row.message}`;
    })
    .join("\n");
}

/** What the record check says it did, under the headline. */
export function recordsSaid(records: { asked: number; unknown: number; failed: number }): string {
  if (isZh()) {
    const parts = [`已向 Crossref 查询 ${records.asked} 个 DOI。`];
    if (records.unknown) {
      parts.push(`其中 ${records.unknown} 个未被收录，无法提供信息。`);
    }
    if (records.failed) {
      parts.push(`有 ${records.failed} 个因网络无响应而未能查询。`);
    }
    return parts.join("");
  }
  const parts = [`Asked Crossref about ${records.asked === 1 ? "one DOI" : `${records.asked} DOIs`}.`];
  if (records.unknown) {
    parts.push(`It does not hold ${records.unknown === 1 ? "one of them" : `${records.unknown} of them`}, so nothing is said about ${records.unknown === 1 ? "it" : "those"}.`);
  }
  if (records.failed) {
    parts.push(`${records.failed === 1 ? "One" : records.failed} could not be asked: the network did not answer.`);
  }
  return parts.join(" ");
}

export default function SubmitPanel({
  onJump,
  onPage,
}: {
  onJump: (file: string, line: number) => void;
  onPage: (page: number) => void;
}) {
  const locale = useLocale();
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const document = useStore((s) => s.activePreview);
  const settings = useStore((s) => s.settings);
  const stamp = useStore((s) => s.pdfStamp);
  const tools = useStore((s) => s.tools);
  // Always shown: the drawer holds it.
  const shown = true;
  const [report, setReport] = useState<SubmitReport | null>(null);
  const [checking, setChecking] = useState(false);
  const [said, setSaid] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);
  const [limitDraft, setLimitDraft] = useState(String(settings.pageLimit || ""));
  const [copied, setCopied] = useState(false);
  // The publishers' records: how many DOIs there are to ask about, and
  // what the asking found, kept beside the report so a re-check after a
  // build does not drop rows that came from the network.
  const [dois, setDois] = useState<number | null>(null);
  const [records, setRecords] = useState<{ asked: number; unknown: number; failed: number; findings: SubmitFinding[] } | null>(null);
  const [asking, setAsking] = useState(false);
  useEffect(() => {
    if (!projectId || !report) return;
    let cancelled = false;
    api.submitRecordsCount(projectId)
      .then((answer) => !cancelled && setDois(answer.dois))
      .catch(() => !cancelled && setDois(null));
    return () => {
      cancelled = true;
    };
  }, [projectId, report]);
  const askRecords = async () => {
    if (!projectId) return;
    setAsking(true);
    try {
      setRecords(await api.submitRecords(projectId));
    } catch (error: any) {
      set({
        error: t(
          `无法查询出版商记录：${error?.message ?? error}`,
          `Could not ask the publishers' records: ${error?.message ?? error}`,
        ),
      });
    } finally {
      setAsking(false);
    }
  };

  useEffect(() => {
    setLimitDraft(String(settings.pageLimit || ""));
  }, [settings.pageLimit]);

  const check = async () => {
    if (!projectId) return;
    setChecking(true);
    setSaid("");
    try {
      setReport(await api.submitCheck(projectId, document));
    } catch (error: any) {
      setReport(null);
      setSaid(error.message);
    } finally {
      setChecking(false);
    }
  };

  // A new build changes the answer, so an open panel that has checked once
  // checks again when the page redraws; a closed one waits to be opened.
  useEffect(() => {
    if (shown && report) void check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stamp]);

  // The venue facts change the list, and the settings sheet or a
  // co-author may have changed them: re-check when they do.
  useEffect(() => {
    if (shown && report) void check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settings.blind, settings.pageLimit, settings.pdfa]);

  const saveLimit = () => {
    if (!projectId) return;
    const value = limitDraft.trim() === "" ? 0 : Number(limitDraft);
    if (!Number.isInteger(value) || value < 0) {
      setLimitDraft(String(settings.pageLimit || ""));
      return;
    }
    if (value === settings.pageLimit) return;
    void api.setProjectSettings(projectId, { pageLimit: value }).catch((error: any) => {
      set({ error: error.message });
    });
  };

  const groups = useMemo(
    () => (report ? grouped([...(records?.findings ?? []), ...report.findings]) : []),
    [report, records],
  );
  const missingTools = tools && (!tools.pdffonts || !tools.pdfimages);

  // The drawer as the page draws it: empty, one sentence and Check;
  // checked, the line with Check again, Copy all and what was read, the
  // two venue facts as lines, then the groups with their counts and the
  // findings on the grid with the severity bar, the message and the
  // place in the mono.
  const facts = (
    <>
      <div className="nx-line">
        <label htmlFor="submit-page-limit">{t("页数限制", "Page limit")}</label>
        <span className="flex-1" />
        <Field
          id="submit-page-limit"
          data-testid="submit-page-limit"
          inputMode="numeric"
          value={limitDraft}
          placeholder={t("无", "none")}
          frameClassName="w-18 !h-7"
          className="text-right"
          onChange={(event) => setLimitDraft(event.target.value.replace(/[^0-9]/g, ""))}
          onBlur={saveLimit}
          onKeyDown={(event) => {
            if (event.key === "Enter") (event.target as HTMLInputElement).blur();
          }}
        />
      </div>
      <div className="nx-line">
        <span>{t("盲审模式", "Blind review")}</span>
        <span className="flex-1" />
        <Switch
          checked={settings.blind}
          data-testid="submit-blind"
          aria-label={t("盲审模式", "Blind review")}
          onChange={(blind) => {
            if (!projectId) return;
            void api.setProjectSettings(projectId, { blind }).catch(
              (error: any) => set({ error: error.message }),
            );
          }}
        />
      </div>
      <div className="nx-line">
        <span>{t("要求 PDF/A", "Wants PDF/A")}</span>
        <span className="flex-1" />
        <Switch
          checked={settings.pdfa}
          data-testid="submit-pdfa"
          aria-label={t("要求 PDF/A", "Wants PDF/A")}
          onChange={(pdfa) => {
            if (!projectId) return;
            void api.setProjectSettings(projectId, { pdfa }).catch(
              (error: any) => set({ error: error.message }),
            );
          }}
        />
      </div>
    </>
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col px-2 pb-1" data-testid="submit-panel">
      <div className="min-h-0 flex-1 overflow-auto" data-testid="submit-body">
        {report ? (
          <div className="nx-line">
            <Button
              variant="ghost"
              size="inline"
              data-testid="submit-check"
              disabled={checking || !projectId}
              onClick={() => void check()}
            >
              {checking ? t("正在检查…", "Checking…") : t("重新检查", "Check again")}
            </Button>
            <Button
              size="inline"
              data-testid="submit-copy-all"
              onClick={() => {
                void navigator.clipboard
                  ?.writeText(asText(report))
                  .then(() => {
                    setCopied(true);
                    window.setTimeout(() => setCopied(false), 1500);
                  })
                  .catch(() => undefined);
              }}
            >
              {copied ? t("已复制", "Copied") : t("复制全部", "Copy all")}
            </Button>
          </div>
        ) : (
          <Empty
            action={
              <Button
                variant="ghost"
                data-testid="submit-check"
                disabled={checking || !projectId}
                onClick={() => void check()}
              >
                {checking ? t("正在检查…", "Checking…") : t("开始检查", "Check")}
              </Button>
            }
          >
            {locale === "zh-CN" ? (
              <>
                读取最近一次编译结果和源码，排查期刊或会议可能退稿的问题：未定义引用、
                <span className="t-code-sm">\today</span>、待办备注、未嵌入字体、低分辨率图片等。
              </>
            ) : (
              <>
                Reads the last build and the sources for what a venue would send back:
                undefined references, a <span className="t-code-sm">\today</span>, a note
                to self, a font that is not embedded, a figure at screen resolution.
              </>
            )}
          </Empty>
        )}
        {report ? (
          // On its own line: beside the two buttons it truncated at the
          // drawer's width, and what was read is worth the whole line.
          <p className="nx-note" data-testid="submit-headline">
            {headline(report) || t("尚无编译结果可供检查", "No build to read")}
          </p>
        ) : null}
        {said ? (
          <p className="nx-note !text-warn" data-testid="submit-said">{said}</p>
        ) : null}
        {report && dois ? (
          records ? (
            <>
              <p className="nx-note" data-testid="submit-records-said">
                {recordsSaid(records)}
              </p>
              {records.failed ? (
                <div className="nx-line">
                  <Button variant="ghost" size="inline" disabled={asking} onClick={() => void askRecords()}>
                    {asking ? t("查询中…", "Asking…") : t("重新查询", "Ask again")}
                  </Button>
                </div>
              ) : null}
            </>
          ) : (
            <>
              <div className="nx-line">
                <Button
                  variant="ghost"
                  size="inline"
                  data-testid="submit-records"
                  disabled={asking}
                  onClick={() => void askRecords()}
                >
                  {asking ? t("查询中…", "Asking…") : t("查询出版商记录", "Ask the publishers' records")}
                </Button>
              </div>
              <p className="nx-note">
                {t(
                  `向 Crossref 查询本文档的 ${dois} 个 DOI，以核查撤稿状态或期刊正式版信息。不会发送其他任何内容。`,
                  `Asks Crossref about this document's ${dois === 1 ? "one DOI" : `${dois} DOIs`}, for a retraction or a journal version. Nothing else is sent.`,
                )}
              </p>
            </>
          )
        ) : null}
        {facts}
        {missingTools ? (
          <p className="nx-note">
            {t(
              "字体与图片分辨率检测需要 poppler-utils 中的 pdffonts 和 pdfimages，本机尚未安装。",
              "Fonts and image resolution need pdffonts and pdfimages, which come with poppler-utils; they are not installed here.",
            )}
          </p>
        ) : null}

        {report && groups.length ? (
          <div data-testid="submit-groups">
            {groups.map((group) => (
              <div key={group.kind} data-kind={group.kind}>
                <div className="nx-group">
                  <span>{group.title}</span>
                  <span className="nx-group-count">{group.rows.length}</span>
                </div>
                <ul>
                  {group.rows.map((row, index) => {
                    const key = `${group.kind}:${row.file ?? ""}:${row.line ?? ""}:${row.page ?? ""}:${index}`;
                    const isOpen = expanded === key;
                    const where = row.file
                      ? `${row.file.split("/").pop()}:${row.line ?? ""}`
                      : row.page ? t(`第 ${row.page} 页`, `p. ${row.page}`) : "";
                    return (
                      <li key={key}>
                        <Pressable
                          className="nx-find"
                          data-testid="submit-row"
                          data-kind={row.kind}
                          data-severity={row.severity}
                          data-open={isOpen || undefined}
                          aria-expanded={isOpen}
                          onClick={() => {
                            setExpanded(isOpen ? null : key);
                            if (row.file && row.line) onJump(row.file, row.line);
                            else if (row.page) onPage(row.page);
                          }}
                        >
                          <span className="nx-find-bar" />
                          <span className="nx-find-text">{row.message}</span>
                          {where ? <span className="nx-find-loc">{where}</span> : <span />}
                          {isOpen && row.explain ? (
                            <span className="nx-find-why">
                              {row.explain.detail}{" "}
                              <b>{t("建议操作：", "What to do:")}</b> {row.explain.fix}
                            </span>
                          ) : null}
                        </Pressable>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
          </div>
        ) : report ? (
          <p className="nx-note" data-testid="submit-clean">
            {t("未发现可能导致退稿的问题。", "Nothing a venue would send back.")}
          </p>
        ) : null}
      </div>
    </div>
  );
}
