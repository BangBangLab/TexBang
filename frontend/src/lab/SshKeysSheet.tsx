import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { pick, usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Chip, Field, Heading, Segmented, Select, TextArea } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { ago } from "../when";
import {
  labApi,
  type GitSshInfo,
  type LabClientSshKey,
  type LabSshHost,
  type LabSshKey,
} from "./api";
import { resolveGitSshHost, type SshGuideMode } from "./ssh-guide/commands";

const SshGuideSheet = lazy(() => import("./ssh-guide/SshGuideSheet"));

/** Personal isolated SSH manager covering both inbound Git-over-SSH public keys
 *  and outbound campus-server SSH keys & hosts. */
export default function SshKeysSheet({
  onClose,
  initialTab = "git-push",
  projectId,
}: {
  onClose: () => void;
  initialTab?: SshGuideMode;
  projectId?: string;
}) {
  const t = usePick();
  const [tab, setTab] = useState<SshGuideMode>(initialTab);
  const [guideOpen, setGuideOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Inbound Git-over-SSH state
  const [gitInfo, setGitInfo] = useState<GitSshInfo | null>(null);
  const [clientKeys, setClientKeys] = useState<LabClientSshKey[]>([]);
  const [deviceName, setDeviceName] = useState("");
  const [publicKeyText, setPublicKeyText] = useState("");
  const [addingClientKey, setAddingClientKey] = useState(false);

  // Outbound remote-server state
  const [keys, setKeys] = useState<LabSshKey[]>([]);
  const [hosts, setHosts] = useState<LabSshHost[]>([]);
  const [keyName, setKeyName] = useState("");
  const [creatingKey, setCreatingKey] = useState(false);
  const [alias, setAlias] = useState("");
  const [hostname, setHostname] = useState("");
  const [port, setPort] = useState("22");
  const [username, setUsername] = useState("");
  const [keyId, setKeyId] = useState("");
  const [proxyJump, setProxyJump] = useState("");
  const [creatingHost, setCreatingHost] = useState(false);
  const [testingHost, setTestingHost] = useState("");

  const load = useCallback(async () => {
    setError("");
    setLoading(true);
    try {
      const [infoRes, ckRes, kRes, hRes] = await Promise.all([
        labApi.gitSshInfo().catch(() => null),
        labApi.clientSshKeys().catch(() => ({ keys: [] })),
        labApi.sshKeys(),
        labApi.sshUserHosts(),
      ]);
      setGitInfo(infoRes);
      setClientKeys(ckRes.keys);
      setKeys(kRes.keys);
      setHosts(hRes.hosts.filter((h) => typeof h.id === "string"));
      if (kRes.keys.length > 0) {
        setKeyId((current) => current || kRes.keys[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法加载 SSH 凭据。", "Could not load SSH credentials."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const addClientKey = async () => {
    if (!deviceName.trim() || !publicKeyText.trim() || addingClientKey) return;
    setAddingClientKey(true);
    setError("");
    setNotice("");
    try {
      const { key } = await labApi.addClientSshKey(deviceName.trim(), publicKeyText.trim());
      setClientKeys((prev) => [key, ...prev]);
      setDeviceName("");
      setPublicKeyText("");
      setNotice(pick(`已添加本机公钥「${key.name}」。`, `Added client public key "${key.name}".`));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法添加本机 SSH 公钥。", "Could not add client SSH public key."));
    } finally {
      setAddingClientKey(false);
    }
  };

  const removeClientKey = async (id: string) => {
    setError("");
    try {
      await labApi.deleteClientSshKey(id);
      setClientKeys((prev) => prev.filter((k) => k.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法删除本机公钥。", "Could not delete client public key."));
    }
  };

  const generateKey = async () => {
    if (!keyName.trim() || creatingKey) return;
    setCreatingKey(true);
    setError("");
    setNotice("");
    try {
      const { key } = await labApi.createSshKey(keyName.trim());
      setKeys((prev) => [key, ...prev]);
      setKeyId(key.id);
      setKeyName("");
      setNotice(pick(`已生成密钥「${key.name}」，可点击左下角图文教程获取一键配置命令。`, `Generated key "${key.name}". Open Visual guide below for the ready-to-run server command.`));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法生成 SSH 密钥。", "Could not generate SSH key."));
    } finally {
      setCreatingKey(false);
    }
  };

  const removeKey = async (id: string) => {
    setError("");
    try {
      await labApi.deleteSshKey(id);
      setKeys((prev) => prev.filter((k) => k.id !== id));
      setKeyId((current) => (current === id ? "" : current));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法删除 SSH 密钥。", "Could not delete SSH key."));
    }
  };

  const copyPub = async (pub: string) => {
    try {
      await navigator.clipboard.writeText(pub);
      setNotice(pick("公钥已复制到剪贴板。", "Public key copied to clipboard."));
    } catch {
      setNotice(pick("请在下方手动选中并复制公钥。", "Select and copy the public key below."));
    }
  };

  const addHost = async () => {
    if (!alias.trim() || !hostname.trim() || !username.trim() || creatingHost) return;
    setCreatingHost(true);
    setError("");
    setNotice("");
    try {
      const { host } = await labApi.createSshHost({
        alias: alias.trim(),
        hostname: hostname.trim(),
        username: username.trim(),
        port: Number.parseInt(port, 10) || 22,
        keyId: keyId || null,
        proxyJump: proxyJump.trim(),
      });
      setHosts((prev) => [...prev, host]);
      setAlias("");
      setHostname("");
      setUsername("");
      setProxyJump("");
      setNotice(pick(`已保存 SSH 主机「${host.alias}」。`, `Saved SSH host "${host.alias}".`));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法保存 SSH 主机。", "Could not save SSH host."));
    } finally {
      setCreatingHost(false);
    }
  };

  const removeHost = async (id: string) => {
    setError("");
    try {
      await labApi.deleteSshHost(id);
      setHosts((prev) => prev.filter((h) => h.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法删除 SSH 主机。", "Could not delete SSH host."));
    }
  };

  const testHost = async (id: string) => {
    setTestingHost(id);
    setError("");
    setNotice("");
    try {
      const res = await labApi.testSshHost(id);
      setNotice(pick(`连接正常，远程主目录：${res.home}`, `Connected cleanly. Remote home directory: ${res.home}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("SSH 连接失败。", "SSH connection failed."));
    } finally {
      setTestingHost("");
    }
  };

  const selectedOutboundKey = keys.find((k) => k.id === keyId) ?? keys[0];
  const resolvedHost = resolveGitSshHost(gitInfo);

  return (
    <Sheet open onClose={onClose} label={t("我的 SSH 密钥与主机", "My SSH keys & hosts")} testid="ssh-keys-sheet" width={620}>
      <Heading level={2} display>{t("我的 SSH 密钥与主机", "My SSH keys & hosts")}</Heading>

      <div className="mt-3">
        <Segmented<SshGuideMode>
          value={tab}
          onChange={(next) => {
            setTab(next);
            setError("");
            setNotice("");
          }}
          size="sm"
          label={t("SSH 管理模式", "SSH management mode")}
          testid="ssh-keys-tabs"
          options={[
            {
              value: "git-push",
              label: t("本机 Git 推送（笔记本 -> TexBang）", "Local Git push (Laptop -> TexBang)"),
              testid: "ssh-tab-git-push",
            },
            {
              value: "remote-server",
              label: t("校园网服务器（TexBang -> 服务器）", "Campus server (TexBang -> Server)"),
              testid: "ssh-tab-remote-server",
            },
          ]}
        />
      </div>

      {error ? <p role="alert" className="t-meta mt-2 text-error">{error}</p> : null}
      {notice ? <p role="status" className="t-meta mt-2 text-ink-2">{notice}</p> : null}

      {loading ? (
        <p className="t-meta mt-4 text-ink-3">{t("正在加载…", "Loading…")}</p>
      ) : tab === "git-push" ? (
        <div className="mt-4 flex flex-col gap-4" data-testid="ssh-git-push-panel">
          <div className="nx-git-ssh-status-bar">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Chip>{gitInfo?.enabled ? t("Git SSH 已启用", "Git SSH active") : t("未启用", "Disabled")}</Chip>
                <span className="t-micro font-mono text-ink-2">
                  ssh://{gitInfo?.username ?? "texbang"}@{resolvedHost}:{gitInfo?.port ?? 2222}
                </span>
              </div>
              {gitInfo?.hostKeyFingerprint ? (
                <span className="t-micro font-mono text-ink-3">{gitInfo.hostKeyFingerprint}</span>
              ) : null}
            </div>
            {gitInfo && !gitInfo.enabled ? (
              <p className="t-micro mt-1.5 text-ink-3">
                {t(
                  "管理员在部署环境设置 TEXBANG_SSH_PORT=2222 后即可通过 Git over SSH 推送。",
                  "Ask your lab admin to set TEXBANG_SSH_PORT=2222 at deployment time to accept Git-over-SSH pushes.",
                )}
              </p>
            ) : null}
          </div>

          <div className="flex flex-col gap-2">
            <div className="t-meta font-semibold text-ink-2">
              {t("我的本机 SSH 公钥（用于 git clone / push / pull）", "My client SSH public keys (for git clone / push / pull)")}
            </div>
            <Field
              placeholder={t("设备名称（如 我的 Windows 笔记本）", "Device name (e.g. My Windows Laptop)")}
              value={deviceName}
              data-testid="client-ssh-key-name"
              onChange={(e) => setDeviceName(e.target.value)}
            />
            <TextArea
              rows={3}
              placeholder={t("粘贴本机公钥整行（ssh-ed25519 AAAA...）", "Paste your public key line (ssh-ed25519 AAAA...)")}
              aria-label={t("本机 SSH 公钥", "Client SSH public key")}
              value={publicKeyText}
              data-testid="client-ssh-key-pub"
              className="nx-field nx-field-mono w-full p-2"
              onChange={(e) => setPublicKeyText(e.target.value)}
            />
            <div className="flex justify-end">
              <Button
                variant="pen"
                size="sm"
                disabled={!deviceName.trim() || !publicKeyText.trim() || addingClientKey}
                data-testid="client-ssh-key-add"
                onClick={() => void addClientKey()}
              >
                {addingClientKey ? t("正在添加…", "Adding…") : t("添加本机公钥", "Add public key")}
              </Button>
            </div>

            {clientKeys.length === 0 ? (
              <p className="t-meta text-ink-3">{t("暂未登记本机公钥。", "No client SSH public keys registered yet.")}</p>
            ) : (
              <ul className="flex flex-col gap-1.5" data-testid="client-ssh-key-list">
                {clientKeys.map((ck) => (
                  <li
                    key={ck.id}
                    className="flex items-center justify-between gap-2 rounded border border-surface-3 px-2.5 py-2"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="truncate t-ui font-medium text-ink">{ck.name}</span>
                        <Chip mono>{ck.keyType}</Chip>
                      </div>
                      <div className="t-micro mt-0.5 truncate text-ink-3">
                        {ck.fingerprint}
                        {ck.lastUsedAt ? ` · ${t("最近使用 ", "used ")}${ago(ck.lastUsedAt * 1000)}` : ""}
                      </div>
                    </div>
                    <Button
                      variant="quiet"
                      size="sm"
                      className="!text-error"
                      data-testid={`delete-client-key-${ck.id}`}
                      onClick={() => void removeClientKey(ck.id)}
                    >
                      {t("删除", "Delete")}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      ) : (
        <div className="mt-4 flex flex-col gap-4" data-testid="ssh-remote-server-panel">
          <div className="flex flex-col gap-2">
            <div className="t-meta font-semibold text-ink-2">{t("1. SSH 密钥 (Ed25519)", "1. SSH Keys (Ed25519)")}</div>
            <div className="flex items-center gap-2">
              <Field
                placeholder={t("密钥名称（如 gpu-cluster-key）", "Key name (e.g. gpu-cluster-key)")}
                value={keyName}
                data-testid="ssh-key-name"
                onChange={(e) => setKeyName(e.target.value)}
              />
              <Button
                variant="pen"
                size="sm"
                disabled={!keyName.trim() || creatingKey}
                data-testid="ssh-key-generate"
                onClick={() => void generateKey()}
              >
                {creatingKey ? t("正在生成…", "Generating…") : t("生成密钥", "Generate key")}
              </Button>
            </div>
            {keys.length === 0 ? (
              <p className="t-meta text-ink-3">{t("暂无个人 SSH 密钥。", "No personal SSH keys yet.")}</p>
            ) : (
              <ul className="flex flex-col gap-2" data-testid="ssh-key-list">
                {keys.map((k) => (
                  <li key={k.id} className="rounded border border-surface-3 p-2">
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <span className="t-ui font-medium text-ink">{k.name}</span>
                        <span className="t-micro ml-2 text-ink-3">{k.fingerprint}</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Button size="sm" onClick={() => void copyPub(k.publicKey)}>{t("复制公钥", "Copy public key")}</Button>
                        <Button
                          variant="quiet"
                          size="sm"
                          className="!text-error"
                          onClick={() => void removeKey(k.id)}
                        >
                          {t("删除", "Delete")}
                        </Button>
                      </div>
                    </div>
                    <Field
                      readOnly
                      value={k.publicKey}
                      aria-label={t(`${k.name} 的公钥`, `Public key for ${k.name}`)}
                      className="nx-field-mono mt-1.5"
                    />
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="flex flex-col gap-2">
            <div className="t-meta font-semibold text-ink-2">{t("2. 校园网 SSH 主机", "2. Campus SSH Hosts")}</div>
            <div className="grid grid-cols-2 gap-2">
              <Field placeholder={t("别名（如 gpu01）", "Alias (e.g. gpu01)")} value={alias} data-testid="ssh-host-alias" onChange={(e) => setAlias(e.target.value)} />
              <Field placeholder={t("主机名或 IP", "Hostname or IP")} value={hostname} data-testid="ssh-host-hostname" onChange={(e) => setHostname(e.target.value)} />
              <Field placeholder={t("用户名", "Username")} value={username} data-testid="ssh-host-username" onChange={(e) => setUsername(e.target.value)} />
              <Field placeholder={t("端口 (22)", "Port (22)")} value={port} onChange={(e) => setPort(e.target.value)} />
              <Select aria-label={t("SSH 密钥", "SSH key")} className="nx-field" value={keyId} onChange={(e) => setKeyId(e.target.value)}>
                <option value="">{t("选择 SSH 密钥…", "Choose an SSH key…")}</option>
                {keys.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
              </Select>
              <Field placeholder={t("ProxyJump 跳板机（可选）", "ProxyJump (optional)")} value={proxyJump} onChange={(e) => setProxyJump(e.target.value)} />
            </div>
            <div className="flex justify-end">
              <Button
                variant="pen"
                size="sm"
                disabled={!alias.trim() || !hostname.trim() || !username.trim() || creatingHost}
                data-testid="ssh-host-save"
                onClick={() => void addHost()}
              >
                {creatingHost ? t("正在保存…", "Saving…") : t("添加主机", "Add host")}
              </Button>
            </div>
            {hosts.length > 0 ? (
              <ul className="flex flex-col gap-1.5" data-testid="ssh-host-list">
                {hosts.map((h) => (
                  <li
                    key={h.id}
                    className="flex items-center justify-between gap-2 rounded border border-surface-3 px-2.5 py-1.5"
                  >
                    <div className="min-w-0">
                      <div className="t-ui font-medium text-ink">{h.alias}</div>
                      <div className="t-micro text-ink-3">
                        {h.username}@{h.hostname}:{h.port}
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        disabled={testingHost === h.id}
                        onClick={() => void testHost(h.id)}
                      >
                        {testingHost === h.id ? t("正在测试…", "Testing…") : t("测试连接", "Test")}
                      </Button>
                      <Button
                        variant="quiet"
                        size="sm"
                        className="!text-error"
                        onClick={() => void removeHost(h.id)}
                      >
                        {t("删除", "Delete")}
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        </div>
      )}

      <div className="nx-sheet-foot">
        <Button
          variant="ghost"
          data-testid="open-ssh-guide"
          onClick={() => setGuideOpen(true)}
        >
          {t("图文教程", "Visual guide")}
        </Button>
        <span className="flex-1" />
        <Button onClick={onClose}>{t("完成", "Done")}</Button>
      </div>

      {guideOpen ? (
        <Suspense fallback={null}>
          <SshGuideSheet
            initialMode={tab}
            gitInfo={gitInfo}
            projectId={projectId}
            outboundPublicKey={selectedOutboundKey?.publicKey}
            onClose={() => setGuideOpen(false)}
          />
        </Suspense>
      ) : null}
    </Sheet>
  );
}
