import { useSyncExternalStore } from "react";
import { APPEARANCE_CHANGED, interfaceTheme, readStored, writeStored, type Theme } from "./appearance";

export type HtmlTheme = "auto" | Theme;

const KEY = "nexttex.html.theme";
const CHANGED = "nexttex:html-theme";
let sessionChoice: HtmlTheme | undefined;

function selectedTheme(): HtmlTheme {
  const value = sessionChoice ?? readStored(KEY);
  return value === "light" || value === "dark" ? value : "auto";
}

export function chooseHtmlTheme(value: HtmlTheme): void {
  writeStored(KEY, value);
  // Keep the control usable even when the browser blocks site storage.
  sessionChoice = readStored(KEY) === value ? undefined : value;
  window.dispatchEvent(new Event(CHANGED));
}

function subscribeSelection(notify: () => void) {
  function onStorage(event: StorageEvent) {
    if (event.key !== KEY && event.key !== null) return;
    sessionChoice = undefined;
    notify();
  }
  window.addEventListener("storage", onStorage);
  window.addEventListener(CHANGED, notify);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(CHANGED, notify);
  };
}

function subscribeInterface(notify: () => void) {
  window.addEventListener(APPEARANCE_CHANGED, notify);
  return () => window.removeEventListener(APPEARANCE_CHANGED, notify);
}

export function useHtmlAppearance() {
  const preference = useSyncExternalStore(subscribeSelection, selectedTheme);
  const shell = useSyncExternalStore(subscribeInterface, interfaceTheme);
  return { preference, theme: preference === "auto" ? shell : preference };
}

/** Both endpoints return same-origin project URLs. Preserve any existing options or anchors. */
export function websiteThemeUrl(path: string, theme: HtmlTheme, embed = false): string {
  const url = new URL(path, window.location.origin);
  if (embed) url.searchParams.set("embed", "1");
  url.searchParams.set("theme", theme);
  return url.pathname + url.search + url.hash;
}
