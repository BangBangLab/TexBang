import { beforeEach, describe, expect, test } from "vitest";
import {
  applyLocale,
  currentLocale,
  DEFAULT_LOCALE,
  LOCALE_STORAGE_KEY,
  pick,
  storedLocale,
  syncLocale,
  toggleLocale,
} from "./index";
import { CORE_MESSAGES, tCore } from "./core";

function placeholdersOf(text: string): string[] {
  return [...text.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
}

beforeEach(() => {
  localStorage.clear();
  applyLocale(DEFAULT_LOCALE);
});

describe("TexBang i18n runtime", () => {
  test("defaults to Simplified Chinese (zh-CN) when storage is empty", () => {
    localStorage.clear();
    expect(DEFAULT_LOCALE).toBe("zh-CN");
    expect(storedLocale()).toBe("zh-CN");
    expect(currentLocale()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
  });

  test("toggles between zh-CN and en, persists to localStorage, and updates <html lang>", () => {
    expect(pick("中文", "English")).toBe("中文");

    const next = toggleLocale();
    expect(next).toBe("en");
    expect(currentLocale()).toBe("en");
    expect(storedLocale()).toBe("en");
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(pick("中文", "English")).toBe("English");

    expect(toggleLocale()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(pick("中文", "English")).toBe("中文");
  });

  test("synchronizes locale changes across browser tabs via StorageEvent", () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, "en");
    syncLocale(new StorageEvent("storage", { key: LOCALE_STORAGE_KEY, newValue: "en" }));
    expect(currentLocale()).toBe("en");
    expect(document.documentElement.lang).toBe("en");

    localStorage.setItem(LOCALE_STORAGE_KEY, "zh-CN");
    syncLocale(new StorageEvent("storage", { key: LOCALE_STORAGE_KEY, newValue: "zh-CN" }));
    expect(currentLocale()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
  });

  test("interpolates variables cleanly in both locales", () => {
    expect(tCore("theme.switch", { name: "杏桃青瓷" }, "zh-CN")).toBe("切换主题（当前：杏桃青瓷）");
    expect(tCore("theme.switch", { name: "Apricot Celadon" }, "en")).toBe("Switch theme (Apricot Celadon)");
  });

  test("CORE_MESSAGES has 100% key parity and placeholder parity between zh-CN and en", () => {
    const zhKeys = Object.keys(CORE_MESSAGES["zh-CN"]).sort();
    const enKeys = Object.keys(CORE_MESSAGES.en).sort();
    expect(zhKeys).toEqual(enKeys);

    for (const key of zhKeys as (keyof (typeof CORE_MESSAGES)["zh-CN"])[]) {
      const zhVal = CORE_MESSAGES["zh-CN"][key];
      const enVal = CORE_MESSAGES.en[key];
      expect(zhVal.trim().length, `empty zh-CN value for ${key}`).toBeGreaterThan(0);
      expect(enVal.trim().length, `empty en value for ${key}`).toBeGreaterThan(0);
      expect(placeholdersOf(zhVal), `placeholder mismatch for ${key}`).toEqual(placeholdersOf(enVal));
    }
  });
});
