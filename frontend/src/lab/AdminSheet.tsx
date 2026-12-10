import { useCallback, useEffect, useState } from "react";
import { download } from "../chrome";
import { pick, usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Chip, Field, Heading, SecretField, Segmented, Select } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { ago } from "../when";
import {
  labApi,
  type AuditLogEntry,
  type CreateInviteResult,
  type LabAdminSettings,
  type LabInvite,
  type LabUser,
  type LabUserRole,
  type SandboxStatus,
} from "./api";

type Tab = "invites" | "members" | "settings" | "ops";

/** Administrator console for issuing email-locked registration links, managing
 *  lab accounts, and configuring shared server settings. */
export default function AdminSheet({ onClose }: { onClose: () => void }) {
  const t = usePick();
  const [tab, setTab] = useState<Tab>("invites");
  const [users, setUsers] = useState<LabUser[]>([]);
  const [invites, setInvites] = useState<LabInvite[]>([]);
  const [settings, setSettings] = useState<LabAdminSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Invite creation form
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<LabUserRole>("member");
  const [inviteTtl, setInviteTtl] = useState("72");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreateInviteResult | null>(null);
  const [copied, setCopied] = useState(false);

  // Settings form state
  const [smtpHost, setSmtpHost] = useState("");
  const [smtpPort, setSmtpPort] = useState("587");
  const [smtpUser, setSmtpUser] = useState("");
  const [smtpPass, setSmtpPass] = useState("");
  const [smtpFrom, setSmtpFrom] = useState("");
  const [llmBaseUrl, setLlmBaseUrl] = useState("");
  const [llmModel, setLlmModel] = useState("");
  const [llmApiKey, setLlmApiKey] = useState("");
  const [sandboxMode, setSandboxMode] = useState<"strict" | "auto" | "off">("auto");
  const [trustedProxies, setTrustedProxies] = useState("127.0.0.1,::1");
  const [savingSettings, setSavingSettings] = useState(false);

  // Ops & Audit state
  const [sandboxStatus, setSandboxStatus] = useState<SandboxStatus | null>(null);
  const [auditEntries, setAuditEntries] = useState<AuditLogEntry[]>([]);
  const [auditTotal, setAuditTotal] = useState(0);
  const [auditFilter, setAuditFilter] = useState("");
  const [opsBusy, setOpsBusy] = useState(false);
  const [backupNotice, setBackupNotice] = useState("");

  const loadOps = useCallback(async (actionFilter = "") => {
    setOpsBusy(true);
    try {
      const [sb, aud] = await Promise.all([
        labApi.adminSandbox(),
        labApi.adminAudit({ limit: 50, action: actionFilter }),
      ]);
      setSandboxStatus(sb);
      setAuditEntries(aud.entries);
      setAuditTotal(aud.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法加载运维诊断信息。", "Could not load ops diagnostics."));
    } finally {
      setOpsBusy(false);
    }
  }, []);

  const loadAll = useCallback(async () => {
    setError("");
    setLoading(true);
    try {
      const [uRes, iRes, sRes] = await Promise.all([
        labApi.adminUsers(),
        labApi.adminInvites(),
        labApi.adminSettings(),
      ]);
      setUsers(uRes.users);
      setInvites(iRes.invites);
      setSettings(sRes);
      setSmtpHost(sRes.smtp.host ?? "");
      setSmtpPort(String(sRes.smtp.port ?? 587));
      setSmtpUser(sRes.smtp.username ?? "");
      setSmtpFrom(sRes.smtp.sender ?? "");
      setLlmBaseUrl(sRes.llmGateway.baseUrl ?? "");
      setLlmModel(sRes.llmGateway.model ?? "");
      setSandboxMode(sRes.sandbox.mode ?? "auto");
      setTrustedProxies(sRes.trustedProxies.cidrs ?? "127.0.0.1,::1");
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法加载管理状态。", "Could not load admin state."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (tab === "ops") {
      void loadOps(auditFilter);
    }
  }, [tab, auditFilter, loadOps]);

  const createBackupSnapshot = async () => {
    setOpsBusy(true);
    setError("");
    setBackupNotice("");
    try {
      const snap = await labApi.adminCreateBackup();
      const kb = Math.max(1, Math.round(snap.sizeBytes / 1024));
      setBackupNotice(pick(`已保存快照：${snap.filename} (${kb} KB)`, `Snapshot saved: ${snap.filename} (${kb} KB)`));
      await loadOps(auditFilter);
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("备份快照创建失败。", "Backup snapshot failed."));
    } finally {
      setOpsBusy(false);
    }
  };

  const createInvite = async () => {
    const email = inviteEmail.trim();
    if (!email || creating) return;
    setCreating(true);
    setError("");
    setNotice("");
    setCopied(false);
    try {
      const ttl = Math.max(1, Math.min(720, Number.parseInt(inviteTtl, 10) || 72));
      const res = await labApi.adminCreateInvite({
        email,
        role: inviteRole,
        ttlHours: ttl,
        sendEmail: true,
      });
      setCreated(res);
      setInviteEmail("");
      setInvites((prev) => [res.invite, ...prev.filter((row) => row.id !== res.invite.id)]);
      try {
        await navigator.clipboard.writeText(res.inviteUrl);
        setCopied(true);
      } catch {
        // Clipboard may be unavailable; link remains visible for manual copy.
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法创建邀请链接。", "Could not create invite."));
    } finally {
      setCreating(false);
    }
  };

  const revokeInvite = async (inviteId: string) => {
    setError("");
    try {
      const { invite } = await labApi.adminRevokeInvite(inviteId);
      setInvites((prev) => prev.map((row) => (row.id === inviteId ? invite : row)));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法撤销邀请。", "Could not revoke invite."));
    }
  };

  const patchUser = async (userId: string, patch: { role?: LabUserRole; status?: "active" | "disabled" }) => {
    setError("");
    try {
      const { user } = await labApi.adminUpdateUser(userId, patch);
      setUsers((prev) => prev.map((row) => (row.id === userId ? user : row)));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法更新成员信息。", "Could not update member."));
    }
  };

  const saveSettings = async () => {
    setSavingSettings(true);
    setError("");
    setNotice("");
    try {
      const updated = await labApi.adminSaveSettings({
        smtp: {
          host: smtpHost.trim(),
          port: Number.parseInt(smtpPort, 10) || 587,
          username: smtpUser.trim(),
          password: smtpPass,
          sender: smtpFrom.trim(),
          useTls: true,
        },
        llmGateway: {
          provider: llmBaseUrl.trim() ? "openai" : "",
          baseUrl: llmBaseUrl.trim(),
          model: llmModel.trim(),
          apiKey: llmApiKey,
        },
        sandbox: { mode: sandboxMode },
        trustedProxies: { cidrs: trustedProxies.trim() },
      });
      setSettings(updated);
      setSmtpPass("");
      setLlmApiKey("");
      setNotice(pick("实验室设置已保存。", "Lab settings saved."));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法保存实验室设置。", "Could not save lab settings."));
    } finally {
      setSavingSettings(false);
    }
  };

  const copyLink = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const inviteStatusLabel = (status: string) =>
    status === "pending"
      ? t("待使用", "pending")
      : status === "used"
        ? t("已使用", "used")
        : status === "revoked"
          ? t("已撤销", "revoked")
          : status === "expired"
            ? t("已过期", "expired")
            : status;

  const roleLabel = (role: LabUserRole) =>
    role === "admin" ? t("管理员", "admin") : t("成员", "member");

  return (
    <Sheet open onClose={onClose} label={t("实验室管理", "Lab administration")} testid="admin-sheet" width={620}>
      <div className="flex items-center justify-between gap-2">
        <Heading level={2} display>{t("实验室管理", "Lab administration")}</Heading>
        <Segmented
          label={t("管理分区", "Admin sections")}
          value={tab}
          onChange={(next) => setTab(next as Tab)}
          options={[
            { value: "invites", label: t("邀请", "Invites") },
            { value: "members", label: t(`成员 (${users.length})`, `Members (${users.length})`) },
            { value: "settings", label: t("设置", "Settings") },
            { value: "ops", label: t("运维与审计", "Ops & Audit") },
          ]}
        />
      </div>

      {error ? <p role="alert" className="t-meta mt-2 text-error">{error}</p> : null}
      {notice ? <p role="status" className="t-meta mt-2 text-ink-2">{notice}</p> : null}

      {loading ? (
        <p className="t-meta mt-4 text-ink-3">{t("正在加载实验室数据…", "Loading lab data…")}</p>
      ) : tab === "invites" ? (
        <div className="mt-4 flex flex-col gap-4">
          <div className="flex flex-col gap-2">
            <label htmlFor="invite-email" className="nx-sheet-label block">
              {t("通过邮箱邀请成员", "Invite member by email")}
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <Field
                id="invite-email"
                type="email"
                placeholder="member@lab.edu"
                value={inviteEmail}
                data-testid="admin-invite-email"
                onChange={(e) => setInviteEmail(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void createInvite();
                }}
              />
              <Select
                aria-label={t("邀请角色", "Invited role")}
                className="nx-field"
                value={inviteRole}
                data-testid="admin-invite-role"
                onChange={(e) => setInviteRole(e.target.value as LabUserRole)}
              >
                <option value="member">{t("成员", "Member")}</option>
                <option value="admin">{t("管理员", "Admin")}</option>
              </Select>
              <Select
                aria-label={t("有效期", "Expiry")}
                className="nx-field"
                value={inviteTtl}
                onChange={(e) => setInviteTtl(e.target.value)}
              >
                <option value="24">{t("24 小时", "24 hours")}</option>
                <option value="72">{t("3 天", "3 days")}</option>
                <option value="168">{t("7 天", "7 days")}</option>
              </Select>
              <Button
                variant="pen"
                disabled={!inviteEmail.trim() || creating}
                data-testid="admin-create-invite"
                onClick={() => void createInvite()}
              >
                {creating ? t("正在创建…", "Creating…") : t("生成链接", "Create link")}
              </Button>
            </div>
          </div>

          {created ? (
            <div className="rounded border border-surface-3 bg-surround p-3" data-testid="created-invite-box">
              <p className="t-meta text-ink-2">
                {t("一次性注册链接（收件人：", "One-time registration link for ")}
                <strong>{created.invite.email}</strong>
                {t("）", "")}
                {copied ? t("（已复制到剪贴板）", " (copied to clipboard)") : ""}
                {t("：", ":")}
              </p>
              <div className="mt-2 flex items-center gap-2">
                <Field
                  readOnly
                  value={created.inviteUrl}
                  aria-label={t("注册链接", "Registration URL")}
                  data-testid="created-invite-url"
                  className="nx-field-mono"
                />
                <Button size="sm" onClick={() => void copyLink(created.inviteUrl)}>
                  {copied ? t("已复制", "Copied") : t("复制", "Copy")}
                </Button>
              </div>
              <p className="t-micro mt-1.5 text-ink-3">{created.emailDetail}</p>
            </div>
          ) : null}

          <div className="flex flex-col gap-1.5">
            <div className="t-meta font-semibold text-ink-2">{t("近期邀请", "Recent invitations")}</div>
            {invites.length === 0 ? (
              <p className="t-meta text-ink-3">{t("尚未创建任何邀请。", "No invitations created yet.")}</p>
            ) : (
              <ul className="flex flex-col gap-1.5" data-testid="admin-invite-list">
                {invites.map((inv) => (
                  <li
                    key={inv.id}
                    className="flex items-center justify-between gap-2 rounded border border-surface-3 px-2.5 py-1.5"
                  >
                    <div className="min-w-0">
                      <div className="truncate t-ui text-ink">{inv.email}</div>
                      <div className="t-micro text-ink-3">
                        {roleLabel(inv.role)} · {t("创建于 ", "created ")}{ago(inv.createdAt * 1000)}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <Chip>{inviteStatusLabel(inv.status)}</Chip>
                      {inv.status === "pending" ? (
                        <Button
                          variant="quiet"
                          size="sm"
                          className="!text-error"
                          data-testid={`revoke-invite-${inv.id}`}
                          onClick={() => void revokeInvite(inv.id)}
                        >
                          {t("撤销", "Revoke")}
                        </Button>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      ) : tab === "members" ? (
        <div className="mt-4 flex flex-col gap-2">
          {users.length === 0 ? (
            <p className="t-meta text-ink-3">{t("尚无已注册的实验室成员。", "No lab members registered yet.")}</p>
          ) : (
            <ul className="flex flex-col gap-1.5" data-testid="admin-member-list">
              {users.map((u) => (
                <li
                  key={u.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-surface-3 px-2.5 py-2"
                >
                  <div className="min-w-0">
                    <div className="truncate t-ui font-medium text-ink">
                      {u.displayName}
                      {u.status === "disabled" ? t("（已停用）", " (disabled)") : ""}
                    </div>
                    <div className="truncate t-micro text-ink-3">{u.email}</div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Select
                      aria-label={t(`${u.email} 的角色`, `Role for ${u.email}`)}
                      className="nx-field"
                      value={u.role}
                      onChange={(e) => void patchUser(u.id, { role: e.target.value as LabUserRole })}
                    >
                      <option value="member">{t("成员", "Member")}</option>
                      <option value="admin">{t("管理员", "Admin")}</option>
                    </Select>
                    <Button
                      variant="quiet"
                      size="sm"
                      className={u.status === "active" ? "!text-error" : ""}
                      onClick={() =>
                        void patchUser(u.id, { status: u.status === "active" ? "disabled" : "active" })
                      }
                    >
                      {u.status === "active" ? t("停用", "Disable") : t("启用", "Enable")}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : tab === "ops" ? (
        <div className="mt-4 flex flex-col gap-4" data-testid="admin-ops-panel">
          <div className="rounded border border-surface-3 bg-surround p-3">
            <div className="flex items-center justify-between gap-2">
              <div className="t-meta font-semibold text-ink-2">{t("执行沙箱 (bubblewrap)", "Execution sandbox (bubblewrap)")}</div>
              {sandboxStatus ? (
                <Chip data-testid="sandbox-status-chip">
                  {sandboxStatus.active
                    ? t(`已启用 (${sandboxStatus.mode})`, `Active (${sandboxStatus.mode})`)
                    : t(`未启用 (${sandboxStatus.mode})`, `Inactive (${sandboxStatus.mode})`)}
                </Chip>
              ) : null}
            </div>
            {sandboxStatus ? (
              <p className="t-micro mt-1.5 text-ink-3">
                {sandboxStatus.version || "bwrap"} · {sandboxStatus.reason}
              </p>
            ) : (
              <p className="t-micro mt-1.5 text-ink-3">{t("正在检查沙箱状态…", "Checking sandbox status...")}</p>
            )}
          </div>

          <div className="rounded border border-surface-3 bg-surround p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="t-meta font-semibold text-ink-2">{t("SQLite 在线备份", "SQLite online backup")}</div>
                <p className="t-micro text-ink-3">
                  {t(
                    "无需中断在线协作者即可创建一致的 WAL 快照。",
                    "Creates a consistent WAL snapshot without stopping active collaborators.",
                  )}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  disabled={opsBusy}
                  data-testid="admin-create-backup"
                  onClick={() => void createBackupSnapshot()}
                >
                  {t("创建快照", "Create snapshot")}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={opsBusy}
                  data-testid="admin-download-backup"
                  onClick={() => void download(labApi.adminBackupDownloadUrl(), "texbang-backup.db", pick("数据库备份", "the database backup"))}
                >
                  {t("下载 .db", "Download .db")}
                </Button>
              </div>
            </div>
            {backupNotice ? (
              <p className="t-micro mt-2 text-ok" data-testid="admin-backup-notice">
                {backupNotice}
              </p>
            ) : null}
          </div>

          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="t-meta font-semibold text-ink-2">
                {t(`近期审计事件 (${auditTotal})`, `Recent audit events (${auditTotal})`)}
              </div>
              <div className="flex items-center gap-2">
                <Select
                  aria-label={t("筛选审计事件", "Filter audit events")}
                  className="nx-field"
                  value={auditFilter}
                  data-testid="admin-audit-filter"
                  onChange={(e) => setAuditFilter(e.target.value)}
                >
                  <option value="">{t("全部事件", "All events")}</option>
                  <option value="auth.">{t("身份认证", "Authentication")}</option>
                  <option value="admin.">{t("管理操作", "Administration")}</option>
                  <option value="project.">{t("项目共享", "Project sharing")}</option>
                  <option value="ssh.">{t("SSH 凭据", "SSH credentials")}</option>
                  <option value="agent.">{t("助手令牌", "Agent tokens")}</option>
                </Select>
                <Button size="sm" variant="quiet" disabled={opsBusy} onClick={() => void loadOps(auditFilter)}>
                  {t("刷新", "Refresh")}
                </Button>
              </div>
            </div>
            {auditEntries.length === 0 ? (
              <p className="t-meta text-ink-3">{t("暂无审计事件记录。", "No audit events recorded yet.")}</p>
            ) : (
              <ul className="flex max-h-60 flex-col gap-1 overflow-auto" data-testid="admin-audit-list">
                {auditEntries.map((entry) => (
                  <li
                    key={entry.id}
                    className="flex items-center justify-between gap-2 rounded border border-surface-3 px-2.5 py-1.5"
                  >
                    <div className="min-w-0">
                      <div className="truncate t-micro font-medium text-ink">
                        {entry.action}
                        {entry.targetId ? ` · ${entry.targetType}:${entry.targetId}` : ""}
                      </div>
                      <div className="truncate t-micro text-ink-3">
                        {entry.actorId} ({entry.actorType})
                        {entry.ipAddress ? ` · ${entry.ipAddress}` : ""}
                      </div>
                    </div>
                    <span className="shrink-0 t-micro text-ink-3">{ago(entry.at * 1000)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      ) : (
        <div className="mt-4 flex flex-col gap-3">
          {settings?.selfRegistration ? (
            <div
              className="rounded border border-surface-3 bg-surround p-3"
              data-testid="admin-self-registration-status"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="t-meta font-semibold text-ink-2">
                  {t("开放成员自助注册（仅部署时可设）", "Open member self-registration (deployment-time only)")}
                </div>
                <Chip>
                  {settings.selfRegistration.enabled
                    ? t("已开启（非管理员）", "Enabled (non-admin)")
                    : t("已关闭（仅邀请）", "Disabled (invite-only)")}
                </Chip>
              </div>
              <p className="t-micro mt-1 text-ink-3">
                {t(
                  "该策略在服务启动时由 TEXBANG_ALLOW_SELF_REGISTER 或 --allow-self-register 锁定，部署后不可在线修改。开启时需同时配置下方 SMTP 服务以发送验证注册链接。",
                  "Locked at process startup by TEXBANG_ALLOW_SELF_REGISTER or --allow-self-register and immutable at runtime. SMTP below must be configured to send verification links when enabled.",
                )}
              </p>
            </div>
          ) : null}

          <div className="t-meta font-semibold text-ink-2">{t("可选 SMTP 配置（用于发送邀请邮件）", "Optional SMTP (for email invites)")}</div>
          <div className="grid grid-cols-2 gap-2">
            <Field placeholder={t("SMTP 主机", "SMTP host")} value={smtpHost} onChange={(e) => setSmtpHost(e.target.value)} />
            <Field placeholder={t("端口 (587)", "Port (587)")} value={smtpPort} onChange={(e) => setSmtpPort(e.target.value)} />
            <Field placeholder={t("用户名", "Username")} value={smtpUser} onChange={(e) => setSmtpUser(e.target.value)} />
            <Field
              type="password"
              autoComplete="new-password"
              data-lpignore="true"
              data-1p-ignore="true"
              placeholder={settings?.smtp.hasPassword ? t("密码（已保存）", "Password (saved)") : t("密码", "Password")}
              value={smtpPass}
              onChange={(e) => setSmtpPass(e.target.value)}
            />
            <Field placeholder={t("发件人地址", "From address")} value={smtpFrom} onChange={(e) => setSmtpFrom(e.target.value)} />
          </div>

          <div className="t-meta mt-2 font-semibold text-ink-2">{t("实验室共享 LLM 网关（可选）", "Shared lab LLM gateway (optional)")}</div>
          <div className="grid grid-cols-2 gap-2">
            <Field
              autoComplete="off"
              data-form-type="other"
              placeholder={t("Base URL（如 http://localhost:8000/v1）", "Base URL (e.g. http://localhost:8000/v1)")}
              value={llmBaseUrl}
              onChange={(e) => setLlmBaseUrl(e.target.value)}
            />
            <Field autoComplete="off" data-form-type="other" placeholder={t("默认模型", "Default model")} value={llmModel} onChange={(e) => setLlmModel(e.target.value)} />
            <SecretField
              revealLabel={t("显示密钥", "Show key")}
              hideLabel={t("隐藏密钥", "Hide key")}
              placeholder={settings?.llmGateway.hasApiKey ? t("API Key（已保存）", "API key (saved)") : t("API Key", "API key")}
              value={llmApiKey}
              onChange={(e) => setLlmApiKey(e.target.value)}
            />
          </div>

          <div className="t-meta mt-2 font-semibold text-ink-2">{t("执行沙箱与反向代理", "Execution sandbox & reverse proxy")}</div>
          <div className="grid grid-cols-2 gap-2">
            <Select
              aria-label={t("沙箱模式", "Sandbox mode")}
              className="nx-field"
              value={sandboxMode}
              onChange={(e) => setSandboxMode(e.target.value as "strict" | "auto" | "off")}
            >
              <option value="auto">{t("沙箱：自动（可用时启用 bubblewrap）", "Sandbox: Auto (bubblewrap when available)")}</option>
              <option value="strict">{t("沙箱：严格（必须启用 bubblewrap）", "Sandbox: Strict (require bubblewrap)")}</option>
              <option value="off">{t("沙箱：关闭", "Sandbox: Off")}</option>
            </Select>
            <Field
              placeholder={t("受信代理 CIDR (127.0.0.1,::1)", "Trusted proxies (127.0.0.1,::1)")}
              value={trustedProxies}
              onChange={(e) => setTrustedProxies(e.target.value)}
            />
          </div>

          <div className="flex justify-end">
            <Button variant="pen" disabled={savingSettings} onClick={() => void saveSettings()}>
              {savingSettings ? t("正在保存…", "Saving…") : t("保存设置", "Save settings")}
            </Button>
          </div>
        </div>
      )}

      <div className="nx-sheet-foot">
        <Button onClick={onClose}>{t("关闭", "Close")}</Button>
      </div>
    </Sheet>
  );
}
