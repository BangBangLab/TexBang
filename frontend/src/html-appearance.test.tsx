import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULTS, applyAppearance, syncInterfaceTheme } from "./appearance";
import { chooseHtmlTheme, useHtmlAppearance, websiteThemeUrl } from "./html-appearance";
import { mount } from "./ui/mount";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Reader() {
  const { preference, theme } = useHtmlAppearance();
  return <output>{preference}/{theme}</output>;
}

let root: ReturnType<typeof mount>;
beforeEach(() => {
  localStorage.clear();
  applyAppearance(DEFAULTS);
  window.addEventListener("storage", syncInterfaceTheme);
});
afterEach(() => {
  root?.unmount();
  vi.restoreAllMocks();
  chooseHtmlTheme("auto");
  window.removeEventListener("storage", syncInterfaceTheme);
});

describe("HTML appearance", () => {
  it("follows the applied interface until the reader chooses a fixed theme", () => {
    root = mount(<Reader />);
    expect(root.container.textContent).toBe("auto/dark");
    act(() => applyAppearance({ ...DEFAULTS, theme: "light" }));
    expect(root.container.textContent).toBe("auto/light");
    act(() => chooseHtmlTheme("light"));
    act(() => applyAppearance(DEFAULTS));
    expect(root.container.textContent).toBe("light/light");
    expect(localStorage.getItem("nexttex.html.theme")).toBe("light");
  });

  it("accepts a theme chosen in another tab and reacts when web storage is cleared", () => {
    root = mount(<Reader />);
    act(() => {
      localStorage.setItem("nexttex.html.theme", "dark");
      window.dispatchEvent(new StorageEvent("storage", { key: "nexttex.html.theme" }));
      localStorage.setItem("nexttex.theme", "light");
      window.dispatchEvent(new StorageEvent("storage", { key: "nexttex.theme" }));
    });
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(root.container.textContent).toBe("dark/dark");
    act(() => chooseHtmlTheme("auto"));
    expect(root.container.textContent).toBe("auto/light");
    act(() => {
      localStorage.clear();
      window.dispatchEvent(new StorageEvent("storage", { key: null }));
    });
    expect(root.container.textContent).toBe("auto/dark");
  });

  it("keeps the local choice usable when persistence is blocked", () => {
    root = mount(<Reader />);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("Storage is disabled"); });
    act(() => chooseHtmlTheme("light"));
    expect(root.container.textContent).toBe("light/light");
  });

  it("keeps existing URL options and anchors and selects the offline system theme", () => {
    expect(websiteThemeUrl("/book/index.html?v=12#S1", "light", true)).toBe("/book/index.html?v=12&embed=1&theme=light#S1");
    expect(websiteThemeUrl("/book/website.zip?theme=dark", "auto")).toBe("/book/website.zip?theme=auto");
  });
});
