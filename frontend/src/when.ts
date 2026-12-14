/** Shared locale-aware time and date formatters for access cards, projects,
 *  history, trash, git, and comments. */
import { currentLocale, pick, type Locale } from "./i18n";

/** "4 min ago", roughly (`at` is Unix seconds). */
export function ago(at: number, now: number = Date.now()): string {
  if (!at) return "";
  const seconds = Math.max(0, (now - at * 1000) / 1000);
  if (seconds < 90) return pick("刚刚", "just now");
  const minutes = seconds / 60;
  if (minutes < 60) {
    const n = Math.round(minutes);
    return pick(`${n} 分钟前`, `${n} min ago`);
  }
  const hours = minutes / 60;
  if (hours < 24) {
    const n = Math.round(hours);
    return pick(`${n} 小时前`, `${n} h ago`);
  }
  const days = Math.round(hours / 24);
  return days === 1 ? pick("昨天", "yesterday") : pick(`${days} 天前`, `${days} days ago`);
}

function localeTag(locale: Locale): string | string[] {
  return locale === "zh-CN" ? "zh-CN" : [];
}

/** Clock time (`HH:MM`) for a millisecond timestamp. */
export function clockTime(at: number, locale: Locale = currentLocale()): string {
  return new Date(at).toLocaleTimeString(localeTag(locale), {
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Short date (`19 Sep`, or `19 Sep 2025` in another year) for a millisecond timestamp. */
export function shortDay(at: number, now = Date.now(), locale: Locale = currentLocale()): string {
  const date = new Date(at);
  const sameYear = date.getFullYear() === new Date(now).getFullYear();
  return date.toLocaleDateString(localeTag(locale), {
    day: "numeric",
    month: "short",
    ...(sameYear ? {} : { year: "numeric" }),
  });
}

/** Clock today, optional weekday within 6 days, otherwise short day+month. */
export function relativeWhen(
  at: number,
  options?: { now?: number; weekday?: boolean; locale?: Locale },
): string {
  const now = options?.now ?? Date.now();
  const locale = options?.locale ?? currentLocale();
  const date = new Date(at);
  const today = new Date(now);
  if (date.toDateString() === today.toDateString()) {
    return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  }
  if (options?.weekday && now - at < 6 * 24 * 3600 * 1000) {
    return date.toLocaleDateString(locale, { weekday: "short" });
  }
  return date.toLocaleDateString(locale, { day: "numeric", month: "short" });
}

/** Day heading (`Today`, `Yesterday`, or `Mon, 19 Sep`) for timeline groupings. */
export function dayHeading(at: number, now = Date.now(), locale: Locale = currentLocale()): string {
  const date = new Date(at);
  const today = new Date(now);
  const yesterday = new Date(now - 86_400_000);
  if (date.toDateString() === today.toDateString()) return pick("今天", "Today", locale);
  if (date.toDateString() === yesterday.toDateString()) return pick("昨天", "Yesterday", locale);
  return date.toLocaleDateString(localeTag(locale), {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}
