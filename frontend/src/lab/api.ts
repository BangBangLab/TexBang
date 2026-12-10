/** Typed client for TexBang lab multi-user, sharing, admin, SSH and Agent APIs. */

import { request } from "../http";

export type LabUserRole = "admin" | "member";
export type LabUserStatus = "active" | "disabled";
export type ProjectRole = "owner" | "editor" | "viewer";

export type LabUser = {
  id: string;
  email: string;
  displayName: string;
  role: LabUserRole;
  status: LabUserStatus;
  createdAt?: number;
  lastLoginAt?: number | null;
};

export type LabDirectoryMember = {
  id: string;
  email: string;
  displayName: string;
  role: LabUserRole;
};

export type LabInvite = {
  id: string;
  email: string;
  role: LabUserRole;
  createdBy: string | null;
  createdAt: number;
  expiresAt: number;
  usedAt: number | null;
  usedBy: string | null;
  revokedAt: number | null;
  status: "pending" | "used" | "expired" | "revoked";
};

export type CreateInviteResult = {
  invite: LabInvite;
  invitePath: string;
  inviteUrl: string;
  emailSent: boolean;
  emailDetail: string;
};

export type ProjectMemberRow = {
  projectId: string;
  userId: string;
  role: ProjectRole;
  email: string;
  displayName: string;
  addedBy: string | null;
  createdAt: number;
};

export type ProjectMembersState = {
  projectId: string;
  myRole: ProjectRole;
  canManage: boolean;
  members: ProjectMemberRow[];
};

export type ActiveAgentPresence = {
  agentId: string;
  agentName: string;
  path: string;
  line: number;
  action: string;
  updatedAt: number;
};

export type LabAdminSettings = {
  smtp: {
    host?: string;
    port?: number;
    username?: string;
    password?: string;
    sender?: string;
    useTls?: boolean;
    useSsl?: boolean;
    hasPassword?: boolean;
  };
  llmGateway: {
    provider?: string;
    baseUrl?: string;
    model?: string;
    apiKey?: string;
    hasApiKey?: boolean;
  };
  sandbox: {
    mode: "strict" | "auto" | "off";
  };
  trustedProxies: {
    cidrs: string;
  };
  selfRegistration?: {
    enabled: boolean;
    immutable: boolean;
  };
};

async function labRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  return request<T>(path, init);
}

