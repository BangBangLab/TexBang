import { useCallback, useEffect, useState } from "react";
import { Button } from "../ui/Button";
import { Field, Heading, Select } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { labApi, type LabSshHost, type LabSshKey } from "./api";

/** Personal isolated SSH keypair and host manager for lab members. */
export default function SshKeysSheet({ onClose }: { onClose: () => void }) {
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
      setError(err instanceof Error ? err.message : "Could not load SSH credentials.");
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
      setNotice("SSH key generated. Copy its public key to ~/.ssh/authorized_keys on your GPU server.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not generate SSH key.");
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
      setError(err instanceof Error ? err.message : "Could not delete SSH key.");
    }
  };

  const copyPub = async (pub: string) => {
    try {
      await navigator.clipboard.writeText(pub);
      setNotice("Public key copied to clipboard.");
    } catch {
      setNotice("Select and copy the public key below.");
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
      setNotice(`Saved SSH host "${host.alias}".`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save SSH host.");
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
      setError(err instanceof Error ? err.message : "Could not delete SSH host.");
    }
  };

  const testHost = async (id: string) => {
    setTestingHost(id);
    setError("");
    setNotice("");
    try {
      const res = await labApi.testSshHost(id);
      setNotice(`Connected cleanly. Remote home directory: ${res.home}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "SSH connection failed.");
    } finally {
      setTestingHost("");
    }
  };

  return (
    <Sheet open onClose={onClose} label="My SSH keys & hosts" testid="ssh-keys-sheet" width={600}>
      <Heading level={2} display>My SSH keys &amp; hosts</Heading>
      <p className="t-meta mt-1 text-ink-3">
        Your SSH keys and host definitions are strictly private to your account and never shared with other lab members.
      </p>

      {error ? <p role="alert" className="t-meta mt-2 text-error">{error}</p> : null}
      {notice ? <p role="status" className="t-meta mt-2 text-ink-2">{notice}</p> : null}

      {loading ? (
        <p className="t-meta mt-4 text-ink-3">Loading…</p>
      ) : (
        <div className="mt-4 flex flex-col gap-4">
          <div className="flex flex-col gap-2">
            <div className="t-meta font-semibold text-ink-2">1. SSH Keys (Ed25519)</div>
            <div className="flex items-center gap-2">
              <Field
                placeholder="Key name (e.g. gpu-cluster-key)"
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
                {creatingKey ? "Generating…" : "Generate key"}
              </Button>
            </div>
            {keys.length === 0 ? (
              <p className="t-meta text-ink-3">No personal SSH keys yet.</p>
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
                        <Button size="sm" onClick={() => void copyPub(k.publicKey)}>Copy public key</Button>
                        <Button
                          variant="quiet"
                          size="sm"
                          className="!text-error"
                          onClick={() => void removeKey(k.id)}
                        >
                          Delete
                        </Button>
                      </div>
                    </div>
                    <Field
                      readOnly
                      value={k.publicKey}
                      aria-label={`Public key for ${k.name}`}
                      className="nx-field-mono mt-1.5"
                    />
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="flex flex-col gap-2">
            <div className="t-meta font-semibold text-ink-2">2. SSH Hosts</div>
            <div className="grid grid-cols-2 gap-2">
              <Field placeholder="Alias (e.g. gpu01)" value={alias} data-testid="ssh-host-alias" onChange={(e) => setAlias(e.target.value)} />
              <Field placeholder="Hostname or IP" value={hostname} data-testid="ssh-host-hostname" onChange={(e) => setHostname(e.target.value)} />
              <Field placeholder="Username" value={username} data-testid="ssh-host-username" onChange={(e) => setUsername(e.target.value)} />
              <Field placeholder="Port (22)" value={port} onChange={(e) => setPort(e.target.value)} />
              <Select aria-label="SSH key" className="nx-field" value={keyId} onChange={(e) => setKeyId(e.target.value)}>
                <option value="">Choose an SSH key…</option>
                {keys.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
              </Select>
              <Field placeholder="ProxyJump (optional)" value={proxyJump} onChange={(e) => setProxyJump(e.target.value)} />
            </div>
            <div className="flex justify-end">
              <Button
                variant="pen"
                size="sm"
                disabled={!alias.trim() || !hostname.trim() || !username.trim() || creatingHost}
                data-testid="ssh-host-save"
                onClick={() => void addHost()}
              >
                {creatingHost ? "Saving…" : "Add host"}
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
                        {testingHost === h.id ? "Testing…" : "Test"}
                      </Button>
                      <Button
                        variant="quiet"
                        size="sm"
                        className="!text-error"
                        onClick={() => void removeHost(h.id)}
                      >
                        Delete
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
        <Button onClick={onClose}>Done</Button>
      </div>
    </Sheet>
  );
}
