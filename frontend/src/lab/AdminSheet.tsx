import { useCallback, useEffect, useState } from "react";
import { download } from "../chrome";
import { Button } from "../ui/Button";
import { Chip, Field, Heading, Segmented, Select } from "../ui/controls";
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
      setError(err instanceof Error ? err.message : "Could not load ops diagnostics.");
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
      setError(err instanceof Error ? err.message : "Could not load admin state.");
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
      setBackupNotice(`Snapshot saved: ${snap.filename} (${kb} KB)`);
      await loadOps(auditFilter);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Backup snapshot failed.");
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
      setError(err instanceof Error ? err.message : "Could not create invite.");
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
      setError(err instanceof Error ? err.message : "Could not revoke invite.");
    }
  };

  const patchUser = async (userId: string, patch: { role?: LabUserRole; status?: "active" | "disabled" }) => {
    setError("");
    try {
      const { user } = await labApi.adminUpdateUser(userId, patch);
      setUsers((prev) => prev.map((row) => (row.id === userId ? user : row)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update member.");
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
      setNotice("Lab settings saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save lab settings.");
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

  return (
    <Sheet open onClose={onClose} label="Lab administration" testid="admin-sheet" width={620}>
      <div className="flex items-center justify-between gap-2">
        <Heading level={2} display>Lab administration</Heading>
        <Segmented
          label="Admin sections"
          value={tab}
          onChange={(next) => setTab(next as Tab)}
          options={[
            { value: "invites", label: "Invites" },
            { value: "members", label: `Members (${users.length})` },
            { value: "settings", label: "Settings" },
            { value: "ops", label: "Ops & Audit" },
          ]}
        />
      </div>

      {error ? <p role="alert" className="t-meta mt-2 text-error">{error}</p> : null}
      {notice ? <p role="status" className="t-meta mt-2 text-ink-2">{notice}</p> : null}

      {loading ? (
        <p className="t-meta mt-4 text-ink-3">Loading lab data…</p>
      ) : tab === "invites" ? (
        <div className="mt-4 flex flex-col gap-4">
          <div className="flex flex-col gap-2">
            <label htmlFor="invite-email" className="nx-sheet-label block">
              Invite member by email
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
                aria-label="Invited role"
                className="nx-field"
                value={inviteRole}
                data-testid="admin-invite-role"
                onChange={(e) => setInviteRole(e.target.value as LabUserRole)}
              >
                <option value="member">Member</option>
                <option value="admin">Admin</option>
              </Select>
              <Select
                aria-label="Expiry"
                className="nx-field"
                value={inviteTtl}
                onChange={(e) => setInviteTtl(e.target.value)}
              >
                <option value="24">24 hours</option>
                <option value="72">3 days</option>
                <option value="168">7 days</option>
              </Select>
              <Button
                variant="pen"
                disabled={!inviteEmail.trim() || creating}
                data-testid="admin-create-invite"
                onClick={() => void createInvite()}
              >
                {creating ? "Creating…" : "Create link"}
              </Button>
            </div>
          </div>

          {created ? (
            <div className="rounded border border-surface-3 bg-surround p-3" data-testid="created-invite-box">
              <p className="t-meta text-ink-2">
                One-time registration link for <strong>{created.invite.email}</strong>
                {copied ? " (copied to clipboard)" : ""}:
              </p>
              <div className="mt-2 flex items-center gap-2">
                <Field
                  readOnly
                  value={created.inviteUrl}
                  aria-label="Registration URL"
                  data-testid="created-invite-url"
                  className="nx-field-mono"
                />
                <Button size="sm" onClick={() => void copyLink(created.inviteUrl)}>
                  {copied ? "Copied" : "Copy"}
                </Button>
              </div>
              <p className="t-micro mt-1.5 text-ink-3">{created.emailDetail}</p>
            </div>
          ) : null}

          <div className="flex flex-col gap-1.5">
            <div className="t-meta font-semibold text-ink-2">Recent invitations</div>
            {invites.length === 0 ? (
              <p className="t-meta text-ink-3">No invitations created yet.</p>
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
                        {inv.role} · created {ago(inv.createdAt * 1000)}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <Chip>{inv.status}</Chip>
                      {inv.status === "pending" ? (
                        <Button
                          variant="quiet"
                          size="sm"
                          className="!text-error"
                          data-testid={`revoke-invite-${inv.id}`}
                          onClick={() => void revokeInvite(inv.id)}
                        >
                          Revoke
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
            <p className="t-meta text-ink-3">No lab members registered yet.</p>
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
                      {u.status === "disabled" ? " (disabled)" : ""}
                    </div>
                    <div className="truncate t-micro text-ink-3">{u.email}</div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Select
                      aria-label={`Role for ${u.email}`}
                      className="nx-field"
                      value={u.role}
                      onChange={(e) => void patchUser(u.id, { role: e.target.value as LabUserRole })}
                    >
                      <option value="member">Member</option>
                      <option value="admin">Admin</option>
                    </Select>
                    <Button
                      variant="quiet"
                      size="sm"
                      className={u.status === "active" ? "!text-error" : ""}
                      onClick={() =>
                        void patchUser(u.id, { status: u.status === "active" ? "disabled" : "active" })
                      }
                    >
                      {u.status === "active" ? "Disable" : "Enable"}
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
              <div className="t-meta font-semibold text-ink-2">Execution sandbox (bubblewrap)</div>
              {sandboxStatus ? (
                <Chip data-testid="sandbox-status-chip">
                  {sandboxStatus.active ? `Active (${sandboxStatus.mode})` : `Inactive (${sandboxStatus.mode})`}
                </Chip>
              ) : null}
            </div>
            {sandboxStatus ? (
              <p className="t-micro mt-1.5 text-ink-3">
                {sandboxStatus.version || "bwrap"} · {sandboxStatus.reason}
              </p>
            ) : (
              <p className="t-micro mt-1.5 text-ink-3">Checking sandbox status...</p>
            )}
          </div>

          <div className="rounded border border-surface-3 bg-surround p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="t-meta font-semibold text-ink-2">SQLite online backup</div>
                <p className="t-micro text-ink-3">
                  Creates a consistent WAL snapshot without stopping active collaborators.
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  disabled={opsBusy}
                  data-testid="admin-create-backup"
                  onClick={() => void createBackupSnapshot()}
                >
                  Create snapshot
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={opsBusy}
                  data-testid="admin-download-backup"
                  onClick={() => void download(labApi.adminBackupDownloadUrl(), "texbang-backup.db", "the database backup")}
                >
                  Download .db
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
                Recent audit events ({auditTotal})
              </div>
              <div className="flex items-center gap-2">
                <Select
                  aria-label="Filter audit events"
                  className="nx-field"
                  value={auditFilter}
                  data-testid="admin-audit-filter"
                  onChange={(e) => setAuditFilter(e.target.value)}
                >
                  <option value="">All events</option>
                  <option value="auth.">Authentication</option>
                  <option value="admin.">Administration</option>
                  <option value="project.">Project sharing</option>
                  <option value="ssh.">SSH credentials</option>
                  <option value="agent.">Agent tokens</option>
                </Select>
                <Button size="sm" variant="quiet" disabled={opsBusy} onClick={() => void loadOps(auditFilter)}>
                  Refresh
                </Button>
              </div>
            </div>
            {auditEntries.length === 0 ? (
              <p className="t-meta text-ink-3">No audit events recorded yet.</p>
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
          <div className="t-meta font-semibold text-ink-2">Optional SMTP (for email invites)</div>
          <div className="grid grid-cols-2 gap-2">
            <Field placeholder="SMTP host" value={smtpHost} onChange={(e) => setSmtpHost(e.target.value)} />
            <Field placeholder="Port (587)" value={smtpPort} onChange={(e) => setSmtpPort(e.target.value)} />
            <Field placeholder="Username" value={smtpUser} onChange={(e) => setSmtpUser(e.target.value)} />
            <Field
              type="password"
              placeholder={settings?.smtp.hasPassword ? "Password (saved)" : "Password"}
              value={smtpPass}
              onChange={(e) => setSmtpPass(e.target.value)}
            />
            <Field placeholder="From address" value={smtpFrom} onChange={(e) => setSmtpFrom(e.target.value)} />
          </div>

          <div className="t-meta mt-2 font-semibold text-ink-2">Shared lab LLM gateway (optional)</div>
          <div className="grid grid-cols-2 gap-2">
            <Field
              placeholder="Base URL (e.g. http://localhost:8000/v1)"
              value={llmBaseUrl}
              onChange={(e) => setLlmBaseUrl(e.target.value)}
            />
            <Field placeholder="Default model" value={llmModel} onChange={(e) => setLlmModel(e.target.value)} />
            <Field
              type="password"
              placeholder={settings?.llmGateway.hasApiKey ? "API key (saved)" : "API key"}
              value={llmApiKey}
              onChange={(e) => setLlmApiKey(e.target.value)}
            />
          </div>

          <div className="t-meta mt-2 font-semibold text-ink-2">Execution sandbox & reverse proxy</div>
          <div className="grid grid-cols-2 gap-2">
            <Select
              aria-label="Sandbox mode"
              className="nx-field"
              value={sandboxMode}
              onChange={(e) => setSandboxMode(e.target.value as "strict" | "auto" | "off")}
            >
              <option value="auto">Sandbox: Auto (bubblewrap when available)</option>
              <option value="strict">Sandbox: Strict (require bubblewrap)</option>
              <option value="off">Sandbox: Off</option>
            </Select>
            <Field
              placeholder="Trusted proxies (127.0.0.1,::1)"
              value={trustedProxies}
              onChange={(e) => setTrustedProxies(e.target.value)}
            />
          </div>

          <div className="flex justify-end">
            <Button variant="pen" disabled={savingSettings} onClick={() => void saveSettings()}>
              {savingSettings ? "Saving…" : "Save settings"}
            </Button>
          </div>
        </div>
      )}

      <div className="nx-sheet-foot">
        <Button onClick={onClose}>Close</Button>
      </div>
    </Sheet>
  );
}
