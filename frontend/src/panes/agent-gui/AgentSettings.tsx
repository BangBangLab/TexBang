import { usePick } from "../../i18n";
import { BoltIcon, LockIcon } from "../../ui/icons";
import { ChoiceMenu } from "./ControlMenu";
import type { Mode, Send, Session } from "./state";

function effortName(level: string, t: ReturnType<typeof usePick>) {
  switch (level) {
    case "": return t("默认", "Default");
    case "none": return t("关闭", "Off");
    case "minimal": return t("最低", "Minimal");
    case "low": return t("低", "Low");
    case "medium": return t("中", "Medium");
    case "high": return t("高", "High");
    case "xhigh": return t("特高", "Extra high");
    case "max": return t("最高", "Max");
    case "ultra": return t("极高", "Ultra");
    case "persistent": return t("持续", "Persistent");
    default: return level;
  }
}

export default function AgentSettings({ session, disabled, send }: {
  session: Session;
  disabled: boolean;
  send: Send;
}) {
  const t = usePick();
  const { mode, model, models, efforts, effort } = session;
  const modes = [
    { id: "auto", name: t("自动", "Auto"),
      note: t("自动允许助手请求的工具操作。遇到问题仍会等你回答。",
        "Allow tool requests automatically. Questions still wait for your reply.") },
    { id: "ask", name: t("询问", "Ask"),
      note: t("助手请求权限时，由你决定是否允许这次操作。",
        "Decide each time the agent requests permission.") },
  ] as const;
  return (
    <>
      <ChoiceMenu<Mode> name="mode" label={t("审批模式", "Approval mode")} value={mode}
        icon={mode === "auto" ? <BoltIcon size={14} /> : <LockIcon size={14} />}
        disabled={disabled} choices={modes} onChange={(mode) => send({ type: "mode", mode })} />
      <span className="min-w-0 flex-1" />
      {models.length > 0 && (
        <ChoiceMenu name="model" label={t("选择模型", "Choose model")} value={model}
          disabled={disabled} choices={models} onChange={(model) => send({ type: "model", model })} />
      )}
      {efforts.length > 0 && (
        <ChoiceMenu name="effort" label={t("推理强度", "Reasoning effort")} value={effort}
          disabled={disabled} choices={efforts.map((id) => ({ id, name: effortName(id, t) }))}
          onChange={(effort) => send({ type: "effort", effort })} />
      )}
    </>
  );
}
