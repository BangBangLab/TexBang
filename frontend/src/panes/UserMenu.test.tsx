import { act } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import api from "../api";
import { applyLocale } from "../i18n";
import { mount } from "../ui/mount";
import UserMenu from "./UserMenu";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mounted: { unmount: () => void } | null = null;

beforeEach(() => {
  localStorage.clear();
  applyLocale("zh-CN");
  vi.restoreAllMocks();
});

afterEach(() => {
  mounted?.unmount();
  mounted = null;
});

describe("UserMenu", () => {
  test("opens on click to show basic user info and signs out cleanly", async () => {
    const signOutSpy = vi.spyOn(api, "signOut").mockResolvedValue({ ok: true });
    const onSignedOut = vi.fn();

    mounted = mount(
      <UserMenu
        user={{
          name: "Alice Admin",
          email: "alice@bangbang.lab",
          role: "admin",
          sessions: 2,
        }}
        onSignedOut={onSignedOut}
      />,
    );

    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="lab-current-user"]')!;
    expect(trigger).not.toBeNull();
    expect(trigger.textContent).toContain("Alice Admin");
    expect(document.querySelector('[data-testid="user-menu-popover"]')).toBeNull();

    await act(async () => {
      trigger.click();
    });

    const popover = document.querySelector<HTMLElement>('[data-testid="user-menu-popover"]')!;
    expect(popover).not.toBeNull();
    expect(popover.querySelector('[data-testid="user-menu-name"]')?.textContent).toBe("Alice Admin");
    expect(popover.querySelector('[data-testid="user-menu-email"]')?.textContent).toBe("alice@bangbang.lab");
    expect(popover.querySelector('[data-testid="user-menu-role"]')?.textContent).toBe("管理员");
    expect(popover.textContent).toContain("2");

    const signOutBtn = popover.querySelector<HTMLButtonElement>('[data-testid="user-sign-out"]')!;
    expect(signOutBtn.textContent).toContain("退出登录");

    await act(async () => {
      signOutBtn.click();
    });

    expect(signOutSpy).toHaveBeenCalledTimes(1);
    expect(onSignedOut).toHaveBeenCalledTimes(1);
  });

  test("switches labels to English and renders member role", async () => {
    applyLocale("en");
    mounted = mount(
      <UserMenu
        user={{
          name: "Bob Member",
          email: "bob@bangbang.lab",
          role: "member",
          sessions: 1,
        }}
      />,
    );

    await act(async () => {
      document.querySelector<HTMLButtonElement>('[data-testid="lab-current-user"]')!.click();
    });

    const popover = document.querySelector<HTMLElement>('[data-testid="user-menu-popover"]')!;
    expect(popover.querySelector('[data-testid="user-menu-role"]')?.textContent).toBe("Member");
    expect(popover.querySelector('[data-testid="user-sign-out"]')?.textContent).toContain("Sign out");
  });
});
