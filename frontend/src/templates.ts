import api, { DEFAULT_TEMPLATE, type GuideInfo, type Kind, type TemplateInfo } from "./api";
import { pick } from "./i18n";

export { DEFAULT_TEMPLATE, type GuideInfo, type Kind, type TemplateInfo };

/** Each kind's name on screen, as the list's group headings and the
 *  browser's filter chips, in the order the groups come: XJTU templates,
 *  conferences and academic publishers first, followed by everyday kinds. */
export function kindLabel(kind: Kind): string {
  switch (kind) {
    case "xjtu": return pick("西交模板", "XJTU Templates");
    case "conference": return pick("会议论文", "Conferences");
    case "journal": return pick("学术出版商与期刊", "Publishers and journals");
    case "general": return pick("论文与报告", "Articles and reports");
    case "talk": return pick("演示文稿", "Talks");
    case "letter": return pick("信函与简历", "Letters and CVs");
    case "thesis": return pick("学位论文", "Theses");
  }
}

export const KINDS: { kind: Kind; label: string }[] = [
  { kind: "xjtu", label: "XJTU Templates" },
  { kind: "conference", label: "Conferences" },
  { kind: "journal", label: "Publishers and journals" },
  { kind: "general", label: "Articles and reports" },
  { kind: "talk", label: "Talks" },
  { kind: "letter", label: "Letters and CVs" },
  { kind: "thesis", label: "Theses" },
];

/** Whether a template or a guide matches what was typed: every word has
 *  to appear in its title, venue, class or summary, case regardless, the
 *  projects filter's rule, so `ieee journal` finds the one and not the
 *  conference paper. */
export function matchesTemplate(
  item: { title: string; venue: string; class?: string; summary?: string; name: string },
  query: string,
): boolean {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const haystack = [item.title, item.venue, item.class ?? "", item.summary ?? "", item.name]
    .join("\n")
    .toLowerCase();
  return words.every((word) => haystack.includes(word));
}

export type Group = { kind: Kind; label: string; templates: TemplateInfo[]; guides: GuideInfo[] };

/** The list the browser draws: one group per kind that has anything
 *  left after the query and the chosen kinds, in `KINDS` order, each
 *  template in the server's order and each kind's guides after its
 *  templates.  No chosen kind means every kind. */
export function groupTemplates(
  templates: TemplateInfo[],
  guides: GuideInfo[],
  query: string,
  kinds: ReadonlySet<Kind>,
): Group[] {
  const shown = (kind: Kind) => kinds.size === 0 || kinds.has(kind);
  return KINDS.filter(({ kind }) => shown(kind))
    .map(({ kind }) => ({
      kind,
      label: kindLabel(kind),
      templates: templates.filter((t) => t.kind === kind && matchesTemplate(t, query)),
      guides: guides.filter((g) => g.kind === kind && matchesTemplate(g, query)),
    }))
    .filter((group) => group.templates.length + group.guides.length > 0);
}

/** What the create button says: the one verb when the TeX has what the
 *  template needs, both when TexBang has to install something first. */
export function createLabel(template: TemplateInfo | undefined): string {
  const missing = template?.missing ?? [];
  if (!missing.length) return pick("创建项目", "Create project");
  if (missing.length === 1) return pick(`安装 ${missing[0]} 并创建`, `Install ${missing[0]} and create`);
  return pick(`安装 ${missing.length} 个宏包并创建`, `Install ${missing.length} packages and create`);
}

export async function loadTemplateWithNeeds(
  id: string,
  name = DEFAULT_TEMPLATE,
  onInstalling: (packages: string[] | null) => void = () => undefined,
): Promise<string | null> {
  let missing: string[];
  try {
    missing = (await api.loadTemplate(id, name)).missing ?? [];
  } catch (problem: any) {
    return pick(`模板加载失败：${problem.message}`, `The template did not load: ${problem.message}`);
  }
  return installNeeds(id, missing, onInstalling);
}

export async function installNeeds(
  id: string,
  missing: string[],
  onInstalling: (packages: string[] | null) => void = () => undefined,
): Promise<string | null> {
  if (!missing.length) return null;
  const named = missing.join(", ");
  onInstalling(missing);
  try {
    const result = await api.texInstallAll(id, missing);
    return result.ok ? null : pick(`${named} 安装失败：${result.err}`, `${named} did not install: ${result.err}`);
  } catch (problem: any) {
    return pick(`${named} 安装失败：${problem.message}`, `${named} did not install: ${problem.message}`);
  } finally {
    onInstalling(null);
  }
}
