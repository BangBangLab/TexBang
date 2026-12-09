import api, { type SubmissionField } from "../api";
import { copyText } from "../copy-path";
import { loadKatex } from "./katex-load";

async function prepare(projectId: string, document: string, field: SubmissionField, signal: AbortSignal) {
  const { text, formulas } = await api.submissionText(projectId, document, field, signal);
  if (text === null) throw new Error(`No ${field} found in this document.`);
  if (formulas.length) {
    const katex = await loadKatex();
    for (const [index, { tex, display }] of formulas.entries()) {
      try {
        katex.renderToString(tex, { displayMode: display, macros: {}, throwOnError: true, trust: false, strict: "ignore" });
      } catch (error) {
        const detail = error instanceof Error ? ` ${error.message}` : "";
        throw new Error(`Could not render abstract formula ${index + 1} with standard LaTeX math.${detail}`);
      }
    }
  }
  signal.throwIfAborted();
  return text;
}

async function writeFromClick(text: Promise<string>): Promise<boolean> {
  if (!navigator.clipboard?.write || typeof ClipboardItem === "undefined") return false;
  // WebKit ties the write to the click. The bytes can arrive after conversion.
  const data = text.then((value) => new Blob([value], { type: "text/plain" }));
  void data.catch(() => {});
  try {
    await navigator.clipboard.write([new ClipboardItem({ "text/plain": data })]);
    return true;
  } catch {
    return false;
  }
}

export async function copySubmission(projectId: string, document: string, field: SubmissionField, signal: AbortSignal) {
  const ready = prepare(projectId, document, field, signal);
  const writing = writeFromClick(ready);
  const text = await ready;
  const written = await writing;
  signal.throwIfAborted();
  return { text, copied: written || await copyText(text) };
}
