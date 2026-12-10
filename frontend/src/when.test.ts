import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { applyLocale } from "./i18n";
import { ago } from "./when";

beforeEach(() => applyLocale("en"));
afterEach(() => applyLocale("zh-CN"));

describe("how long ago, roughly", () => {
  const now = 1_800_000_000_000;
  const at = (secondsAgo: number) => now / 1000 - secondsAgo;

  it("rounds to the band a person would use", () => {
    expect(ago(at(0), now)).toBe("just now");
    expect(ago(at(89), now)).toBe("just now");
    expect(ago(at(240), now)).toBe("4 min ago");
    expect(ago(at(3 * 3600), now)).toBe("3 h ago");
    expect(ago(at(30 * 3600), now)).toBe("yesterday");
    expect(ago(at(12 * 86400), now)).toBe("12 days ago");
  });

  it("does not go negative when the clocks disagree", () => {
    expect(ago(at(-30), now)).toBe("just now");
  });

  it("says nothing about a time that never happened", () => {
    expect(ago(0, now)).toBe("");
  });

  it("formats relative times in Simplified Chinese under zh-CN", () => {
    applyLocale("zh-CN");
    expect(ago(at(10), now)).toBe("刚刚");
    expect(ago(at(240), now)).toBe("4 分钟前");
    expect(ago(at(3 * 3600), now)).toBe("3 小时前");
    expect(ago(at(30 * 3600), now)).toBe("昨天");
    expect(ago(at(12 * 86400), now)).toBe("12 天前");
  });
});
