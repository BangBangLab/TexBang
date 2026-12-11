import { act, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { applyLocale } from "../i18n";
import { mount } from "../ui/mount";
import { labApi } from "./api";
import SshKeysSheet from "./SshKeysSheet";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let view: ReturnType<typeof mount> | undefined;

async function render(node: ReactElement) {
  view = mount(node);
  await act(async () => {
    await Promise.resolve();
  });
}

function click(el: HTMLElement) {
  return act(async () => {
    el.click();
    await Promise.resolve();
  });
}

beforeEach(() => {
  applyLocale("zh-CN");
  vi.spyOn(labApi, "gitSshInfo").mockResolvedValue({
    enabled: true,
    publicHost: "tex.campus.edu",
    port: 2222,
    username: "texbang",
    hostKeyFingerprint: "SHA256:ServerHostFp",
  });
  vi.spyOn(labApi, "clientSshKeys").mockResolvedValue({ keys: [] });
  vi.spyOn(labApi, "sshKeys").mockResolvedValue({
    keys: [
      {
        id: "sshk_1",
        ownerUserId: "u1",
        projectId: null,
        name: "campus-gpu",
        publicKey: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIRealKey texbang:campus-gpu",
        fingerprint: "SHA256:RealKeyFp",
        createdAt: 1700000000,
      },
    ],
  });
  vi.spyOn(labApi, "sshUserHosts").mockResolvedValue({ hosts: [] });
});

afterEach(() => {
  view?.unmount();
  view = undefined;
  vi.restoreAllMocks();
});

describe("SshKeysSheet & visual SSH guide", () => {
  it("switches between local Git push and campus server tabs and opens OS-switchable visual guide", async () => {
    await render(<SshKeysSheet onClose={vi.fn()} projectId="proj42" />);

    expect(document.querySelector('[data-testid="ssh-git-push-panel"]')).not.toBeNull();
    expect(document.body.textContent).toContain("ssh://texbang@tex.campus.edu:2222");

    // Open visual guide from Git push tab
    await click(document.querySelector<HTMLElement>('[data-testid="open-ssh-guide"]')!);
    let guide: Element | null = null;
    for (let i = 0; i < 40; i += 1) {
      guide = document.querySelector('[data-testid="ssh-guide-sheet"]');
      if (guide) break;
      await act(async () => {
        await new Promise((r) => setTimeout(r, 25));
      });
    }
    expect(guide).not.toBeNull();
    expect(guide?.textContent).toContain("ssh://texbang@tex.campus.edu:2222/proj42.git");

    // Switch OS between Windows, macOS, Linux and verify terminal frame & command syntax change
    await click(document.querySelector<HTMLElement>('[data-testid="ssh-guide-os-windows"]')!);
    expect(document.querySelector('[data-testid="mini-terminal-windows"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="guide-cmd-keygen"]')?.textContent).toContain("Set-Clipboard");

    await click(document.querySelector<HTMLElement>('[data-testid="ssh-guide-os-macos"]')!);
    expect(document.querySelector('[data-testid="mini-terminal-macos"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="guide-cmd-keygen"]')?.textContent).toContain("pbcopy");

    await click(document.querySelector<HTMLElement>('[data-testid="ssh-guide-os-linux"]')!);
    expect(document.querySelector('[data-testid="mini-terminal-linux"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="guide-cmd-push"]')?.textContent).toContain("&&");

    // Switch guide mode to Campus server and verify campus fixed-IP warning + real public key embedding
    await click(document.querySelector<HTMLElement>('[data-testid="ssh-guide-mode-remote"]')!);
    expect(document.querySelector('[data-testid="ssh-campus-warning"]')?.textContent).toContain("校园网");
    expect(document.querySelector('[data-testid="guide-cmd-authorize"]')?.textContent).toContain(
      "AAAAC3NzaC1lZDI1NTE5AAAAIRealKey",
    );
  });

  it("formats client SSH key lastUsedAt Unix-second timestamps as relative age", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    vi.spyOn(labApi, "clientSshKeys").mockResolvedValue({
      keys: [
        {
          id: "ck_1",
          ownerUserId: "u1",
          name: "My Laptop",
          keyType: "ssh-ed25519",
          publicKey: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest laptop",
          fingerprint: "SHA256:LaptopFp",
          createdAt: nowSec - 48 * 3600,
          lastUsedAt: nowSec - 6 * 3600,
        },
      ],
    });

    await render(<SshKeysSheet onClose={vi.fn()} />);

    const list = document.querySelector('[data-testid="client-ssh-key-list"]');
    expect(list?.textContent).toContain("最近使用 6 小时前");
    expect(list?.textContent).not.toContain("刚刚");
  });
});