export const labApi = {
  searchMembers(q = ""): Promise<{ members: LabDirectoryMember[] }> {
    const qs = q ? `?q=${encodeURIComponent(q)}` : "";
    return labRequest(`/api/lab/members${qs}`);
  },

  projectMembers(projectId: string): Promise<ProjectMembersState> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/members`);
  },

  addProjectMember(
    projectId: string,
    payload: { userId?: string; email?: string; role: ProjectRole },
  ): Promise<{ member: ProjectMemberRow; members: ProjectMemberRow[] }> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/members`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateProjectMemberRole(
    projectId: string,
    userId: string,
    role: ProjectRole,
  ): Promise<{ member: ProjectMemberRow; members: ProjectMemberRow[] }> {
    return labRequest(
      `/api/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(userId)}`,
      { method: "PATCH", body: JSON.stringify({ role }) },
    );
  },

  removeProjectMember(
    projectId: string,
    userId: string,
  ): Promise<{ ok: boolean; members: ProjectMemberRow[] }> {
    return labRequest(
      `/api/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(userId)}`,
      { method: "DELETE" },
    );
  },

  leaveProject(projectId: string): Promise<{ ok: boolean }> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/members/leave`, {
      method: "POST",
    });
  },

  // --- Admin endpoints --------------------------------------------------

  adminUsers(): Promise<{ users: LabUser[] }> {
    return labRequest("/api/admin/users");
  },

  adminUpdateUser(
    userId: string,
    patch: { role?: LabUserRole; status?: LabUserStatus; displayName?: string },
  ): Promise<{ user: LabUser }> {
    return labRequest(`/api/admin/users/${encodeURIComponent(userId)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  adminInvites(): Promise<{ invites: LabInvite[] }> {
    return labRequest("/api/admin/invites");
  },

  adminCreateInvite(payload: {
    email: string;
    role: LabUserRole;
    ttlHours?: number;
    sendEmail?: boolean;
  }): Promise<CreateInviteResult> {
    return labRequest("/api/admin/invites", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  adminRevokeInvite(inviteId: string): Promise<{ invite: LabInvite }> {
    return labRequest(`/api/admin/invites/${encodeURIComponent(inviteId)}`, {
      method: "DELETE",
    });
  },

  adminSettings(): Promise<LabAdminSettings> {
    return labRequest("/api/admin/settings");
  },

  adminSaveSettings(payload: Partial<LabAdminSettings>): Promise<LabAdminSettings> {
    return labRequest("/api/admin/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  // --- Isolated SSH keys & hosts ----------------------------------------

  gitSshInfo(): Promise<GitSshInfo> {
    return labRequest("/api/ssh/git-info");
  },

  clientSshKeys(): Promise<{ keys: LabClientSshKey[] }> {
    return labRequest("/api/ssh/client-keys");
  },

  addClientSshKey(name: string, publicKey: string): Promise<{ key: LabClientSshKey }> {
    return labRequest("/api/ssh/client-keys", {
      method: "POST",
      body: JSON.stringify({ name, publicKey }),
    });
  },

  deleteClientSshKey(keyId: string): Promise<{ ok: boolean }> {
    return labRequest(`/api/ssh/client-keys/${encodeURIComponent(keyId)}`, { method: "DELETE" });
  },

  sshKeys(): Promise<{ keys: LabSshKey[] }> {
    return labRequest("/api/ssh/keys");
  },

  createSshKey(name: string, projectId?: string): Promise<{ key: LabSshKey }> {
    return labRequest("/api/ssh/keys", {
      method: "POST",
      body: JSON.stringify({ name, projectId: projectId ?? null }),
    });
  },

  deleteSshKey(keyId: string): Promise<{ ok: boolean }> {
    return labRequest(`/api/ssh/keys/${encodeURIComponent(keyId)}`, { method: "DELETE" });
  },

  sshUserHosts(): Promise<{ hosts: LabSshHost[]; isolated?: boolean }> {
    return labRequest("/api/ssh/hosts");
  },

  createSshHost(payload: {
    alias: string;
    hostname: string;
    username: string;
    port?: number;
    keyId?: string | null;
    proxyJump?: string;
    hostKeyFingerprint?: string;
  }): Promise<{ host: LabSshHost }> {
    return labRequest("/api/ssh/hosts", { method: "POST", body: JSON.stringify(payload) });
  },

  deleteSshHost(hostId: string): Promise<{ ok: boolean }> {
    return labRequest(`/api/ssh/hosts/${encodeURIComponent(hostId)}`, { method: "DELETE" });
  },

  testSshHost(hostId: string): Promise<{ ok: boolean; home: string }> {
    return labRequest(`/api/ssh/hosts/${encodeURIComponent(hostId)}/test`, { method: "POST" });
  },

  // --- Project Agent tokens & MCP connection ----------------------------

  agentTokens(projectId: string): Promise<{ tokens: LabAgentToken[] }> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/agent-tokens`);
  },

  createAgentToken(
    projectId: string,
    payload: { agentName: string; scopes: string[]; ttlDays: number | null },
  ): Promise<CreateAgentTokenResult> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/agent-tokens`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  revokeAgentToken(projectId: string, tokenId: string): Promise<{ record: LabAgentToken }> {
    return labRequest(
      `/api/projects/${encodeURIComponent(projectId)}/agent-tokens/${encodeURIComponent(tokenId)}`,
      { method: "DELETE" },
    );
  },

  // --- Personal LLM override --------------------------------------------

  userLlm(): Promise<UserLlmState> {
    return labRequest("/api/auth/llm");
  },

  updateUserLlm(payload: {
    baseUrl?: string;
    model?: string;
    apiKey?: string;
    clearApiKey?: boolean;
  }): Promise<UserLlmState> {
    return labRequest("/api/auth/llm", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  clearUserLlm(): Promise<UserLlmState> {
    return labRequest("/api/auth/llm", { method: "DELETE" });
  },

  // --- Multi-user Web Agent conversations -------------------------------

  listConversations(projectId: string): Promise<ConversationsState> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/agent/conversations`);
  },

  createConversation(
    projectId: string,
    payload: { title?: string; visibility?: "shared" | "private"; activate?: boolean },
  ): Promise<{ conversation: AgentConversation; activeConversationId: string }> {
    return labRequest(`/api/projects/${encodeURIComponent(projectId)}/agent/conversations`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateConversation(
    projectId: string,
    convId: string,
    payload: { title?: string; visibility?: "shared" | "private" },
  ): Promise<{ conversation: AgentConversation }> {
    return labRequest(
      `/api/projects/${encodeURIComponent(projectId)}/agent/conversations/${encodeURIComponent(convId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
    );
  },

  deleteConversation(
    projectId: string,
    convId: string,
  ): Promise<{ ok: boolean; activeConversationId: string }> {
    return labRequest(
      `/api/projects/${encodeURIComponent(projectId)}/agent/conversations/${encodeURIComponent(convId)}`,
      { method: "DELETE" },
    );
  },

  activateConversation(
    projectId: string,
    convId: string,
  ): Promise<{ conversation: AgentConversation; items: any[]; busy: boolean }> {
    return labRequest(
      `/api/projects/${encodeURIComponent(projectId)}/agent/conversations/${encodeURIComponent(convId)}/activate`,
      { method: "POST" },
    );
  },

  // --- Admin Ops: sandbox, audit logs, SQLite online backups ------------

  adminSandbox(): Promise<SandboxStatus> {
    return labRequest("/api/admin/sandbox");
  },

  adminAudit(params: { limit?: number; offset?: number; action?: string; actorId?: string } = {}): Promise<{
    entries: AuditLogEntry[];
    total: number;
  }> {
    const qs = new URLSearchParams();
    if (params.limit != null) qs.set("limit", String(params.limit));
    if (params.offset != null) qs.set("offset", String(params.offset));
    if (params.action) qs.set("action", params.action);
    if (params.actorId) qs.set("actorId", params.actorId);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return labRequest(`/api/admin/audit${suffix}`);
  },

  adminCreateBackup(): Promise<BackupSnapshot> {
    return labRequest("/api/admin/backup", { method: "POST" });
  },

  adminBackupDownloadUrl(): string {
    return "/api/admin/backup/download";
  },
};

export type SandboxStatus = {
  available: boolean;
  mode: "strict" | "auto" | "off";
  active: boolean;
  bwrapPath: string;
  version: string;
  reason: string;
};

export type AuditLogEntry = {
  id: number;
  at: number;
  actorId: string;
  actorType: string;
  action: string;
  targetType: string;
  targetId: string;
  ipAddress: string;
  detail: Record<string, unknown>;
};

export type BackupSnapshot = {
  ok: boolean;
  filename: string;
  path: string;
  sizeBytes: number;
  createdAt: number;
};

export type UserLlmState = {
  hasPersonalOverride: boolean;
  personal: {
    provider: string;
    baseUrl: string;
    model: string;
    hasApiKey: boolean;
    keyTail: string;
  };
  effective: {
    source: "personal" | "lab" | "instance";
    provider: string;
    baseUrl: string;
    model: string;
    hasApiKey: boolean;
    keyTail: string;
    ready: boolean;
  };
};

export type AgentConversation = {
  id: string;
  projectId: string;
  createdBy: string | null;
  createdByName: string;
  title: string;
  visibility: "shared" | "private";
  provider: string;
  model: string;
  isDefault: boolean;
  canManage: boolean;
  createdAt: number;
  updatedAt: number;
};

export type ConversationsState = {
  conversations: AgentConversation[];
  activeConversationId: string;
  busy: boolean;
  remoteExec: {
    bound: boolean;
    allowed: boolean;
    hostAlias: string;
    remotePath: string;
  };
};

export type LabAgentToken = {
  id: string;
  projectId: string;
  createdBy: string | null;
  agentName: string;
  scopes: string[];
  createdAt: number;
  expiresAt: number | null;
  lastUsedAt: number | null;
  revokedAt: number | null;
  status: "active" | "expired" | "revoked";
};

export type CreateAgentTokenResult = {
  token: string;
  record: LabAgentToken;
  mcpUrl: string;
  mcpConfig: Record<string, unknown>;
};

export type GitSshInfo = {
  enabled: boolean;
  publicHost: string;
  port: number;
  username: string;
  hostKeyFingerprint: string;
};

export type LabClientSshKey = {
  id: string;
  ownerUserId: string;
  name: string;
  keyType: string;
  publicKey: string;
  fingerprint: string;
  createdAt: number;
  lastUsedAt: number | null;
};

export type LabSshKey = {
  id: string;
  ownerUserId: string;
  projectId: string | null;
  name: string;
  publicKey: string;
  fingerprint: string;
  createdAt: number;
};

export type LabSshHost = {
  id: string;
  ownerUserId: string;
  alias: string;
  hostname: string;
  port: number;
  username: string;
  keyId: string | null;
  proxyJump: string;
  hostKeyFingerprint: string;
  createdAt: number;
};
