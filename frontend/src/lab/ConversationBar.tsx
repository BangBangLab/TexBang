import { useCallback, useEffect, useState } from "react";
import api from "../api";
import { Button } from "../ui/Button";
import { Select } from "../ui/controls";
import { replayTranscript, set, useStore } from "../store";
import { labApi, type AgentConversation } from "./api";

/** Compact shared/private conversation switcher at the top of the Web Agent column in lab mode. */
export default function ConversationBar({ projectId }: { projectId: string }) {
  const canEdit = useStore((s) => s.canEdit);
  const activeConversationId = useStore((s) => s.activeConversationId);
  const conversationsVersion = useStore((s) => s.conversationsVersion);
  const thinking = useStore((s) => s.thinking);

  const [labMode, setLabMode] = useState(false);
  const [conversations, setConversations] = useState<AgentConversation[]>([]);
  const [remoteAllowed, setRemoteAllowed] = useState(false);
  const [remoteAlias, setRemoteAlias] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    api
      .auth()
      .then((who) => {
        if (alive) setLabMode(who.mode === "lab");
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    if (!labMode || !projectId) return;
    try {
      const res = await labApi.listConversations(projectId);
      setConversations(res.conversations);
      setRemoteAllowed(Boolean(res.remoteExec?.allowed));
      setRemoteAlias(res.remoteExec?.hostAlias || "");
      if (!activeConversationId && res.activeConversationId) {
        set({ activeConversationId: res.activeConversationId });
      }
    } catch {
      // Leave quiet if not ready.
    }
  }, [labMode, projectId, activeConversationId]);

  useEffect(() => {
    void refresh();
  }, [refresh, conversationsVersion]);

  if (!labMode) return null;

  const selectedId = activeConversationId || conversations[0]?.id || "";
  const activeConv = conversations.find((c) => c.id === selectedId) || null;

  const onSelect = async (nextId: string) => {
    if (!nextId || nextId === selectedId) return;
    setBusy(true);
    setError("");
    try {
      if (canEdit) {
        const res = await labApi.activateConversation(projectId, nextId);
        set({ activeConversationId: res.conversation.id });
        replayTranscript(res.items, { running: res.busy });
      } else {
        const res = await api.agentTranscript(projectId, nextId);
        set({ activeConversationId: nextId });
        replayTranscript(res.items, { running: res.busy });
      }
    } catch (err: any) {
      setError(err?.message || "Could not switch conversation.");
    } finally {
      setBusy(false);
    }
  };

  const onCreate = async (visibility: "shared" | "private") => {
    setBusy(true);
    setError("");
    try {
      const created = await labApi.createConversation(projectId, {
        visibility,
        activate: true,
      });
      set({ activeConversationId: created.conversation.id });
      replayTranscript([], { running: false });
      await refresh();
    } catch (err: any) {
      setError(err?.message || "Could not create conversation.");
    } finally {
      setBusy(false);
    }
  };

  const onDelete = async () => {
    if (!activeConv || activeConv.isDefault || !activeConv.canManage) return;
    setBusy(true);
    setError("");
    try {
      const res = await labApi.deleteConversation(projectId, activeConv.id);
      const nextId = res.activeConversationId;
      set({ activeConversationId: nextId });
      const tr = await api.agentTranscript(projectId, nextId);
      replayTranscript(tr.items, { running: tr.busy });
      await refresh();
    } catch (err: any) {
      setError(err?.message || "Could not delete conversation.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="flex flex-col gap-1 border-b border-surface-3 bg-surround px-2.5 py-1.5"
      data-testid="lab-conversation-bar"
    >
      <div className="flex items-center gap-1.5">
        <Select
          aria-label="Agent conversation"
          data-testid="conversation-select"
          value={selectedId}
          disabled={busy || thinking || conversations.length === 0}
          className="min-w-0 flex-1"
          onChange={(e) => void onSelect(e.target.value)}
        >
          {conversations.map((conv) => (
            <option key={conv.id} value={conv.id}>
              {conv.visibility === "private" ? "[Private] " : "[Shared] "}
              {conv.title}
            </option>
          ))}
        </Select>
        {canEdit ? (
          <>
            <Button
              variant="quiet"
              disabled={busy || thinking}
              onClick={() => void onCreate("shared")}
              title="Start a new shared project conversation"
              data-testid="conv-new-shared"
            >
              + Shared
            </Button>
            <Button
              variant="quiet"
              disabled={busy || thinking}
              onClick={() => void onCreate("private")}
              title="Start a private conversation visible only to you"
              data-testid="conv-new-private"
            >
              + Private
            </Button>
          </>
        ) : null}
      </div>

      <div className="flex items-center justify-between gap-2">
        <span className="t-micro truncate text-ink-3">
          {activeConv?.visibility === "private"
            ? "Private thread (only visible to you)"
            : "Shared lab thread"}
          {remoteAllowed && remoteAlias ? ` · SSH exec: ${remoteAlias}` : ""}
        </span>
        {canEdit && activeConv && !activeConv.isDefault && activeConv.canManage ? (
          <Button
            variant="quiet"
            disabled={busy || thinking}
            onClick={() => void onDelete()}
            data-testid="conv-delete"
          >
            Delete
          </Button>
        ) : null}
      </div>

      {error ? (
        <p className="t-micro text-error" data-testid="conv-error">
          {error}
        </p>
      ) : null}
    </div>
  );
}
