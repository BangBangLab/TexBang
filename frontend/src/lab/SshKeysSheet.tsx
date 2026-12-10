import { useCallback, useEffect, useState } from "react";
import { pick, usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Field, Heading, Select } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { labApi, type LabSshHost, type LabSshKey } from "./api";

/** Personal isolated SSH keypair and host manager for lab members. */
export default function SshKeysSheet({ onClose }: { onClose: () => void }) {
  const t = usePick();
  const [keys, setKeys] = useState<LabSshKey[]>([]);
  const [hosts, setHosts] = useState<LabSshHost[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // New key form
  const [keyName, setKeyName] = useState("");
  const [creatingKey, setCreatingKey] = useState(false);

  // New host form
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
      const [kRes, hRes] = await Promise.all([labApi.sshKeys(), labApi.sshUserHosts()]);
      setKeys(kRes.keys);
      setHosts(hRes.hosts.filter((h) => typeof h.id === "string"));
      if (kRes.keys.length > 0 && !keyId) {
        setKeyId(kRes.keys[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法加载 SSH 凭据。", "Could not load SSH credentials."));
    } finally {
      setLoading(false);
    }
  }, [keyId]);

  useEffect(() => {
    void load();
  }, [load]);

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
      setNotice(
        pick(
          "已生成 SSH 密钥。请将其公钥复制到 GPU 服务器的 ~/.ssh/authorized_keys 中。",
          "SSH key generated. Copy its public key to ~/.ssh/authorized_keys on your GPU server.",
        ),
      );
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
      if (keyId === id) setKeyId("");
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

  return (
    <Sheet open onClose={onClose} label={t("我的 SSH 密钥与主机", "My SSH keys & hosts")} testid="ssh-keys-sheet" width={600}>
      <Heading level={2} display>{t("我的 SSH 密钥与主机", "My SSH keys & hosts")}</Heading>
      <p className="t-meta mt-1 text-ink-3">
        {t(
          "你的 SSH 密钥与主机配置仅归你个人账户私密保存，绝不会与其他实验室成员共享。",
          "Your SSH keys and host definitions are strictly private to your account and never shared with other lab members.",
        )}
      </p>

      {error ? <p role="alert" className="t-meta mt-2 text-error">{error}</p> : null}
      {notice ? <p role="status" className="t-meta mt-2 text-ink-2">{notice}</p> : null}

      {loading ? (
        <p className="t-meta mt-4 text-ink-3">{t("正在加载…", "Loading…")}</p>
      ) : (
        <div className="mt-4 flex flex-col gap-4">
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
            <div className="t-meta font-semibold text-ink-2">{t("2. SSH 主机", "2. SSH Hosts")}</div>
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
        <Button onClick={onClose}>{t("完成", "Done")}</Button>
      </div>
    </Sheet>
  );
}
