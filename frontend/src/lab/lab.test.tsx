// @vitest-environment jsdom
import { act, type ReactElement } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";
import AdminSheet from "./AdminSheet";
import AgentConnectSheet from "./AgentConnectSheet";
import LabShareSheet from "./LabShareSheet";
import { labApi } from "./api";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mounted: ReturnType<typeof mount> | undefined;

async function render(node: ReactElement) {
  mounted = mount(node);
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

afterEach(() => {
  mounted?.unmount();
  mounted = undefined;
  applyLocale(DEFAULT_LOCALE);
  vi.restoreAllMocks();
});

describe("TexBang Lab UI", () => {
  test("AdminSheet creates and revokes email-bound invites", async () => {
    vi.spyOn(labApi, "adminUsers").mockResolvedValue({
      users: [{ id: "u1", email: "admin@lab.edu", displayName: "Admin", role: "admin", status: "active" }],
    });
    vi.spyOn(labApi, "adminInvites").mockResolvedValue({ invites: [] });
    vi.spyOn(labApi, "adminSettings").mockResolvedValue({
      smtp: {},
      llmGateway: {},
      sandbox: { mode: "auto" },
      trustedProxies: { cidrs: "127.0.0.1,::1" },
    });
    const createSpy = vi.spyOn(labApi, "adminCreateInvite").mockResolvedValue({
      invite: {
        id: "inv_1",
        email: "newbie@lab.edu",
        role: "member",
        createdBy: "u1",
        createdAt: Date.now() / 1000,
        expiresAt: Date.now() / 1000 + 3600,
        usedAt: null,
        usedBy: null,
        revokedAt: null,
        status: "pending",
      },
      invitePath: "/register?token=tb_inv_xyz",
      inviteUrl: "https://tex.lab.edu/register?token=tb_inv_xyz",
      emailSent: false,
      emailDetail: "Copy and share manually.",
    });
    const revokeSpy = vi.spyOn(labApi, "adminRevokeInvite").mockResolvedValue({
      invite: {
        id: "inv_1",
        email: "newbie@lab.edu",
        role: "member",
        createdBy: "u1",
        createdAt: Date.now() / 1000,
        expiresAt: Date.now() / 1000 + 3600,
        usedAt: null,
        usedBy: null,
        revokedAt: Date.now() / 1000,
        status: "revoked",
      },
    });

    await render(<AdminSheet onClose={() => undefined} />);
    const input = document.querySelector('[data-testid="admin-invite-email"]') as HTMLInputElement;
    expect(input).toBeTruthy();
    await act(async () => {
      setInputValue(input, "newbie@lab.edu");
    });
    const createBtn = document.querySelector('[data-testid="admin-create-invite"]') as HTMLButtonElement;
    await act(async () => {
      createBtn.click();
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(createSpy).toHaveBeenCalled();
    const urlInput = document.querySelector('[data-testid="created-invite-url"]') as HTMLInputElement;
    expect(urlInput.value).toBe("https://tex.lab.edu/register?token=tb_inv_xyz");

    const revokeBtn = document.querySelector('[data-testid="revoke-invite-inv_1"]') as HTMLButtonElement;
    await act(async () => {
      revokeBtn.click();
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(revokeSpy).toHaveBeenCalledWith("inv_1");
  });

  test("LabShareSheet lists members and adds a collaborator from lab directory", async () => {
    vi.spyOn(labApi, "projectMembers").mockResolvedValue({
      projectId: "p1",
      myRole: "owner",
      canManage: true,
      members: [
        {
          projectId: "p1",
          userId: "u1",
          role: "owner",
          email: "alice@lab.edu",
          displayName: "Alice",
          addedBy: "u1",
          createdAt: 1,
        },
      ],
    });
    vi.spyOn(labApi, "searchMembers").mockResolvedValue({
      members: [
        { id: "u1", email: "alice@lab.edu", displayName: "Alice", role: "member" },
        { id: "u2", email: "bob@lab.edu", displayName: "Bob", role: "member" },
      ],
    });
    const addSpy = vi.spyOn(labApi, "addProjectMember").mockResolvedValue({
      member: {
        projectId: "p1",
        userId: "u2",
        role: "editor",
        email: "bob@lab.edu",
        displayName: "Bob",
        addedBy: "u1",
        createdAt: 2,
      },
      members: [
        {
          projectId: "p1",
          userId: "u1",
          role: "owner",
          email: "alice@lab.edu",
          displayName: "Alice",
          addedBy: "u1",
          createdAt: 1,
        },
        {
          projectId: "p1",
          userId: "u2",
          role: "editor",
          email: "bob@lab.edu",
          displayName: "Bob",
          addedBy: "u1",
          createdAt: 2,
        },
      ],
    });

    await render(<LabShareSheet projectId="p1" name="Paper" onClose={() => undefined} />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 200));
    });
    const addCandidate = document.querySelector('[data-testid="lab-add-candidate-u2"]') as HTMLButtonElement;
    expect(addCandidate).toBeTruthy();
    await act(async () => {
      addCandidate.click();
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(addSpy).toHaveBeenCalledWith("p1", { userId: "u2", role: "editor" });
    expect(document.body.textContent).toContain("Bob");
  });

  test("AdminSheet formats invite and audit Unix-second timestamps as relative ages", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    vi.spyOn(labApi, "adminUsers").mockResolvedValue({
      users: [{ id: "u1", email: "admin@lab.edu", displayName: "Admin", role: "admin", status: "active" }],
    });
    vi.spyOn(labApi, "adminInvites").mockResolvedValue({
      invites: [
        {
          id: "inv_recent",
          email: "student@lab.edu",
          role: "member",
          createdBy: null,
          createdAt: nowSec - 3 * 3600,
          expiresAt: nowSec + 21 * 3600,
          usedAt: nowSec - 3 * 3600 + 60,
          usedBy: "u2",
          revokedAt: null,
          status: "used",
        },
        {
          id: "inv_old",
          email: "co-admin@lab.edu",
          role: "admin",
          createdBy: "u1",
          createdAt: nowSec - 26 * 3600,
          expiresAt: nowSec + 46 * 3600,
          usedAt: null,
          usedBy: null,
          revokedAt: null,
          status: "pending",
        },
      ],
    });
    vi.spyOn(labApi, "adminSettings").mockResolvedValue({
      smtp: {},
      llmGateway: {},
      sandbox: { mode: "auto" },
      trustedProxies: { cidrs: "127.0.0.1,::1" },
    });
    vi.spyOn(labApi, "adminSandbox").mockResolvedValue({
      available: true,
      mode: "auto",
      active: true,
      bwrapPath: "/usr/bin/bwrap",
      version: "0.9.0",
      reason: "ok",
    });
    vi.spyOn(labApi, "adminAudit").mockResolvedValue({
      total: 1,
      entries: [
        {
          id: 42,
          at: nowSec - 5 * 3600,
          actorId: "u1",
          actorType: "user",
          action: "auth.login",
          targetType: "user",
          targetId: "u1",
          ipAddress: "127.0.0.1",
          detail: {},
        },
      ],
    });

    applyLocale("zh-CN");
    await render(<AdminSheet onClose={() => undefined} />);

    const inviteList = document.querySelector('[data-testid="admin-invite-list"]');
    expect(inviteList?.textContent).toContain("成员 · 创建于 3 小时前");
    expect(inviteList?.textContent).toContain("管理员 · 创建于 昨天");
    expect(inviteList?.textContent).not.toContain("刚刚");

    const opsTab = Array.from(document.querySelectorAll("button")).find((btn) =>
      btn.textContent?.includes("运维与审计"),
    );
    expect(opsTab).toBeTruthy();
    await act(async () => {
      opsTab!.click();
      await new Promise((r) => setTimeout(r, 0));
    });

    const auditList = document.querySelector('[data-testid="admin-audit-list"]');
    expect(auditList?.textContent).toContain("5 小时前");
    expect(auditList?.textContent).not.toContain("刚刚");
  });

  test("AgentConnectSheet formats token Unix-second timestamps without collapsing to just now", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    vi.spyOn(labApi, "agentTokens").mockResolvedValue({
      tokens: [
        {
          id: "tok_1",
          projectId: "p1",
          createdBy: "u1",
          agentName: "Codex (SSH)",
          scopes: ["read", "write"],
          createdAt: nowSec - 4 * 3600,
          expiresAt: nowSec + 86400,
          lastUsedAt: null,
          revokedAt: null,
          status: "active",
        },
      ],
    });

    applyLocale("zh-CN");
    await render(<AgentConnectSheet projectId="p1" onClose={() => undefined} />);

    const tokenList = document.querySelector('[data-testid="agent-token-list"]');
    expect(tokenList?.textContent).toContain("创建于 4 小时前");
    expect(tokenList?.textContent).not.toContain("刚刚");
  });
});
