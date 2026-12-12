import { useLayoutEffect } from "react";
import { expect, it } from "vitest";
import { mount } from "../ui/mount";
import { useHtmlBookmark } from "./html-bookmarks";
import type { HtmlBookmark } from "./html-place";

it("keeps recent papers independent by path, project and reader window", () => {
  let active: HtmlBookmark = {};
  function Reader({ project = "one", path = "main.tex" }) {
    const bookmark = useHtmlBookmark(project, path);
    useLayoutEffect(() => { active = bookmark; });
    return null;
  }
  const ui = mount(<Reader />);
  const main = active;
  main.zoom = 1.5;
  ui.rerender(<Reader path="extra.tex" />);
  expect(active).toEqual({});
  const extra = active;
  ui.rerender(<Reader />);
  expect(active).toBe(main);
  const second = mount(<Reader />);
  expect(active).not.toBe(main);
  expect(active.zoom).toBeUndefined();
  second.unmount();
  for (let n = 0; n < 40; n++) {
    ui.rerender(<Reader path={n + ".tex"} />);
    ui.rerender(<Reader />);
    expect(active).toBe(main);
  }
  ui.rerender(<Reader path="extra.tex" />);
  expect(active).not.toBe(extra);
  ui.rerender(<Reader project="two" />);
  expect(active.zoom).toBeUndefined();
  ui.rerender(<Reader />);
  expect(active).not.toBe(main);
  ui.unmount();
});
