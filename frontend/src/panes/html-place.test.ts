import { describe, expect, it, vi } from "vitest";
import { transferHtmlPlace } from "./html-place";

function paper(html: string, scrollTop = 0, height = 3_000) {
  const doc = document.implementation.createHTMLDocument();
  doc.body.innerHTML = html;
  const scrollTo = vi.fn();
  Object.defineProperties(doc.documentElement, {
    scrollTop: { value: scrollTop }, scrollHeight: { value: height }, clientHeight: { value: 600 },
    clientWidth: { value: 800 }, scrollLeft: { value: 3 }, scrollTo: { value: scrollTo },
  });
  const hit = vi.fn((): Element | null => null);
  Object.defineProperty(doc, "elementFromPoint", { value: hit });
  function at(selector: string, top: number) {
    const element = doc.querySelector(selector)!;
    vi.spyOn(element, "getBoundingClientRect").mockReturnValue(new DOMRect(0, top, 600, 48));
    return element;
  }
  return { doc, hit, at, scrollTo };
}

describe("HTML reading position across paper builds", () => {
  it("keeps the viewport offset even when content before the same paragraph grows", () => {
    const html = '<div id="S1.p7"><p>Methods and measurements.</p></div>';
    const old = paper(html, 820), next = paper(html, 90);
    old.hit.mockReturnValue(old.at("p", -12));
    next.at("p", 980);
    const search = vi.spyOn(next.doc, "querySelectorAll");
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenCalledWith({ top: 1082, left: 3, behavior: "instant" });
    expect(search).not.toHaveBeenCalled();
  });

  it("finds the exact writing when a newly inserted section reuses its ID and much of its text", () => {
    const prose = (number: string) => `The measurement in run ${number} is shown in the table. The setup and distances remain identical across all the experimental conditions.`;
    const old = paper(`<div id="S2.p5"><p>${prose("twenty")}</p></div>`, 700);
    const next = paper(`<div id="S2.p5"><p>${prose("seven")}</p></div><div id="S3.p5"><p>${prose("twenty")}</p></div>`);
    old.hit.mockReturnValue(old.at("p", 18));
    next.at("div:first-child p", 650);
    next.at("div:last-child p", 1300);
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 1282 }));
  });

  it("reads the nearby visible paragraph when sample points are in the margins of a numbered section", () => {
    const old = paper('<article><section id="S8"><h2>Results</h2><p id="S8.p1">River observation 8.</p><p>More evidence.</p></section></article>', 3993, 7938);
    const next = paper('<section id="S8"><p id="S8.p1">River observation 7.</p></section><section id="S9"><p>River observation 8.</p><p>More evidence.</p></section>', 0, 9228);
    old.hit.mockReturnValue(old.doc.getElementById("S8"));
    old.at("h2", -125);
    old.at("p", 31);
    old.at("p:last-child", 272);
    next.at("#S8 p", 4700);
    next.at("#S9 p", 5314);
    next.at("#S9 p:last-child", 5555);
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 5283 }));
  });

  it("recognizes an edited, unlabelled paragraph by surviving text", () => {
    const text = "坐标与测量结果。".repeat(24);
    const old = paper(`<p>Before revision. ${text} These are the final observations.</p>`, 710);
    const next = paper(`<p>Other paragraph</p><p>Rewritten introduction. ${text} These are the final observations.</p>`);
    old.hit.mockReturnValue(old.at("p", -40));
    next.at("p:last-child", 820);
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 860 }));
  });

  it("uses another visible paragraph if the first one was removed", () => {
    const old = paper("<p>Removed paragraph.</p><p>Surviving paragraph.</p>", 600);
    const next = paper("<p>Surviving paragraph.</p>");
    old.hit.mockReturnValueOnce(old.at("p", 0)).mockReturnValue(old.at("p:last-child", 195));
    next.at("p", 1400);
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 1205 }));
  });

  it("keeps an author-named anchor after a complete rewrite and clamps to the shorter paper", () => {
    const old = paper('<p id="methods">Before.</p>', 1100);
    const next = paper('<p id="methods">Completely revised.</p>', 0, 800);
    old.hit.mockReturnValue(old.at("p", 20));
    next.at("p", 350);
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 200 }));
  });

  it("uses the scrollable fraction if no content survives, and leaves the beginning at the beginning", () => {
    const old = paper('<p id="S1.p8">Removed.</p>', 1200);
    const next = paper('<p id="S1.p8">Unrelated.</p>', 30, 1800);
    old.hit.mockReturnValue(old.at("p", 0));
    next.at("p", 980);
    transferHtmlPlace(old.doc, next.doc);
    expect(next.scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ top: 600 }));
    transferHtmlPlace(paper("<p>At the beginning</p>").doc, next.doc);
    expect(next.scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ top: 0 }));
  });
});
