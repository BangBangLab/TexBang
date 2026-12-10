import { act, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import api, { ApiError, type SshDirectory, type SshSync } from "../api";
import * as chrome from "../chrome";
import { applyLocale } from "../i18n";
import { mount } from "../ui/mount";
import SshProjectPicker from "./SshProjectPicker";
import SshSyncStatus from "./SshSyncStatus";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const connection = { connectionId: "test-connection", home: "/home/author" };
const source = { kind: "ssh" as const, alias: "test-host", path: "/data/论文 草稿" };
const home: SshDirectory = {
  home: connection.home, path: connection.home, parent: "/home",
  folders: [{ name: "论文 草稿", path: source.path }],
};
const paper: SshDirectory = { home: connection.home, path: source.path, parent: "/data", folders: [] };
const synced: SshSync = { state: "synced", pending: 0, lastSyncedAt: 1700000000, conflicts: [] };
let view: ReturnType<typeof mount> | undefined;

async function render(node: ReactElement) {
  view = mount(node);
  await act(async () => {});
}

function button(text: string) {
  const found = [...document.querySelectorAll("button")].find((item) => item.textContent === text);
  if (!found) throw new Error(`Missing button: ${text}`);
  return found;
}

function click(element: HTMLElement) {
  return act(async () => { element.click(); });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((send) => { resolve = send; });
  return { promise, resolve };
}

beforeEach(() => {
  applyLocale("en");
});

afterEach(() => {
  view?.unmount();
  view = undefined;
  applyLocale("zh-CN");
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("SSH project chooser", () => {
  beforeEach(() => {
    vi.spyOn(api, "sshHosts").mockResolvedValue({ hosts: [{ alias: source.alias }] });
    vi.spyOn(api, "sshConnect").mockResolvedValue(connection);
    vi.spyOn(api, "sshDisconnect").mockResolvedValue(undefined);
  });

  it("connects only on request and imports the last confirmed remote directory", async () => {
    const browsing = deferred<SshDirectory>();
    vi.spyOn(api, "sshFolders").mockResolvedValueOnce(home).mockReturnValueOnce(browsing.promise);
    vi.spyOn(api, "openSshFolder").mockResolvedValue({ id: "paper", source });
    const onOpen = vi.fn();
    await render(<SshProjectPicker onClose={vi.fn()} onOpen={onOpen} />);
    expect(document.querySelector("select")?.value).toBe(source.alias);
    expect(api.sshConnect).not.toHaveBeenCalled();
    await click(button("Connect"));
    expect(api.sshConnect).toHaveBeenCalledWith(source.alias);
    expect(document.activeElement?.id).toBe("ssh-project-path");
    await click(button("论文 草稿"));
    expect(button("Open this folder").disabled).toBe(true);
    expect(api.openSshFolder).not.toHaveBeenCalled();
    await act(async () => { browsing.resolve(paper); });
    expect(document.querySelector("input")?.value).toBe(source.path);
    expect(api.sshFolders).toHaveBeenCalledWith(connection.connectionId, source.path, expect.any(AbortSignal));
    await click(button("Open this folder"));
    expect(api.openSshFolder).toHaveBeenCalledWith(connection.connectionId, source.path);
    expect(onOpen).toHaveBeenCalledWith("paper");
    view?.unmount();
    view = undefined;
    expect(api.sshDisconnect).toHaveBeenCalledWith(connection.connectionId);
  });

  it("requires a successful lookup of a typed path before importing", async () => {
    vi.spyOn(api, "sshFolders").mockResolvedValueOnce(home)
      .mockRejectedValueOnce(new ApiError(400, "Missing remote directory"))
      .mockResolvedValueOnce(paper);
    await render(<SshProjectPicker onClose={vi.fn()} onOpen={vi.fn()} />);
    await click(button("Connect"));
    const input = document.getElementById("ssh-project-path") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, source.path);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(button("Open this folder").disabled).toBe(true);
    await click(button("Go"));
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("Missing remote directory");
    expect(button("Open this folder").disabled).toBe(true);
    await click(button("Go"));
    expect(button("Open this folder").disabled).toBe(false);
  });

  it("returns an expired session to the host chooser", async () => {
    vi.spyOn(api, "sshFolders").mockRejectedValue(new ApiError(410, "Expired"));
    await render(<SshProjectPicker onClose={vi.fn()} onOpen={vi.fn()} />);
    await click(button("Connect"));
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("Connect again");
    expect(button("Connect").disabled).toBe(false);
    expect(api.sshDisconnect).toHaveBeenCalledWith(connection.connectionId);
  });

  it("shows a streamlined setup prompt instead of a disabled selector when no SSH hosts exist", async () => {
    vi.mocked(api.sshHosts).mockResolvedValueOnce({ hosts: [] });
    await render(<SshProjectPicker onClose={vi.fn()} onOpen={vi.fn()} />);
    expect(document.querySelector('[data-testid="ssh-no-hosts"]')).not.toBeNull();
    expect(document.querySelector("select")).toBeNull();
    expect(document.body.textContent).not.toContain("~/.ssh/config");
    expect(document.querySelector('[data-testid="manage-ssh-keys"]')).not.toBeNull();
  });

  it("closes a connection that finishes after the chooser has closed", async () => {
    const delayed = deferred<typeof connection>();
    vi.mocked(api.sshConnect).mockReturnValue(delayed.promise);
    const folders = vi.spyOn(api, "sshFolders").mockResolvedValue(home);
    await render(<SshProjectPicker onClose={vi.fn()} onOpen={vi.fn()} />);
    await click(button("Connect"));
    view?.unmount();
    view = undefined;
    await act(async () => { delayed.resolve(connection); });
    expect(folders).not.toHaveBeenCalled();
    expect(api.sshDisconnect).toHaveBeenCalledOnce();
  });
});

describe("SSH sync status", () => {
  beforeEach(() => { vi.spyOn(document, "hidden", "get").mockReturnValue(false); });

  it("polls for pending edits and lets an offline host reconnect", async () => {
    vi.useFakeTimers();
    const offline: SshSync = { ...synced, state: "offline", pending: 3, message: "Host unavailable" };
    const poll = vi.spyOn(api, "sshSync").mockResolvedValueOnce(synced).mockResolvedValue(offline);
    vi.spyOn(api, "retrySshSync").mockImplementation(async () => {
      poll.mockResolvedValue(synced);
      return synced;
    });
    await render(<SshSyncStatus projectId="paper" source={source} />);
    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="ssh-sync-status"]')!;
    expect(trigger.textContent).toContain("Synced to remote");
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(trigger.textContent).toContain("SSH offline · 3 pending");
    await click(trigger);
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("Host unavailable");
    await click(button("Reconnect"));
    expect(api.retrySshSync).toHaveBeenCalledWith("paper");
    expect(trigger.textContent).toContain("Synced to remote");
  });

  it("offers both conflict copies and retains the archive path after resolution", async () => {
    const save = vi.spyOn(chrome, "download").mockResolvedValue(undefined);
    const item = { id: "c1", path: "main.tex", localKind: "file", remoteKind: "file",
      localUrl: "/api/test/c1/local", remoteUrl: "/api/test/c1/remote" } as const;
    const conflicted: SshSync = { ...synced, state: "conflict", conflicts: [item] };
    const poll = vi.spyOn(api, "sshSync").mockResolvedValue(conflicted);
    vi.spyOn(api, "resolveSshConflict").mockImplementation(async () => {
      poll.mockResolvedValue(synced);
      return { ...synced, preservedPath: "/test-archive/c1" };
    });
    await render(<SshSyncStatus projectId="paper" source={source} />);
    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="ssh-sync-status"]')!;
    expect(trigger.textContent).toContain("1 sync conflict");
    await click(trigger);
    await click(button("Download local copy"));
    await click(button("Download remote copy"));
    expect(save.mock.calls.map(([url]) => url)).toEqual([item.localUrl, item.remoteUrl]);
    await click(button("Use remote version"));
    expect(api.resolveSshConflict).toHaveBeenCalledWith("paper", "c1", "remote");
    expect(trigger.textContent).toContain("Synced to remote");
    expect(document.querySelector("code")?.textContent).toBe("/test-archive/c1");
  });

  it("distinguishes a local deletion and ignores a stale poll after choosing it", async () => {
    vi.useFakeTimers();
    const conflict: SshSync = { ...synced, state: "conflict", conflicts: [
      { id: "c2", path: "chapter.tex", localKind: "deleted", remoteKind: "file", remoteUrl: "/api/test/c2/remote" },
    ] };
    const stale = deferred<SshSync>();
    vi.spyOn(api, "sshSync").mockResolvedValueOnce(conflict).mockReturnValueOnce(stale.promise).mockResolvedValue(synced);
    vi.spyOn(api, "resolveSshConflict").mockResolvedValue(synced);
    await render(<SshSyncStatus projectId="paper" source={source} />);
    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="ssh-sync-status"]')!;
    await click(trigger);
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(document.querySelector('[role="dialog"]')?.textContent).not.toContain("Download local copy");
    expect(button("Download remote copy").disabled).toBe(false);
    await click(button("Use local deletion"));
    await act(async () => { stale.resolve(conflict); });
    expect(api.resolveSshConflict).toHaveBeenCalledWith("paper", "c2", "local");
    expect(trigger.textContent).toContain("Synced to remote");
  });

  it("renders Simplified Chinese labels in zh-CN locale", async () => {
    applyLocale("zh-CN");
    vi.spyOn(api, "sshHosts").mockResolvedValue({ hosts: [{ alias: source.alias }] });
    vi.spyOn(api, "sshSync").mockResolvedValue(synced);
    await render(<SshProjectPicker onClose={vi.fn()} onOpen={vi.fn()} />);
    expect(button("连接").disabled).toBe(false);
    view?.unmount();
    await render(<SshSyncStatus projectId="paper" source={source} />);
    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="ssh-sync-status"]')!;
    expect(trigger.textContent).toContain("已同步到远程");
  });
});
