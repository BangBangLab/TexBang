/** Lazy-loaded visual HTML/SVG tutorial modal for both SSH workflows.
 *
 *  Supports switching between Windows (PowerShell), macOS (Terminal), and
 *  Linux (Terminal), embedding live host/port/projectId/publicKey values so
 *  every command copies ready to paste and run.
 */

import { useState } from "react";
import { usePick } from "../../i18n";
import { Button } from "../../ui/Button";
import { Heading, Segmented } from "../../ui/controls";
import { Sheet } from "../../ui/Sheet";
import type { GitSshInfo } from "../api";
import {
  campusServerAuthorizeAndProbeCommand,
  campusServerLoginCommand,
  detectPlatform,
  gitCloneCommand,
  gitCommitAndPushCommand,
  gitPullCommand,
  localKeygenAndCopyCommand,
  resolveGitSshHost,
  type GuidePlatform,
  type SshGuideMode,
} from "./commands";
import {
  CopyCommandBar,
  MiniAction,
  MiniSlot,
  MiniTerminalFrame,
  MiniTexBangFrame,
  StepBadge,
  TopologyCard,
} from "./primitives";

export default function SshGuideSheet({
  initialMode = "git-push",
  gitInfo,
  projectId,
  outboundPublicKey,
  onClose,
}: {
  initialMode?: SshGuideMode;
  gitInfo?: GitSshInfo | null;
  projectId?: string;
  /** Latest generated outbound Ed25519 public key (embedded directly into the server command). */
  outboundPublicKey?: string;
  onClose: () => void;
}) {
  const t = usePick();
  const [mode, setMode] = useState<SshGuideMode>(initialMode);
  const [platform, setPlatform] = useState<GuidePlatform>(() => detectPlatform());

  const host = resolveGitSshHost(gitInfo);
  const port = gitInfo?.port ?? 2222;
  const username = gitInfo?.username ?? "texbang";
  const shownProject = projectId?.trim() || "<PROJECT_ID>";
  const hasRealOutboundKey = Boolean(outboundPublicKey?.trim());

  return (
    <Sheet
      open
      onClose={onClose}
      label={t("SSH 配置图文教程", "SSH visual setup guide")}
      testid="ssh-guide-sheet"
      width={720}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Heading level={2} display>{t("SSH 配置图文教程", "SSH visual setup guide")}</Heading>
        <Segmented<GuidePlatform>
          value={platform}
          onChange={setPlatform}
          size="sm"
          label={t("选择你的操作系统", "Choose your operating system")}
          testid="ssh-guide-os"
          options={[
            { value: "windows", label: "Windows", testid: "ssh-guide-os-windows" },
            { value: "macos", label: "macOS", testid: "ssh-guide-os-macos" },
            { value: "linux", label: "Linux", testid: "ssh-guide-os-linux" },
          ]}
        />
      </div>

      <div className="mt-3">
        <Segmented<SshGuideMode>
          value={mode}
          onChange={setMode}
          size="sm"
          label={t("选择 SSH 使用场景", "Choose SSH workflow")}
          testid="ssh-guide-mode"
          options={[
            {
              value: "git-push",
              label: t("本机 Git 推送（笔记本 -> TexBang）", "Local Git push (Laptop -> TexBang)"),
              testid: "ssh-guide-mode-git",
            },
            {
              value: "remote-server",
              label: t("连接校园网服务器（TexBang -> 服务器）", "Campus server folder (TexBang -> Server)"),
              testid: "ssh-guide-mode-remote",
            },
          ]}
        />
      </div>

      <div className="nx-ssh-guide-scroll mt-3 flex flex-col gap-3">
        <TopologyCard mode={mode} host={host} port={port} />

        {mode === "git-push" ? (
          <>
            <section className="nx-ssh-step-card">
              <div className="nx-ssh-step-head">
                <StepBadge n={1} tone="pen" />
                <span className="t-ui font-semibold text-ink">
                  {platform === "windows"
                    ? t("在本机 PowerShell 生成并复制公钥", "Generate & copy your public key in PowerShell")
                    : t("在本机终端生成并复制公钥", "Generate & copy your public key in Terminal")}
                </span>
              </div>
              <MiniTerminalFrame platform={platform}>
                <CopyCommandBar
                  command={localKeygenAndCopyCommand(platform)}
                  label={
                    platform === "linux"
                      ? t("若无密钥会自动生成，然后打印公钥（请全选复制 ssh-ed25519 整行）", "Generates a key if absent, then prints the ssh-ed25519 line to copy")
                      : t("若无密钥会自动生成，并直接把公钥复制到剪贴板", "Generates a key if absent and copies the public key directly to your clipboard")
                  }
                  testid="guide-cmd-keygen"
                />
                <div className="nx-ssh-mini-term-out">
                  <StepBadge n="1" tone="hint" />
                  <code>ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA... you@laptop</code>
                </div>
              </MiniTerminalFrame>
            </section>

            <section className="nx-ssh-step-card">
              <div className="nx-ssh-step-head">
                <StepBadge n={2} tone="pen" />
                <span className="t-ui font-semibold text-ink">
                  {t("将公钥粘贴到 TexBang「本机 Git 推送」面板", "Paste the public key into TexBang")}
                </span>
              </div>
              <MiniTexBangFrame title={t("我的 SSH 密钥与主机", "My SSH keys & hosts")} activeTab="git-push">
                <div className="nx-ssh-mini-stack">
                  <MiniSlot
                    label={t("设备名称", "Device name")}
                    value={platform === "windows" ? "My Windows Laptop" : platform === "macos" ? "My MacBook" : "My Linux PC"}
                  />
                  <MiniSlot
                    label={t("本机 SSH 公钥 (.pub)", "Client SSH public key (.pub)")}
                    value="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA... you@laptop"
                    badge="1"
                    tone="hint"
                    highlight
                    multiline
                  />
                  <div className="nx-ssh-mini-row-end">
                    <MiniAction label={t("添加公钥", "Add public key")} badge="2" tone="pen" />
                  </div>
                </div>
              </MiniTexBangFrame>
            </section>

            <section className="nx-ssh-step-card">
              <div className="nx-ssh-step-head">
                <StepBadge n={3} tone="pen" />
                <span className="t-ui font-semibold text-ink">
                  {t("先在网页端新建项目，再在终端克隆与推送", "Create the project on web first, then clone & push")}
                </span>
              </div>
              <div className="nx-ssh-step-pair">
                <MiniTexBangFrame title={t("项目 -> 共享面板", "Project -> Share sheet")}>
                  <div className="nx-ssh-mini-stack">
                    <MiniSlot
                      label={t("1. 点击「新建项目」创建目标项目", "1. Create project via New project")}
                      value={t("项目 ID 会显示在共享面板的 Git SSH 区块", "Project ID appears in Share -> Git over SSH")}
                    />
                    <MiniSlot
                      label={t("2. 复制项目专属 SSH 地址", "2. Copy the project SSH URL")}
                      value={`ssh://${username}@${host}:${port}/${shownProject}.git`}
                      badge="3"
                      tone="pen"
                      highlight
                    />
                  </div>
                </MiniTexBangFrame>

                <MiniTerminalFrame platform={platform}>
                  <CopyCommandBar
                    command={gitCloneCommand(host, port, shownProject, username)}
                    label={t("首次拉取项目到本地", "Clone the project locally")}
                    testid="guide-cmd-clone"
                  />
                  <CopyCommandBar
                    command={gitCommitAndPushCommand(platform)}
                    label={t("本地写作后推送到 TexBang", "Commit and push local edits")}
                    testid="guide-cmd-push"
                  />
                  <CopyCommandBar
                    command={gitPullCommand()}
                    label={t("拉取网页端最新协作修改", "Pull latest web collaborator edits")}
                    testid="guide-cmd-pull"
                  />
                </MiniTerminalFrame>
              </div>
            </section>
          </>
        ) : (
          <>
            <section className="nx-ssh-step-card">
              <div className="nx-ssh-step-head">
                <StepBadge n={1} tone="pen" />
                <span className="t-ui font-semibold text-ink">
                  {t("在 TexBang 生成专属密钥", "Generate a keypair in TexBang")}
                </span>
              </div>
              <MiniTexBangFrame title={t("我的 SSH 密钥与主机", "My SSH keys & hosts")} activeTab="remote-server">
                <div className="nx-ssh-mini-inline-row">
                  <MiniSlot label={t("密钥名称", "Key name")} value="campus-gpu-key" highlight tone="pen" />
                  <MiniAction label={t("生成密钥", "Generate key")} badge="1" tone="pen" />
                </div>
                <div className="nx-ssh-mini-key-pill">
                  <code>
                    {hasRealOutboundKey
                      ? `${outboundPublicKey!.slice(0, 44)}…`
                      : "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA… texbang:campus-gpu-key"}
                  </code>
                  <MiniAction label={t("复制公钥", "Copy public key")} badge="2" tone="hint" />
                </div>
              </MiniTexBangFrame>
            </section>

            <section className="nx-ssh-step-card">
              <div className="nx-ssh-step-head">
                <StepBadge n={2} tone="pen" />
                <span className="t-ui font-semibold text-ink">
                  {platform === "windows"
                    ? t("用 PowerShell 登录校园网服务器，写入公钥并查信息", "SSH into the campus server via PowerShell & authorize the key")
                    : t("用终端登录校园网服务器，写入公钥并查信息", "SSH into the campus server via Terminal & authorize the key")}
                </span>
              </div>
              <MiniTerminalFrame platform={platform}>
                <CopyCommandBar
                  command={campusServerLoginCommand()}
                  label={t("第一步：登录到有固定 IP 的校园网服务器", "Step A: log in to your campus server")}
                  testid="guide-cmd-ssh-login"
                />
                <CopyCommandBar
                  command={campusServerAuthorizeAndProbeCommand(outboundPublicKey)}
                  label={
                    hasRealOutboundKey
                      ? t("第二步：已自动填入你的真实公钥，登录服务器后直接粘贴运行", "Step B: includes your real generated public key, paste and run on the server")
                      : t("第二步：先完成步骤 1 生成密钥后，这里会自动填入真实公钥", "Step B: generate a key in step 1 first so this command embeds your real key")
                  }
                  testid="guide-cmd-authorize"
                />
                <div className="nx-ssh-mini-term-out-grid">
                  <span className="nx-ssh-mini-out-chip" data-tone="hint">
                    <StepBadge n="A" tone="hint" />
                    <code>USER=zhangsan</code>
                  </span>
                  <span className="nx-ssh-mini-out-chip" data-tone="pen">
                    <StepBadge n="B" tone="pen" />
                    <code>IP=10.16.8.21</code>
                  </span>
                </div>
              </MiniTerminalFrame>
            </section>

            <section className="nx-ssh-step-card">
              <div className="nx-ssh-step-head">
                <StepBadge n={3} tone="pen" />
                <span className="t-ui font-semibold text-ink">
                  {t("回到 TexBang 对应填入主机信息并测试连接", "Fill the host form in TexBang and click Test")}
                </span>
              </div>
              <MiniTexBangFrame title={t("2. SSH 主机表单", "2. SSH Hosts form")} activeTab="remote-server">
                <div className="nx-ssh-mini-grid-2">
                  <MiniSlot label={t("别名", "Alias")} value="gpu01" />
                  <MiniSlot label={t("主机名或 IP", "Hostname or IP")} value="10.16.8.21" badge="B" tone="pen" highlight />
                  <MiniSlot label={t("用户名", "Username")} value="zhangsan" badge="A" tone="hint" highlight />
                  <MiniSlot label={t("端口", "Port")} value="22" />
                  <MiniSlot label={t("SSH 密钥", "SSH key")} value="campus-gpu-key" highlight tone="hint" />
                  <MiniSlot label={t("ProxyJump（可选）", "ProxyJump (optional)")} value={t("直连留空", "Blank if direct")} />
                </div>
                <div className="nx-ssh-mini-row-end">
                  <MiniAction label={t("添加主机", "Add host")} badge="3" tone="pen" />
                  <MiniAction label={t("测试连接", "Test")} badge="4" tone="hint" />
                </div>
              </MiniTexBangFrame>
            </section>
          </>
        )}
      </div>

      <div className="nx-sheet-foot">
        <Button variant="pen" onClick={onClose}>{t("我明白了", "Got it")}</Button>
      </div>
    </Sheet>
  );
}
