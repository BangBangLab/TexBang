import type { PdfCut, PdfSplitManifest, PdfSplitRow, PdfSplitSettings } from "../api";

/** The server evaluates the same small grammar on the published snapshot. This
 * preview also answers while a writer is editing a check against a known range. */
export function pageCheck(expression: string, pages: number | null): PdfSplitRow["status"] {
  const source = expression.trim();
  if (!source) return "off";
  if (source.length > 256) return "invalid";
  let passed = false;
  for (const alternative of source.split(",")) {
    let group = true;
    for (const item of alternative.split("&")) {
      const term = item.trim();
      const range = /^([0-9]{1,9})\s*~\s*([0-9]{1,9})$/.exec(term);
      if (range) {
        const low = Number(range[1]), high = Number(range[2]);
        if (low > high) return "invalid";
        group &&= pages !== null && low <= pages && pages <= high;
        continue;
      }
      const comparison = /^(<=|>=|<|>|=)?\s*([0-9]{1,9})$/.exec(term);
      if (!comparison) return "invalid";
      const count = Number(comparison[2]);
      const matches = pages !== null && (
        comparison[1] === "<" ? pages < count : comparison[1] === "<=" ? pages <= count :
        comparison[1] === ">" ? pages > count : comparison[1] === ">=" ? pages >= count : pages === count
      );
      group &&= matches;
    }
    passed ||= group;
  }
  return pages === null ? "unknown" : passed ? "pass" : "fail";
}

export function checksOf(settings: PdfSplitSettings): Record<string, string> {
  return settings.checks ?? (settings.bodyLimit > 0 ? { first: "<=" + settings.bodyLimit } : {});
}

export function cutOf(kind: PdfCut["kind"], id: string, enabled = true): PdfCut {
  if (kind === "page") return { id, kind, after: 0, enabled };
  if (kind === "marker") return { id, kind, marker: "", enabled };
  return { id, kind, enabled };
}

export function hasBoundary(cut: PdfCut) {
  return cut.kind !== "page" || cut.after !== 0;
}

export function partForRow(report: PdfSplitManifest, id: string) {
  const row = report.rows?.find((entry) => entry.id === id);
  return report.parts.find((part) => part.id === row?.partId);
}
