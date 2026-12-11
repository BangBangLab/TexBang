import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { applyLocale } from "./i18n";
import { createLabel, groupTemplates, matchesTemplate, type GuideInfo, type TemplateInfo } from "./templates";

beforeEach(() => applyLocale("en"));
afterEach(() => applyLocale("zh-CN"));

const t = (name: string, kind: TemplateInfo["kind"], extra: Partial<TemplateInfo> = {}): TemplateInfo => ({
  name, kind, title: name, venue: "", summary: "", class: "", source: "", missing: [], ...extra,
});
const TEMPLATES = [
  t("xjtu-course-report", "xjtu", { title: "西交课程报告模板", class: "ctexart" }),
  t("neurips", "conference", { title: "NeurIPS", venue: "CCF-A AI · Neural Information Processing Systems", class: "neurips_2026" }),
  t("acm", "conference", { title: "ACM paper", venue: "CCF-A ACM", class: "acmart" }),
  t("ieee-conference", "conference", { title: "IEEE conference paper", venue: "CCF-A IEEE", class: "IEEEtran" }),
  t("ieee-journal", "journal", { title: "IEEE journal article", venue: "IEEE journals", class: "IEEEtran" }),
  t("basic", "general", { title: "An article" }),
  t("beamer", "talk", { title: "A talk" }),
];
const GUIDES: GuideInfo[] = [
  { name: "sample-guide", title: "Sample venue", kind: "conference", venue: "Sample Proceedings", official: "https://example.org", steps: ["Get it."] },
];

describe("the template browser's list", () => {
  it("groups by kind, placing XJTU templates, conferences and publishers first", () => {
    const groups = groupTemplates(TEMPLATES, GUIDES, "", new Set());
    expect(groups.map((g) => g.label)).toEqual([
      "XJTU Templates",
      "Conferences",
      "Publishers and journals",
      "Articles and reports",
      "Talks",
    ]);
    const conferences = groups[1];
    expect(conferences.templates.map((x) => x.name)).toEqual(["neurips", "acm", "ieee-conference"]);
    expect(conferences.guides.map((x) => x.name)).toEqual(["sample-guide"]);
  });

  it("needs every word typed, in the title, the venue or the class", () => {
    expect(groupTemplates(TEMPLATES, GUIDES, "ieee journal", new Set()).flatMap((g) => g.templates.map((x) => x.name)))
      .toEqual(["ieee-journal"]);
    expect(matchesTemplate(TEMPLATES[2], "acmart")).toBe(true);
    expect(matchesTemplate(GUIDES[0], "proceedings")).toBe(true);
    expect(groupTemplates(TEMPLATES, GUIDES, "nothing like it", new Set())).toEqual([]);
  });

  it("narrows to the chosen kinds, and to every kind when none is chosen", () => {
    const groups = groupTemplates(TEMPLATES, GUIDES, "", new Set(["journal", "talk"]));
    expect(groups.map((g) => g.kind)).toEqual(["journal", "talk"]);
  });
});

describe("the create button", () => {
  it("names the one verb when nothing is missing, or when nobody can tell", () => {
    expect(createLabel(TEMPLATES[5])).toBe("Create project");
    expect(createLabel({ ...TEMPLATES[2], missing: null })).toBe("Create project");
    expect(createLabel(undefined)).toBe("Create project");
  });

  it("names the install too when the TeX lacks the class", () => {
    expect(createLabel({ ...TEMPLATES[2], missing: ["acmart"] })).toBe("Install acmart and create");
    expect(createLabel({ ...TEMPLATES[2], missing: ["acmart", "totpages"] })).toBe("Install 2 packages and create");
  });
});
