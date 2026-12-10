import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { pick, usePick } from "../i18n";
import { useStore } from "../store";
import { Button } from "../ui/Button";
import { Chip, Field, Heading, Select } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import {
  labApi,
  type LabDirectoryMember,
  type ProjectMemberRow,
  type ProjectMembersState,
  type ProjectRole,
} from "./api";

const AgentConnectSheet = lazy(() => import("./AgentConnectSheet"));
const GitSshQuickPanel = lazy(() => import("./GitSshQuickPanel"));

function shortPath(path: string): string {
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

export function LabMembersBody({
  projectId,
  onLeft,
  showLive = true,
}: {
  projectId: string;
  onLeft?: () => void;
  showLive?: boolean;
}) {
  const t = usePick();
  const collaborators = useStore((s) => s.collaborators);
  const activeAgents = useStore((s) => s.activeAgents);
  const activePath = useStore((s) => s.activePath);
  const membersVersion = useStore((s) => s.membersVersion);

  const [state, setState] = useState<ProjectMembersState | null>(null);
  const [directory, setDirectory] = useState<LabDirectoryMember[]>([]);
  const [query, setQuery] = useState("");
  const [selectedEmail, setSelectedEmail] = useState("");
  const [newRole, setNewRole] = useState<ProjectRole>("editor");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [agentSheetOpen, setAgentSheetOpen] = useState(false);

  const refresh = useCallback(async () => {
    setError("");
    try {
      const data = await labApi.projectMembers(projectId);
      setState(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法加载项目成员。", "Could not load project members."));
    }
  }, [projectId]);

  useEffect(() => {
    void refresh();
  }, [refresh, membersVersion]);

  useEffect(() => {
    if (!state?.canManage) return;
    let alive = true;
    const timer = window.setTimeout(() => {
      void labApi
        .searchMembers(query.trim())
        .then((res) => {
          if (alive) setDirectory(res.members);
        })
        .catch(() => undefined);
    }, 150);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [query, state?.canManage]);

  const existingIds = new Set((state?.members ?? []).map((m) => m.userId));
  const candidates = directory.filter((m) => !existingIds.has(m.id));

  const addMember = async (emailOrId: { email?: string; userId?: string }) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await labApi.addProjectMember(projectId, { ...emailOrId, role: newRole });
      setState((prev) => (prev ? { ...prev, members: res.members } : prev));
      setQuery("");
      setSelectedEmail("");
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法添加成员。", "Could not add member."));
    } finally {
      setBusy(false);
    }
  };

  const changeRole = async (userId: string, role: ProjectRole) => {
    setError("");
    try {
      const res = await labApi.updateProjectMemberRole(projectId, userId, role);
      setState((prev) => (prev ? { ...prev, members: res.members } : prev));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法更新角色。", "Could not update role."));
    }
  };

  const removeMember = async (userId: string) => {
    setError("");
    try {
      const res = await labApi.removeProjectMember(projectId, userId);
      setState((prev) => (prev ? { ...prev, members: res.members } : prev));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法移除成员。", "Could not remove member."));
    }
  };

  const leave = async () => {
    setError("");
    try {
      await labApi.leaveProject(projectId);
      onLeft?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法退出项目。", "Could not leave project."));
    }
  };

  const roleText = (role: ProjectRole) =>
    role === "owner" ? t("所有者", "owner") : role === "editor" ? t("编辑者", "editor") : t("只读成员", "viewer");

  if (!state && !error) {
    return <p className="nx-note">{t("正在加载协作者…", "Loading collaborators…")}</p>;
  }

  return (
    <div className="flex flex-col gap-3" data-testid="lab-share-body">
      {error ? <p role="alert" className="t-meta text-error">{error}</p> : null}

      {state?.canManage ? (
        <div className="flex flex-col gap-2">
          <div className="t-meta font-semibold text-ink-2">{t("添加实验室成员", "Add lab member")}</div>
          <div className="flex flex-wrap items-center gap-2">
            <Field
              placeholder={t("搜索姓名或输入邮箱…", "Search name or enter email…")}
              aria-label={t("实验室成员邮箱或姓名", "Lab member email or name")}
              value={query}
              data-testid="lab-share-query"
              onChange={(e) => {
                setQuery(e.target.value);
                setSelectedEmail(e.target.value);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && selectedEmail.includes("@")) {
                  void addMember({ email: selectedEmail.trim() });
                }
              }}
            />
            <Select
              aria-label={t("成员角色", "Member role")}
              className="nx-field"
              value={newRole}
              data-testid="lab-share-role"
              onChange={(e) => setNewRole(e.target.value as ProjectRole)}
            >
              <option value="editor">{t("编辑者", "Editor")}</option>
              <option value="viewer">{t("只读成员", "Viewer")}</option>
              <option value="owner">{t("所有者", "Owner")}</option>
            </Select>
            <Button
              variant="pen"
              size="sm"
              disabled={busy || !selectedEmail.includes("@")}
              data-testid="lab-share-add"
              onClick={() => void addMember({ email: selectedEmail.trim() })}
            >
              {t("添加", "Add")}
            </Button>
          </div>
          {candidates.length > 0 ? (
            <ul className="flex flex-col gap-1" data-testid="lab-share-suggestions">
              {candidates.slice(0, 5).map((cand) => (
                <li
                  key={cand.id}
                  className="flex items-center justify-between gap-2 rounded border border-surface-3 px-2 py-1"
                >
                  <div className="min-w-0">
                    <div className="truncate t-meta font-medium text-ink">{cand.displayName}</div>
                    <div className="truncate t-micro text-ink-3">{cand.email}</div>
                  </div>
                  <Button
                    size="sm"
                    disabled={busy}
                    data-testid={`lab-add-candidate-${cand.id}`}
                    onClick={() => void addMember({ userId: cand.id })}
                  >
                    {t(`设为${roleText(newRole)}添加`, `Add as ${newRole}`)}
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      <div className="flex flex-col gap-1.5">
        <div className="nx-drawer-label">{t(`项目成员 (${state?.members.length ?? 0})`, `Project members (${state?.members.length ?? 0})`)}</div>
        <ul className="nx-people" data-testid="lab-member-list">
          {(state?.members ?? []).map((member: ProjectMemberRow) => {
            const live = showLive
              ? collaborators.find((person) => person.name === member.displayName)
              : undefined;
            const statusText = live
              ? live.path
                ? shortPath(live.path)
                : t("在线", "online")
              : roleText(member.role);
            return (
              <li
                key={member.userId}
                className="nx-person flex items-center justify-between gap-2"
                data-testid="lab-member-row"
              >
                <div className="flex min-w-0 items-center gap-2">
                  <span
                    className="nx-person-dot"
                    data-in={live?.active ? "true" : undefined}
                    aria-hidden="true"
                  />
                  <div className="min-w-0">
                    <div className="truncate nx-person-name text-ink">{member.displayName}</div>
                    <div className="truncate t-micro text-ink-3">{member.email}</div>
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <span className="t-micro text-ink-3">{statusText}</span>
                  {state?.canManage ? (
                    <>
                      <Select
                        aria-label={t(`${member.displayName} 的角色`, `Role for ${member.displayName}`)}
                        className="nx-field"
                        value={member.role}
                        data-testid={`lab-role-${member.userId}`}
                        onChange={(e) => void changeRole(member.userId, e.target.value as ProjectRole)}
                      >
                        <option value="owner">{t("所有者", "Owner")}</option>
                        <option value="editor">{t("编辑者", "Editor")}</option>
                        <option value="viewer">{t("只读成员", "Viewer")}</option>
                      </Select>
                      <Button
                        variant="quiet"
                        size="sm"
                        className="!text-error"
                        data-testid={`lab-remove-${member.userId}`}
                        onClick={() => void removeMember(member.userId)}
                      >
                        {t("移除", "Remove")}
                      </Button>
                    </>
                  ) : (
                    <Chip>{roleText(member.role)}</Chip>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </div>

      {showLive && activeAgents.length > 0 ? (
        <div className="flex flex-col gap-1.5" data-testid="active-agents-section">
          <div className="nx-drawer-label">{t("活跃的 SSH / 编程助手", "Active SSH / Coding Agents")}</div>
          <ul className="nx-people">
            {activeAgents.map((ag) => (
              <li key={ag.agentId} className="nx-person flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="truncate nx-person-name text-ink">{ag.agentName}</div>
                  <div className="truncate t-micro text-ink-3">
                    {ag.action} {ag.path ? `· ${shortPath(ag.path)}:${ag.line}` : ""}
                  </div>
                </div>
                <Chip mono>{t("助手", "Agent")}</Chip>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {showLive && activePath ? (
        <p className="t-micro text-ink-3">{t(`你当前打开的文件：${shortPath(activePath)}`, `Your active file: ${shortPath(activePath)}`)}</p>
      ) : null}

      {state ? (
        <Suspense fallback={null}>
          <GitSshQuickPanel projectId={projectId} myRole={state.myRole} />
        </Suspense>
      ) : null}

      {state?.canManage ? (
        <div className="pt-1">
          <Button
            variant="ghost"
            size="sm"
            data-testid="open-agent-connect"
            onClick={() => setAgentSheetOpen(true)}
          >
            {t("连接 SSH / 编程助手…", "Connect SSH / Coding Agent…")}
          </Button>
        </div>
      ) : null}

      {agentSheetOpen ? (
        <Suspense fallback={null}>
          <AgentConnectSheet projectId={projectId} onClose={() => setAgentSheetOpen(false)} />
        </Suspense>
      ) : null}

      {state && !state.canManage ? (
        <div className="pt-1">
          <Button variant="quiet" size="sm" className="!text-error" onClick={() => void leave()}>
            {t("退出项目", "Leave project")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

export default function LabShareSheet({
  projectId,
  name,
  onClose,
  onLeft,
}: {
  projectId: string;
  name: string;
  onClose: () => void;
  onLeft?: () => void;
}) {
  const t = usePick();
  return (
    <Sheet open onClose={onClose} label={t(`共享「${name}」`, `Share ${name}`)} testid="lab-share-sheet" width={540}>
      <Heading level={2} display>{t(`共享「${name}」`, `Share “${name}”`)}</Heading>
      <p className="t-meta mt-1 text-ink-3">
        {t(
          "直接与实验室成员共享。编辑者可实时协同编辑，只读成员仅可查看。",
          "Share directly with lab members. Editors collaborate in real time; viewers have read-only access.",
        )}
      </p>
      <div className="mt-4">
        <LabMembersBody
          projectId={projectId}
          showLive={false}
          onLeft={() => {
            onLeft?.();
            onClose();
          }}
        />
      </div>
      <div className="nx-sheet-foot">
        <Button onClick={onClose}>{t("完成", "Done")}</Button>
      </div>
    </Sheet>
  );
}
