// @vitest-environment jsdom
import { act, type ReactElement } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";
import AdminSheet from "./AdminSheet";
import LabShareSheet from "./LabShareSheet";
import UserLlmCard from "./UserLlmCard";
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

  test("UserLlmCard saves and clears personal LLM override", async () => {
    vi.spyOn(labApi, "userLlm").mockResolvedValue({
      hasPersonalOverride: false,
      personal: { provider: "", baseUrl: "", model: "", hasApiKey: false, keyTail: "" },
      effective: {
        source: "lab",
        provider: "openai",
        baseUrl: "https://lab.example/v1",
        model: "gpt-4o-mini",
        hasApiKey: true,
        keyTail: "9999",
        ready: true,
      },
    });
    const updateSpy = vi.spyOn(labApi, "updateUserLlm").mockResolvedValue({
      hasPersonalOverride: true,
      personal: {
        provider: "openai",
        baseUrl: "https://api.openai.com/v1",
        model: "gpt-4o",
        hasApiKey: true,
        keyTail: "1234",
      },
      effective: {
        source: "personal",
        provider: "openai",
        baseUrl: "https://api.openai.com/v1",
        model: "gpt-4o",
        hasApiKey: true,
        keyTail: "1234",
        ready: true,
      },
    });

    await render(<UserLlmCard />);
    expect(document.body.textContent).toContain("实验室 LLM 网关");
    await act(async () => {
      applyLocale("en");
    });
    expect(document.body.textContent).toContain("Lab LLM gateway");
    await act(async () => {
      applyLocale("zh-CN");
    });
    const keyInput = document.querySelector('[data-testid="user-llm-api-key"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(keyInput, "sk-personal-1234");
    });
    const saveBtn = document.querySelector('[data-testid="user-llm-save"]') as HTMLButtonElement;
    await act(async () => {
      saveBtn.click();
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(updateSpy).toHaveBeenCalledWith({
      baseUrl: "",
      model: "",
      apiKey: "sk-personal-1234",
    });
    expect(document.body.textContent).toContain("个人 API 覆盖");
    await act(async () => {
      applyLocale("en");
    });
    expect(document.body.textContent).toContain("Personal API override");
  });
});
