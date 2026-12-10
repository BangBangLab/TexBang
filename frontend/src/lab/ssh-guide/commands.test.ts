import { describe, expect, it } from "vitest";
import {
  campusServerAuthorizeAndProbeCommand,
  gitAttachExistingCommand,
  gitCloneCommand,
  gitCommitAndPushCommand,
  gitSshProjectUrl,
  localKeygenAndCopyCommand,
  resolveGitSshHost,
} from "./commands";

describe("Git-over-SSH and campus server command builders", () => {
  it("prefers publicHost override and falls back to browser hostname with IPv6 quoting", () => {
    expect(resolveGitSshHost({ publicHost: "tex.campus.edu" }, "127.0.0.1")).toBe("tex.campus.edu");
    expect(resolveGitSshHost({ publicHost: "  " }, "10.16.8.21")).toBe("10.16.8.21");
    expect(resolveGitSshHost(null, "::1")).toBe("[::1]");
    expect(resolveGitSshHost(null, "[2001:db8::1]")).toBe("[2001:db8::1]");
  });

  it("formats standard ssh:// Git project URLs and clone commands", () => {
    expect(gitSshProjectUrl("tex.lab.edu", 2222, "abc123")).toBe(
      "ssh://texbang@tex.lab.edu:2222/abc123.git",
    );
    expect(gitCloneCommand("10.0.0.5", 2222, "paper1")).toBe(
      "git clone ssh://texbang@10.0.0.5:2222/paper1.git",
    );
  });

  it("emits PowerShell 5.1 compatible commands for Windows and POSIX commands for macOS/Linux", () => {
    const winKeygen = localKeygenAndCopyCommand("windows");
    expect(winKeygen).toContain("Set-Clipboard");
    expect(winKeygen).not.toContain("&&");

    const macKeygen = localKeygenAndCopyCommand("macos");
    expect(macKeygen).toContain("pbcopy");

    const linuxKeygen = localKeygenAndCopyCommand("linux");
    expect(linuxKeygen).toContain("cat ~/.ssh/id_ed25519.pub");

    expect(gitCommitAndPushCommand("windows")).toContain(";");
    expect(gitCommitAndPushCommand("windows")).not.toContain("&&");
    expect(gitCommitAndPushCommand("macos")).toContain("&&");
    expect(gitCommitAndPushCommand("linux")).toContain("&&");

    expect(gitAttachExistingCommand("windows", "lab.edu", 2222, "p1")).toContain(";");
    expect(gitAttachExistingCommand("linux", "lab.edu", 2222, "p1")).toContain("&&");
  });

  it("embeds the real generated public key safely into the campus server setup command", () => {
    const sampleKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey texbang:gpu01";
    const withKey = campusServerAuthorizeAndProbeCommand(sampleKey);
    expect(withKey).toContain(`'${sampleKey}'`);
    expect(withKey).toContain("authorized_keys");
    expect(withKey).toContain("USER=$(whoami)");
    expect(withKey).toContain("IP=$(hostname -I");

    const withoutKey = campusServerAuthorizeAndProbeCommand("");
    expect(withoutKey).toContain("<PASTE_TEXBANG_PUBLIC_KEY_HERE>");
  });
});
