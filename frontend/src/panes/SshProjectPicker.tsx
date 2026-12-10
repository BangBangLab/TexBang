import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import api, { ApiError, type SshDirectory } from "../api";
import { usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Field, Heading, Select } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { FolderRows } from "./FolderBrowser";

const SshKeysSheet = lazy(() => import("../lab/SshKeysSheet"));

type Connection = Awaited<ReturnType<typeof api.sshConnect>>;
type OpenProject = (id: string) => Promise<void> | void;

function disconnect(id: string) {
  void api.sshDisconnect(id).catch(() => {});
}

export default function SshProjectPicker({ onOpen, onClose }: { onOpen: OpenProject; onClose: () => void }) {
  const t = usePick();
  const [hosts, setHosts] = useState<string[] | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [alias, setAlias] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [connection, setConnection] = useState<Connection | null>(null);
  const [problem, setProblem] = useState("");
  const [manageOpen, setManageOpen] = useState(false);
  const alive = useRef(true);
  const session = useRef<string | null>(null);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (session.current) disconnect(session.current);
      session.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setProblem("");
    setHosts(null);
    api.sshHosts(controller.signal).then(({ hosts: found }) => {
      if (controller.signal.aborted) return;
      const names = found.map((host) => host.alias);
      setHosts(names);
      setAlias(names.length === 1 ? names[0] : "");
    }).catch((error: Error) => {
      if (!controller.signal.aborted) setProblem(error.message);
    });
    return () => controller.abort();
  }, [attempt]);

  async function connect() {
    if (!alias || connecting) return;
    setProblem("");
    setConnecting(true);
    try {
      const opened = await api.sshConnect(alias);
      if (!alive.current) {
        disconnect(opened.connectionId);
        return;
      }
      session.current = opened.connectionId;
      setConnection(opened);
    } catch (error) {
      if (alive.current) setProblem(error instanceof Error ? error.message : String(error));
    } finally {
      if (alive.current) setConnecting(false);
    }
  }

  const back = useCallback((message = "") => {
    if (session.current) disconnect(session.current);
    session.current = null;
    setConnection(null);
    setProblem(message);
  }, []);

  return (
    <Sheet open onClose={onClose} label={t("打开 SSH 文件夹", "Open an SSH folder")} testid="ssh-project-picker" width={520}>
      <Heading level={2} display>{t("打开 SSH 文件夹", "Open an SSH folder")}</Heading>
      {connection ? (
        <RemoteDirectory key={connection.connectionId} alias={alias} connection={connection}
          onBack={back} onOpen={onOpen} onClose={onClose} />
      ) : (
        <>
          {hosts !== null && hosts.length === 0 && !problem ? (
            <>
              <div className="nx-ssh-empty-card mt-3" data-testid="ssh-no-hosts">
                <p className="t-ui font-medium text-ink">
                  {t("尚未配置 SSH 主机", "No SSH host configured yet")}
                </p>
                <p className="t-meta mt-1 text-ink-2">
                  {t(
                    "请先新建个人 SSH 密钥并添加校园网服务器主机，然后再选择远程文件夹。",
                    "Create a personal SSH key and add a campus server host before choosing a remote folder.",
                  )}
                </p>
              </div>
              <div className="nx-sheet-foot">
                <Button onClick={onClose}>{t("取消", "Cancel")}</Button>
                <Button
                  variant="pen"
                  onClick={() => setManageOpen(true)}
                  data-testid="manage-ssh-keys"
                >
                  {t("前往管理密钥与主机", "Manage keys & hosts")}
                </Button>
              </div>
            </>
          ) : (
            <>
              <label htmlFor="ssh-project-host" className="nx-sheet-label block">{t("SSH 主机", "SSH host")}</label>
              <Select id="ssh-project-host" className="nx-field w-full" value={alias}
                disabled={!hosts?.length || connecting} onChange={(event) => { setAlias(event.target.value); setProblem(""); }}>
                <option value="">{t("选择主机…", "Choose a host…")}</option>
                {hosts?.map((name) => <option key={name} value={name}>{name}</option>)}
              </Select>
              <p className="t-meta mt-2 text-ink-2" role="status">
                {hosts === null && !problem
                  ? t("正在读取 SSH 主机…", "Reading SSH hosts…")
                  : t(
                      "使用你在「管理密钥与主机」中配置的个人隔离主机与密钥。",
                      "Uses your personal isolated SSH hosts and keys configured in Manage keys & hosts.",
                    )}
              </p>
              {problem ? <p role="alert" className="t-meta mt-2 whitespace-pre-wrap text-error">{problem}</p> : null}
              <div className="nx-sheet-foot">
                <Button variant="quiet" onClick={() => setManageOpen(true)} data-testid="manage-ssh-keys">
                  {t("管理密钥与主机…", "Manage keys & hosts…")}
                </Button>
                <span className="flex-1" />
                <Button onClick={onClose}>{t("取消", "Cancel")}</Button>
                {hosts === null && problem ? (
                  <Button variant="ghost" onClick={() => setAttempt((value) => value + 1)}>{t("重试", "Retry")}</Button>
                ) : (
                  <Button variant="pen" disabled={!alias || connecting} onClick={connect}>
                    {connecting ? t("正在连接…", "Connecting…") : t("连接", "Connect")}
                  </Button>
                )}
              </div>
            </>
          )}
          {manageOpen ? (
            <Suspense fallback={null}>
              <SshKeysSheet
                initialTab="remote-server"
                onClose={() => {
                  setManageOpen(false);
                  setAttempt((value) => value + 1);
                }}
              />
            </Suspense>
          ) : null}
        </>
      )}
    </Sheet>
  );
}

