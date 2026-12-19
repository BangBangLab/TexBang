import { useState } from "react";
import { usePick } from "../../i18n";
import { Button } from "../../ui/Button";
import { Field } from "../../ui/controls";
import type { Question, Request, Send } from "./state";

type Reply = { text: string; checked: string[] };

function encodeReply({ text, checked }: Reply): string {
  if (!checked.length) return text.trim();
  const values = text.trim() ? [...new Set([...checked, text.trim()])] : checked;
  return values.length === 1 ? values[0] : JSON.stringify(values);
}

/** Pending prompts remain reachable while the reader scrolls through a
 *  tool's output. The server removes an answered request for every client. */
export default function Requests({ request, send }: { request: Request; send: Send }) {
  const t = usePick();
  // Native question identifiers may also be prototype property names.
  const [replies, setReplies] = useState(new Map<string, Reply>());
  const reply = (id: string) => replies.get(id) ?? { text: "", checked: [] };
  const update = (id: string, patch: Partial<Reply>) => {
    setReplies(new Map(replies).set(id, { ...reply(id), ...patch }));
  };
  function choose({ id, multiSelect }: Question, option: string) {
    if (!multiSelect) return update(id, { text: option });
    const { checked } = reply(id);
    update(id, { checked: checked.includes(option) ? checked.filter((v) => v !== option) : [...checked, option] });
  }
  const permission = request.type === "permission";
  const answers = permission ? {} : Object.fromEntries(request.questions.map(({ id }) => [id, encodeReply(reply(id))]));
  const canAnswer = permission || Object.values(answers).every(Boolean);

  return (
    <section className="nx-confirm nx-gui-request" data-testid="gui-request" aria-live="polite">
      {permission ? (
        <>
          <strong className="t-ui">{request.title || t("允许执行此操作吗？", "Allow this action?")}</strong>
          {request.detail && <pre className="t-code-sm whitespace-pre-wrap">{request.detail}</pre>}
        </>
      ) : request.questions.map((q) => (
        <fieldset key={q.id} className="mb-2 min-w-0">
          <legend className="t-ui mb-1 whitespace-pre-wrap">{q.question}</legend>
          {q.multiSelect && <p className="t-meta mb-1 text-ink-3">{t("可多选", "Select all that apply")}</p>}
          {q.options?.map((option) => (
            <Button
              key={option}
              variant="ghost"
              aria-pressed={q.multiSelect ? reply(q.id).checked.includes(option) : reply(q.id).text === option}
              className="nx-gui-option"
              onClick={() => choose(q, option)}
            >
              {option}
            </Button>
          ))}
          <Field
            frameClassName="w-full"
            data-testid="gui-reply"
            aria-label={q.question}
            placeholder={t("输入回答", "Type an answer")}
            value={reply(q.id).text}
            onChange={(event) => update(q.id, { text: event.target.value })}
          />
        </fieldset>
      ))}
      <div className="nx-confirm-actions">
        <Button
          variant="ghost"
          data-testid="gui-deny"
          onClick={() => send({ type: "answer", id: request.id, value: "deny" })}
        >
          {permission ? t("拒绝", "Deny") : t("跳过", "Skip")}
        </Button>
        <Button
          variant="pen"
          data-testid={permission ? "gui-allow" : "gui-answer"}
          disabled={!canAnswer}
          onClick={() => send({
            type: "answer", id: request.id, value: "allow",
            ...(permission ? {} : { answers }),
          })}
        >
          {permission ? t("允许一次", "Allow once") : t("提交回答", "Send answer")}
        </Button>
      </div>
    </section>
  );
}
