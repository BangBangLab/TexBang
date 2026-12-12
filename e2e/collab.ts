import { expect, type Page } from "@playwright/test";
import type { Instance } from "./server";

/** Invite a second lab account, keeping the original window signed in as owner. */
export async function shareProject(page: Page, app: Instance, id: string, role = "editor") {
  const email = "writer-" + id + "@lab.example";
  const invite = await page.request.post(app.base + "/api/admin/invites", {
    data: { email, role: "member", sendEmail: false },
  });
  expect(invite.ok()).toBe(true);
  const token = new URL((await invite.json()).invitePath, app.base).searchParams.get("token");
  const other = await page.context().browser()!.newContext();
  try {
    const registered = await other.request.post(app.base + "/api/register", {
      data: { token, displayName: "Second Writer", password: "SecondWriter123!" },
    });
    expect(registered.ok()).toBe(true);
  } finally {
    await other.close();
  }
  const shared = await page.request.post(app.base + "/api/projects/" + id + "/members", {
    data: { email, role },
  });
  expect(shared.ok()).toBe(true);
  return (await shared.json()).member.userId as string;
}