function RemoteDirectory({ alias, connection, onBack, onOpen, onClose }: {
  alias: string; connection: Connection; onBack: (message?: string) => void; onOpen: OpenProject; onClose: () => void;
}) {
  const t = usePick();
  const [typed, setTyped] = useState(connection.home);
  const [location, setLocation] = useState({ path: connection.home });
  const [listing, setListing] = useState<SshDirectory | null>(null);
  const [reading, setReading] = useState(true);
  const [opening, setOpening] = useState(false);
  const [problem, setProblem] = useState("");
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setReading(true);
    setProblem("");
    api.sshFolders(connection.connectionId, location.path, controller.signal).then((found) => {
      if (controller.signal.aborted) return;
      setListing(found);
      setTyped(found.path);
    }).catch((error: Error) => {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 410) {
        onBack(t("SSH 连接已过期，请重新连接以继续浏览。", "The SSH connection expired. Connect again to browse."));
      } else {
        setProblem(error.message);
      }
    }).finally(() => {
      if (!controller.signal.aborted) setReading(false);
    });
    return () => controller.abort();
  }, [connection.connectionId, location, onBack]);

  function browse(path: string) {
    setTyped(path);
    setLocation({ path });
    setReading(true);
    setProblem("");
  }

  async function open() {
    if (!listing || reading || opening || listing.path !== typed) return;
    setOpening(true);
    setProblem("");
    try {
      const project = await api.openSshFolder(connection.connectionId, listing.path);
      if (alive.current) await onOpen(project.id);
    } catch (error) {
      if (!alive.current) return;
      if (error instanceof ApiError && error.status === 410) {
        onBack(t("SSH 连接已过期，请重新连接以打开此文件夹。", "The SSH connection expired. Connect again to open this folder."));
      } else {
        setProblem(error instanceof Error ? error.message : String(error));
      }
    } finally {
      if (alive.current) setOpening(false);
    }
  }

  return (
    <>
      <label className="nx-sheet-label block" htmlFor="ssh-project-path">{t(`${alias} 上的文件夹`, `Folder on ${alias}`)}</label>
      <form onSubmit={(event) => { event.preventDefault(); if (!opening && !reading) browse(typed); }}>
        <Field id="ssh-project-path" autoFocus value={typed} spellCheck={false} frameClassName="w-full"
          className="nx-field-mono" readOnly={reading} disabled={opening} onChange={(event) => setTyped(event.target.value)}
          trailing={<Button type="submit" size="inline" disabled={opening || reading}>{t("前往", "Go")}</Button>} />
      </form>
      <FolderRows listing={listing} onLook={browse} disabled={reading || opening} />
      <p role="status" className="t-meta mt-2 text-ink-2">
        {opening
          ? t("正在将项目复制到 TexBang…", "Copying the project to OmniTex…")
          : reading
            ? t("正在读取文件夹…", "Reading folders…")
            : t("修改会同步回此远程文件夹；PDF 与 HTML 编译在 TexBang 主机上执行。", "Edits sync back to this folder. PDF and HTML builds run on OmniTex.")}
      </p>
      {problem ? <p role="alert" className="t-meta mt-2 whitespace-pre-wrap text-error">{problem}</p> : null}
      <div className="nx-sheet-foot">
        <Button className="mr-auto" disabled={opening} onClick={() => onBack()}>{t("返回主机列表", "Back to hosts")}</Button>
        <Button onClick={onClose}>{t("取消", "Cancel")}</Button>
        <Button variant="pen" disabled={reading || opening || !listing || typed !== listing.path}
          onClick={open}>{t("打开此文件夹", "Open this folder")}</Button>
      </div>
    </>
  );
}
