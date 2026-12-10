import { act } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from "vitest";
import { applyAppearance, DEFAULTS } from "../appearance";
import { applyLocale } from "../i18n";
import { DARK_PRESETS, LIGHT_PRESETS, THEME_PRESETS } from "../themes";
import { mount } from "../ui/mount";
import TopRightControls from "./TopRightControls";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mounted: { unmount: () => void } | null = null;

beforeAll(async () => {
  await import("./ThemeGallery");
});

async function waitForPopover(): Promise<HTMLElement> {
  return vi.waitFor(async () => {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    const el = document.querySelector<HTMLElement>('[data-testid="theme-popover"]');
    if (!el) throw new Error("theme-popover not yet mounted");
    return el;
  });
}

beforeEach(() => {
  localStorage.clear();
  applyAppearance(DEFAULTS);
  applyLocale("zh-CN");
});

afterEach(() => {
  mounted?.unmount();
  mounted = null;
});

describe("TopRightControls theme switcher", () => {
  test("opens the 16-theme gallery with 12 light and 4 dark pure-HTML WebUI thumbnails", async () => {
    mounted = mount(<TopRightControls />);

    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="theme-switcher"]')!;
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    await act(async () => {
      trigger.click();
    });
    const popover = await waitForPopover();

    expect(popover.getAttribute("role")).toBe("dialog");
    expect(trigger.getAttribute("aria-expanded")).toBe("true");

    const lightGrid = popover.querySelector('[data-testid="theme-grid-light"]')!;
    const darkGrid = popover.querySelector('[data-testid="theme-grid-dark"]')!;
    expect(lightGrid.querySelectorAll(".nx-theme-card")).toHaveLength(LIGHT_PRESETS.length);
    expect(darkGrid.querySelectorAll(".nx-theme-card")).toHaveLength(DARK_PRESETS.length);

    for (const preset of THEME_PRESETS) {
      const thumb = popover.querySelector<HTMLElement>(`[data-testid="theme-thumb-${preset.id}"]`)!;
      expect(thumb, preset.id).not.toBeNull();
      expect(thumb.classList.contains(`nx-theme-${preset.mode}`)).toBe(true);
      expect(thumb.classList.contains(`nx-preset-${preset.id}`)).toBe(true);
      expect(thumb.querySelector(".nx-mini-top")).not.toBeNull();
      expect(thumb.querySelector(".nx-mini-rail")).not.toBeNull();
      expect(thumb.querySelector(".nx-mini-drawer")).not.toBeNull();
      expect(thumb.querySelector(".nx-mini-editor")).not.toBeNull();
      expect(thumb.querySelector(".nx-mini-pdf")).not.toBeNull();
      expect(thumb.querySelector(".nx-mini-chat")).not.toBeNull();
    }
  });

  test("switches both light and dark presets immediately and persists them", async () => {
    mounted = mount(<TopRightControls />);

    await act(async () => {
      document.querySelector<HTMLButtonElement>('[data-testid="theme-switcher"]')!.click();
    });
    await waitForPopover();

    const celadonCard = document.querySelector<HTMLButtonElement>('[data-testid="theme-card-celadon-white"]')!;
    await act(async () => {
      celadonCard.click();
    });

    expect(document.documentElement.dataset.theme).toBe("light");
    expect(document.documentElement.dataset.preset).toBe("celadon-white");
    expect(localStorage.getItem("texbang.preset")).toBe("celadon-white");
    expect(celadonCard.getAttribute("aria-pressed")).toBe("true");

    const plumCard = document.querySelector<HTMLButtonElement>('[data-testid="theme-card-plum-nebula"]')!;
    await act(async () => {
      plumCard.click();
    });

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.documentElement.dataset.preset).toBe("plum-nebula");
    expect(localStorage.getItem("nexttex.theme")).toBe("dark");
    expect(localStorage.getItem("texbang.preset")).toBe("plum-nebula");
    expect(plumCard.getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelector('[data-testid="theme-active-name"]')?.textContent).toBe("星夜石墨");

    // Toggle top-right language switcher to English and verify reactive update.
    const langBtn = document.querySelector<HTMLButtonElement>('[data-testid="lang-switcher"]')!;
    expect(langBtn.textContent).toContain("中文");
    await act(async () => {
      langBtn.click();
    });
    expect(document.documentElement.lang).toBe("en");
    expect(langBtn.textContent).toContain("EN");
    expect(document.querySelector('[data-testid="theme-active-name"]')?.textContent).toBe("Plum Nebula");
  });

  test("closes on Escape and never bubbles clicks into parent header fold handlers", async () => {
    const parentClick = vi.fn();
    mounted = mount(
      <div onClick={parentClick}>
        <TopRightControls compact />
      </div>,
    );

    await act(async () => {
      document.querySelector<HTMLButtonElement>('[data-testid="theme-switcher"]')!.click();
    });
    await waitForPopover();
    expect(parentClick).not.toHaveBeenCalled();

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    expect(document.querySelector('[data-testid="theme-popover"]')).toBeNull();
  });
});
