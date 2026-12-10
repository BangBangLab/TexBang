import { useEffect, useMemo, useRef, useState } from "react";
import api, { type SubmissionField } from "../api";
import { pick, usePick } from "../i18n";
import { useStore, type DocBuild } from "../store";
import { ChipButton, Input, TextArea } from "../ui/controls";
import { EXPORTS, download, downloadExport, downloadPdf, downloadSource, downloadZip, stemOf } from "../chrome";
import { keep, recallText } from "../remember";
import { useHtmlAppearance, websiteThemeUrl, type HtmlTheme } from "../html-appearance";
import type { Theme } from "../appearance";
import PdfSplitPanel from "./PdfSplitPanel";
import { copySubmission } from "./submission-copy";

const submissionFields = { title: "Title", abstract: "Abstract" } as const;
type SubmissionFeedback = { projectId: string; path: string; field: SubmissionField } & (
  | { state: "pending" | "copied" }
  | { state: "manual"; text: string }
  | { state: "error"; message: string }
);

/** The Download drawer: every copy the project can give, in one place.
 *
 *  It was a menu under a button in the title bar, and the writer asked
 *  for it on the bar: "make the download button ... a part of the side
 *  launcher", and "have the download drawer auto populate with the docs
 *  as they are created".  As the direction page draws it: the whole
 *  project with its file count and size and a .zip chip; then Documents,
 *  one block per document with its name, a line saying how many pages it
 *  has and how long it took, or that it is not built yet, and a chip per
 *  format.  A document is every .tex with a \\documentclass of its own,
 *  from the store's `previews` and `candidates`, which the tree's scan
 *  keeps current, so a new one appears as soon as it is saved.  Word,
 *  HTML and Markdown come through pandoc and are offered only where the
 *  machine has it.  A document that has not been built yet has its chips
 *  waiting, outlined, since the PDF does not exist and the exports read
 *  the same source a build would; previewing it builds it.
 */
