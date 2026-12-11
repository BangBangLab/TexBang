import { useCallback, useSyncExternalStore } from "react";
import { readStored, writeStored } from "../appearance";

/** Lightweight zero-dependency i18n runtime for TexBang.
 *
 *  Defaults to Simplified Chinese (`zh-CN`) and persists user selection via
 *  `appearance.ts` (`readStored`/`writeStored` under `"texbang.locale"`) with
 *  live cross-tab synchronization via the `storage` event. Modular catalogs
 *  can live beside entry or lazy chunks so translations never bloat
 *  `bundle.initial_kb`.
 */

export type Locale = "zh-CN" | "en";
export type MessageVars = Record<string, string | number>;
export type Catalog<K extends string = string> = Record<Locale, Record<K, string>>;

export const DEFAULT_LOCALE: Locale = "zh-CN";
export const LOCALE_STORAGE_KEY = "texbang.locale";
export const LOCALE_CHANGED = "texbang:locale";

export function isLocale(value: string | null | undefined): value is Locale {
  return value === "zh-CN" || value === "en";
}

function readStoredLocale(): Locale {
  const raw = readStored(LOCALE_STORAGE_KEY);
  return isLocale(raw) ? raw : DEFAULT_LOCALE;
}

function writeStoredLocale(locale: Locale): void {
  writeStored(LOCALE_STORAGE_KEY, locale);
}

let activeLocale: Locale = readStoredLocale();
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

export function storedLocale(): Locale {
  return readStoredLocale();
}

export function currentLocale(): Locale {
  return activeLocale;
}

export function isZh(locale: Locale = activeLocale): boolean {
  return locale === "zh-CN";
}

export function applyLocale(locale: Locale): Locale {
  const next: Locale = isLocale(locale) ? locale : DEFAULT_LOCALE;
  activeLocale = next;
  writeStoredLocale(next);
  if (typeof document !== "undefined") {
    document.documentElement.lang = next;
  }
  emit();
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent<Locale>(LOCALE_CHANGED, { detail: next }));
  }
  return next;
}

export function toggleLocale(): Locale {
  return applyLocale(activeLocale === "zh-CN" ? "en" : "zh-CN");
}

export function syncLocale(event: StorageEvent): void {
  if (event.key !== null && event.key !== LOCALE_STORAGE_KEY) return;
  const next = readStoredLocale();
  if (next === activeLocale) return;
  activeLocale = next;
  if (typeof document !== "undefined") {
    document.documentElement.lang = next;
  }
  emit();
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent<Locale>(LOCALE_CHANGED, { detail: next }));
  }
}

export function subscribeLocale(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useLocale(): Locale {
  return useSyncExternalStore(subscribeLocale, currentLocale, () => DEFAULT_LOCALE);
}

export function formatTemplate(template: string, vars?: MessageVars): string {
  if (!vars) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match,
  );
}

export function translate<K extends string>(
  catalog: Catalog<K>,
  key: K,
  vars?: MessageVars,
  locale: Locale = activeLocale,
): string {
  const table = catalog[locale] ?? catalog[DEFAULT_LOCALE];
  const raw = table[key] ?? catalog.en[key] ?? key;
  return formatTemplate(raw, vars);
}

export function useCatalog<K extends string>(catalog: Catalog<K>) {
  const locale = useLocale();
  return useCallback((key: K, vars?: MessageVars) => translate(catalog, key, vars, locale), [catalog, locale]);
}

/** Concise inline bilingual selector for leaf components and lazy panes. */
export function pick(zh: string, en: string, locale: Locale = activeLocale): string {
  return locale === "zh-CN" ? zh : en;
}

export function usePick(): (zh: string, en: string) => string {
  const locale = useLocale();
  return useCallback((zh: string, en: string) => (locale === "zh-CN" ? zh : en), [locale]);
}
