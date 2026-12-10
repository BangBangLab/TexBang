import { useCallback, useEffect, useState } from "react";
import { pick, usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Chip, Field, Heading, Select, TextArea } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { ago } from "../when";
import { labApi, type CreateAgentTokenResult, type LabAgentToken } from "./api";

/** Issue revocable project-scoped Agent tokens and copy MCP configs for SSH Coding Agents. */
export default function AgentConnectSheet({
  projectId,
  onClose,
}: {
  projectId: string;
  onClose: () => void;
}) {
  const t = usePick();
  const [tokens, setTokens] = useState<LabAgentToken[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState("");

  const [agentName, setAgentName] = useState("Claude Code (SSH)");
  const [scopePreset, setScopePreset] = useState<"full" | "read_comment" | "read">("full");
  const [ttlDays, setTtlDays] = useState("30");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreateAgentTokenResult | null>(null);

  const load = useCallback(async () => {
    setError("");
    setLoading(true);
    try {
      const res = await labApi.agentTokens(projectId);
      setTokens(res.tokens);
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法加载助手令牌。", "Could not load Agent tokens."));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  const issue = async () => {
    if (!agentName.trim() || creating) return;
    setCreating(true);
    setError("");
    setCopied("");
    const scopes =
      scopePreset === "full"
        ? ["read", "write", "compile", "comment"]
        : scopePreset === "read_comment"
          ? ["read", "comment"]
          : ["read"];
    try {
      const res = await labApi.createAgentToken(projectId, {
        agentName: agentName.trim(),
        scopes,
        ttlDays: Number.parseInt(ttlDays, 10) || 30,
      });
      setCreated(res);
      setTokens((prev) => [res.record, ...prev]);
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法创建助手令牌。", "Could not create Agent token."));
    } finally {
      setCreating(false);
    }
  };

  const revoke = async (tokenId: string) => {
    setError("");
    try {
      const { record } = await labApi.revokeAgentToken(projectId, tokenId);
      setTokens((prev) => prev.map((t) => (t.id === tokenId ? record : t)));
    } catch (err) {
      setError(err instanceof Error ? err.message : pick("无法撤销助手令牌。", "Could not revoke Agent token."));
    }
  };

  const copyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(label);
    } catch {
      setCopied("");
    }
  };

  const mcpJson = created ? JSON.stringify(created.mcpConfig, null, 2) : "";
  const stdioCmd = created
    ? `python3 -m texbang.mcp_bridge --url "${created.mcpUrl}" --token "${created.token}"`
    : "";

  const tokenStatusLabel = (status: string) =>
    status === "active"
      ? t("有效", "active")
      : status === "revoked"
        ? t("已撤销", "revoked")
        : status === "expired"
          ? t("已过期", "expired")
          : status;

  return (
    <Sheet open onClose={onClose} label={t("连接 SSH / 外部编程助手", "Connect SSH / Coding Agent")} testid="agent-connect-sheet" width={600}>
      <Heading level={2} display>{t("连接 SSH / 外部编程助手", "Connect SSH / Coding Agent")}</Heading>
      <p className="t-meta mt-1 text-ink-3">
        {t(
          "签发项目级令牌，让外部助手（如通过 SSH 连接的 Claude Code、Codex、OpenCode）与团队成员实时协同编辑 CRDT 文件、查看 LaTeX 报错并回复批注。",
          "Issue a project-scoped token so external Agents (Claude Code, Codex, OpenCode over SSH) can edit live CRDT files, inspect LaTeX diagnostics, and reply to comments alongside human collaborators.",
        )}
      </p>

      {error ? <p role="alert" className="t-meta mt-2 text-error">{error}</p> : null}

      <div className="mt-4 flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Field
            placeholder={t("助手名称（如 Claude Code on gpu01）", "Agent name (e.g. Claude Code on gpu01)")}
            value={agentName}
            data-testid="agent-token-name"
            onChange={(e) => setAgentName(e.target.value)}
          />
          <Select
            aria-label={t("令牌权限", "Token permissions")}
            className="nx-field"
            value={scopePreset}
            onChange={(e) => setScopePreset(e.target.value as "full" | "read_comment" | "read")}
          >
            <option value="full">{t("读取 + 编辑 + 编译 + 批注", "Read + Edit + Compile + Comment")}</option>
            <option value="read_comment">{t("仅读取 + 批注", "Read + Comment only")}</option>
            <option value="read">{t("仅读取", "Read only")}</option>
          </Select>
          <Select
            aria-label={t("令牌有效期", "Token expiry")}
            className="nx-field"
            value={ttlDays}
            onChange={(e) => setTtlDays(e.target.value)}
          >
            <option value="7">{t("7 天", "7 days")}</option>
            <option value="30">{t("30 天", "30 days")}</option>
            <option value="90">{t("90 天", "90 days")}</option>
          </Select>
          <Button
            variant="pen"
            size="sm"
            disabled={!agentName.trim() || creating}
            data-testid="agent-token-create"
            onClick={() => void issue()}
          >
            {creating ? t("正在创建…", "Creating…") : t("创建令牌", "Create token")}
          </Button>
        </div>

        {created ? (
          <div className="rounded border border-surface-3 bg-surround p-3" data-testid="agent-token-created">
            <p className="t-meta text-ink-2">
              {t("请立即复制此配置，明文令牌仅显示这一次。", "Copy this configuration now. The raw token is only shown once.")}
            </p>
            <div className="mt-2 flex items-center justify-between">
              <span className="t-micro font-semibold text-ink-2">Streamable HTTP MCP (.mcp.json)</span>
              <Button size="sm" onClick={() => void copyText("mcp", mcpJson)}>
                {copied === "mcp" ? t("已复制", "Copied") : t("复制 MCP JSON", "Copy MCP JSON")}
              </Button>
            </div>
            <TextArea
              readOnly
              rows={8}
              value={mcpJson}
              aria-label={t("MCP JSON 配置", "MCP JSON configuration")}
              className="nx-field nx-field-mono mt-1 w-full p-2"
            />
            <div className="mt-2 flex items-center justify-between">
              <span className="t-micro font-semibold text-ink-2">{t("Stdio MCP 桥接（适用于仅支持 stdio 的客户端）", "Stdio MCP bridge (for stdio-only clients)")}</span>
              <Button size="sm" onClick={() => void copyText("stdio", stdioCmd)}>
                {copied === "stdio" ? t("已复制", "Copied") : t("复制命令", "Copy command")}
              </Button>
            </div>
            <Field
              readOnly
              value={stdioCmd}
              aria-label={t("Stdio 桥接命令", "Stdio bridge command")}
              className="nx-field-mono mt-1"
            />
          </div>
        ) : null}

        <div className="flex flex-col gap-1.5">
          <div className="t-meta font-semibold text-ink-2">{t("已签发的助手令牌", "Issued Agent tokens")}</div>
          {loading ? (
            <p className="t-meta text-ink-3">{t("正在加载…", "Loading…")}</p>
          ) : tokens.length === 0 ? (
            <p className="t-meta text-ink-3">{t("该项目尚未签发任何外部助手令牌。", "No external Agent tokens issued for this project.")}</p>
          ) : (
            <ul className="flex flex-col gap-1.5" data-testid="agent-token-list">
              {tokens.map((tok) => (
                <li
                  key={tok.id}
                  className="flex items-center justify-between gap-2 rounded border border-surface-3 px-2.5 py-1.5"
                >
                  <div className="min-w-0">
                    <div className="truncate t-ui font-medium text-ink">{tok.agentName}</div>
                    <div className="t-micro text-ink-3">
                      {tok.scopes.join(", ")} · {t("创建于 ", "created ")}{ago(tok.createdAt * 1000)}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Chip>{tokenStatusLabel(tok.status)}</Chip>
                    {tok.status === "active" ? (
                      <Button
                        variant="quiet"
                        size="sm"
                        className="!text-error"
                        data-testid={`revoke-agent-${tok.id}`}
                        onClick={() => void revoke(tok.id)}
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

      <div className="nx-sheet-foot">
        <Button onClick={onClose}>{t("完成", "Done")}</Button>
      </div>
    </Sheet>
  );
}