export default function DownloadPanel() {
  const t = usePick();
  const projectId = useStore((s) => s.projectId) ?? "";
  const previews = useStore((s) => s.previews);
  const candidates = useStore((s) => s.candidates);
  const builds = useStore((s) => s.builds);
  const tree = useStore((s) => s.tree);
  const pandoc = useStore((s) => s.tools?.pandoc === true);
  const { preference, theme } = useHtmlAppearance();
  const documents = useMemo(
    () => [...previews, ...candidates.filter((path) => !previews.includes(path))],
    [previews, candidates],
  );
  const whole = useMemo(() => countFiles(tree), [tree]);
  // Whether a source bundle leaves its comments behind, on this computer.
  const [strip, setStrip] = useState(() => recallText("nexttex.stripComments") === "yes");
  const [submission, setSubmission] = useState<SubmissionFeedback | null>(null);
  const pending = useRef<AbortController | null>(null);
  const copyBusy = submission?.projectId === projectId && submission.state === "pending";

  useEffect(() => () => {
    pending.current?.abort();
    pending.current = null;
  }, [projectId]);

  async function copy(path: string, field: SubmissionField) {
    if (!projectId || pending.current) return;
    const request = new AbortController();
    pending.current = request;
    const target = { projectId, path, field };
    setSubmission({ ...target, state: "pending" });
    try {
      const { copied, text } = await copySubmission(projectId, path, field, request.signal);
      if (!request.signal.aborted) setSubmission(copied ? { ...target, state: "copied" } : { ...target, state: "manual", text });
    } catch (error) {
      if (!request.signal.aborted) setSubmission({
        ...target,
        state: "error",
        message: error instanceof Error
          ? error.message
          : t(`无法复制${field === "title" ? "标题" : "摘要"}。`, `Could not copy the ${field}.`),
      });
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }

  return (
    <div className="nx-download-panel" data-testid="download-panel">
      <div className="nx-doc" data-testid="download-row">
        <div className="nx-doc-name">
          <span className="nx-doc-title">{t("整个项目", "Whole project")}</span>
          {whole.files ? (
            <span className="nx-doc-meta">
              {t(
                `${whole.files} 个文件${whole.bytes ? `，${sizeOf(whole.bytes)}` : ""}`,
                `${whole.files} ${whole.files === 1 ? "file" : "files"}${whole.bytes ? `, ${sizeOf(whole.bytes)}` : ""}`,
              )}
            </span>
          ) : null}
        </div>
        <div className="nx-doc-chips">
          <ChipButton
            title={t("将整个项目打包为 ZIP 下载", "The whole project as a zip")}
            data-testid="download-zip"
            tone="surface"
            onClick={() => projectId && void downloadZip(projectId)}
          >
            .zip
          </ChipButton>
        </div>
      </div>
      {documents.length ? <div className="nx-drawer-label">{t("文档", "Documents")}</div> : null}
      <div>
        {documents.map((path) => {
          const build: DocBuild | undefined = builds[path];
          const built = Boolean(build?.result?.pdf || build?.pdfStamp);
          const feedback = submission?.projectId === projectId && submission.path === path ? submission : null;
          return (
            <div key={projectId + "/" + path} className="nx-doc" data-testid="download-row" data-document={path} data-built={built ? "true" : undefined}>
              <div className="nx-doc-name" title={path}>
                <span className="nx-doc-title">{stemOf(path)}</span>
                <span className="nx-doc-meta">{buildWords(build)}</span>
              </div>
              <div className="nx-doc-chips">
                <ChipButton
                  title={
                    built
                      ? t(`下载 ${path} 的完整 PDF`, `Download the complete PDF for ${path}`)
                      : t("请先预览此文档以完成编译", "Preview this document to build it first")
                  }
                  aria-label={t(`下载 ${path} 的完整 PDF`, `Download complete PDF for ${path}`)}
                  data-testid="download-pdf"
                  data-document={path}
                  tone="surface"
                  disabled={!built}
                  onClick={() => projectId && void downloadPdf(projectId, path)}
                >
                  .pdf
                </ChipButton>
                <WebsiteExport key={projectId + "/" + path} projectId={projectId} path={path}
                  preference={preference} theme={theme} />
                {pandoc
                  ? EXPORTS.map((entry) => (
                      <ChipButton
                        key={entry.format}
                        title={
                          built
                            ? t(`将 ${path} 导出为 ${entry.says}`, `${path} as ${entry.says}`)
                            : t("请先预览此文档以完成编译", "Preview this document to build it first")
                        }
                        data-testid="download-export"
                        data-document={path}
                        data-format={entry.format}
                        tone="surface"
                        disabled={!built}
                        onClick={() => projectId && void downloadExport(projectId, path, entry.format)}
                      >
                        {entry.suffix}
                      </ChipButton>
                    ))
                  : null}
                <ChipButton
                  title={
                    built
                      ? t(`打包 ${path} 引用的源文件及最近一次编译的 .bbl`, `What ${path} reads, with the .bbl of its last build, as a zip`)
                      : t("请先预览此文档以完成编译", "Preview this document to build it first")
                  }
                  data-testid="download-source"
                  data-document={path}
                  tone="surface"
                  disabled={!built}
                  onClick={() => projectId && void downloadSource(projectId, path, strip)}
                >
                  {t("源码包", "source")}
                </ChipButton>
                {(["title", "abstract"] as const).map((field) => (
                  <ChipButton
                    key={field}
                    title={
                      field === "abstract"
                        ? t("将摘要复制为含 LaTeX 数学公式的 Markdown", "Copy the abstract as Markdown with LaTeX math")
                        : t("将标题复制为纯文本", "Copy the title as plain text")
                    }
                    aria-label={t(
                      `复制 ${path} 的${field === "title" ? "标题" : "摘要"}`,
                      `Copy ${submissionFields[field]} for ${path}`,
                    )}
                    data-testid={`copy-${field}`}
                    tone="surface"
                    disabled={copyBusy || !projectId}
                    onClick={() => void copy(path, field)}
                  >
                    {field === "title" ? t("复制标题", "Copy Title") : t("复制摘要", "Copy Abstract")}
                  </ChipButton>
                ))}
                {feedback ? <SubmissionStatus feedback={feedback} /> : null}
              </div>
              <PdfSplitPanel projectId={projectId} path={path} />
            </div>
          );
        })}
        {documents.length ? (
          <label className="nx-line gap-1.5 text-ink-2">
            <Input
              type="checkbox"
              data-testid="download-strip-comments"
              checked={strip}
              onChange={(event) => {
                setStrip(event.target.checked);
                keep("nexttex.stripComments", event.target.checked ? "yes" : "no");
              }}
            />
            <span>{t("导出源码时移除注释", "Strip comments from the source")}</span>
          </label>
        ) : null}
      </div>
      <p className="nx-note">
        {t(
          `每个包含独立 \\documentclass 的 .tex 文件都会作为文档显示；新建文件保存后会立即出现在此处。${pandoc ? "Word、HTML 和 Markdown 导出由 pandoc 提供。" : ""}源码包包含文档引用的全部文件及最近一次编译生成的 .bbl 文件。`,
          `Every .tex with a \\documentclass of its own is a document; a new one appears here as soon as it is saved.${pandoc ? " Word, HTML and Markdown come through pandoc." : ""} The source is what the document reads, with the .bbl of its last build.`,
        )}
      </p>
    </div>
  );
}

function SubmissionStatus({ feedback }: { feedback: SubmissionFeedback }) {
  const t = usePick();
  const field = submissionFields[feedback.field];
  const fieldZh = feedback.field === "title" ? "标题" : "摘要";
  switch (feedback.state) {
    case "pending": return <span role="status" className="t-meta">{t(`正在准备${fieldZh}…`, `Preparing ${feedback.field}…`)}</span>;
    case "copied": return <span role="status" className="t-meta">{t(`已复制${fieldZh}。`, `${field} copied.`)}</span>;
    case "error": return <span role="alert" className="t-meta text-error">{feedback.message}</span>;
    case "manual": return <>
      <span role="status" className="t-meta">
        {t(`剪贴板不可用，请手动选中${fieldZh}进行复制。`, `Clipboard unavailable. Select the ${feedback.field} to copy it.`)}
      </span>
      <TextArea
        aria-label={t(`待复制的${fieldZh}`, `${field} to copy`)}
        className="nx-textarea t-meta w-full min-w-0"
        rows={feedback.field === "title" ? 2 : 5}
        value={feedback.text}
        readOnly
        onFocus={(event) => event.currentTarget.select()}
      />
    </>;
  }
}

function WebsiteExport({ projectId, path, preference, theme }: {
  projectId: string; path: string; preference: HtmlTheme; theme: Theme;
}) {
  const t = usePick();
  const [busy, setBusy] = useState(false);
  const [output, setOutput] = useState<Awaited<ReturnType<typeof api.buildWebsite>> | null>(null);
  const [error, setError] = useState("");

  async function build() {
    setBusy(true);
    setError("");
    try {
      setOutput(await api.buildWebsite(projectId, path));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("HTML 构建失败。", "HTML build failed."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <ChipButton tone="surface" data-testid="build-website" disabled={busy || !projectId}
        title={t(`使用 ar5ivist 构建 ${path}`, `Build ${path} with ar5ivist`)} onClick={build}>
        {busy ? t("正在构建 HTML…", "Building HTML…") : t("构建 HTML", "Build HTML")}
      </ChipButton>
      {output ? (
        <>
          <a className="nx-chip px-2 underline" href={websiteThemeUrl(output.preview, theme)} target="_blank" rel="noopener noreferrer">
            {t("打开 HTML", "Open HTML")}
          </a>
          <ChipButton tone="surface" onClick={() => void download(websiteThemeUrl(output.archive, preference), "website.zip", t("HTML 网站压缩包", "the HTML website"))}>
            {t("HTML 压缩包", "HTML ZIP")}
          </ChipButton>
          {output.warnings ? <span role="status" className="t-meta">{output.warnings}</span> : null}
        </>
      ) : null}
      {error ? <span role="alert" className="t-meta whitespace-pre-wrap text-error">{error}</span> : null}
    </>
  );
}

/** "12 pages, built 0.7 s", or what is true instead. */
function buildWords(build: DocBuild | undefined): string {
  if (!build) return pick("尚未编译", "not built yet");
  if (build.compiling && !build.result) return pick("正在编译", "building");
  const result = build.result;
  if (!result) return pick("尚未编译", "not built yet");
  const pagesEn = result.pages ? `${result.pages} ${result.pages === 1 ? "page" : "pages"}, ` : "";
  const pagesZh = result.pages ? `${result.pages} 页，` : "";
  if (result.outcome !== "ok" && !result.pdf) return pick(`${pagesZh}编译失败`, `${pagesEn}build failed`);
  return pick(`${pagesZh}耗时 ${(result.durationMs / 1000).toFixed(1)} 秒`, `${pagesEn}built ${(result.durationMs / 1000).toFixed(1)} s`);
}

function countFiles(tree: { type: string; size?: number; children?: any[] } | null): { files: number; bytes: number } {
  let files = 0;
  let bytes = 0;
  const walk = (node: { type: string; size?: number; children?: any[] }) => {
    if (node.type === "file") {
      files += 1;
      bytes += node.size ?? 0;
      return;
    }
    for (const child of node.children ?? []) walk(child);
  };
  if (tree) walk(tree);
  return { files, bytes };
}

/** "18 MB", "412 kB": one figure, since the line is a glance. */
function sizeOf(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(bytes >= 10_000_000 ? 0 : 1)} MB`;
  if (bytes >= 1000) return `${Math.round(bytes / 1000)} kB`;
  return `${bytes} B`;
}
