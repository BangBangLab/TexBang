import type { Page } from "@playwright/test";
import type { Instance } from "./server";

/** Install the cookie returned by the worker's real login into this browser
 * context. New tabs in that context inherit it, independent windows opt in
 * separately. Sign-in, invitation and bootstrap tests start anonymously. */
export async function openWorkspace(page: Page, app: Pick<Instance, "base" | "token">, language: "en" | "default" = "en") {
  await page.context().addCookies([{
    name: "nexttex_token", value: app.token, url: app.base + "/",
    httpOnly: true, sameSite: "Lax",
  }]);
  if (language === "en") {
    await page.addInitScript((origin) => {
      if (location.origin === origin && location.pathname === "/" && !localStorage.getItem("texbang.locale")) {
        localStorage.setItem("texbang.locale", "en");
      }
    }, app.base);
  }
  await page.goto(app.base + "/");
}
