/** Shared conversation history and focus return for annotation cards. */
import type { CommentThread } from "../api";
import type { Mark } from "../highlights/geometry";
import { colourFor } from "../collab";
import { currentLocale, pick, usePick } from "../i18n";

/** When, the way the history and the trash say it: the clock today, the
 *  weekday this week, the date before that. */
export function whenSaid(at: number, now = Date.now()): string {
  const date = new Date(at);
  const today = new Date(now);
  const locale = currentLocale();
  if (date.toDateString() === today.toDateString()) {
    return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  }
  if (now - at < 6 * 24 * 3600 * 1000) {
    return date.toLocaleDateString(locale, { weekday: "short" });
  }
  return date.toLocaleDateString(locale, { day: "numeric", month: "short" });
}

/** "2 replies", in words, never a badge. */
export function repliesSaid(thread: CommentThread): string {
  const replies = thread.messages.length - 1;
  return replies <= 0 ? "" : pick(`${replies} 条回复`, replies === 1 ? "1 reply" : `${replies} replies`);
}

function Who({ name, mine, agent }: { name: string; mine?: boolean; agent?: boolean }) {
  const t = usePick();
  // The agent's reply is under its own name in the pen's ink, the colour
  // the chat already gives it, rather than a collaborator's colour.
  if (agent) {
    return <b className="font-semibold text-pen" data-agent="true">{name}</b>;
  }
  return (
    <b
      className="font-semibold"
      style={mine ? undefined : { color: colourFor(name) }}
    >
      {mine ? t("你", "You") : name}
    </b>
  );
}

/** The control a thread was opened from, when opening it moved focus on
 *  the way: the drawer's row jumps the editor to the line before the card
 *  mounts, so the card's own "where focus was" is the editor, and Escape
 *  left a keyboard user in the manuscript rather than on the row. */
let opener: HTMLElement | null = null;
export function openedFrom(element: HTMLElement | null) {
  opener = element;
}

export function returnToOpener() {
  const back = opener;
  opener = null;
  if (back?.isConnected) back.focus({ preventScroll: true });
}

export function Messages({ mark, editing = false }: { mark: Mark; editing?: boolean }) {
  const t = usePick();
  const messages = mark.messages.filter(m => !editing || m.role !== "instruction" || m.round !== mark.round);
  return <div className="nx-comment-messages">
    {messages.map(m => <div key={m.id} data-testid="comment-message" className="nx-comment-message">
      <div className="nx-comment-who t-meta">
        <Who name={m.name || (m.agent ? "Agent" : t("作者未知", "Unknown author"))} mine={m.mine} agent={m.agent} />
        {mark.round > 1 && <span>{t(`第 ${m.round} 轮`, `Round ${m.round}`)}</span>}
        <span className="flex-1" />
        {m.at > 0 && <span className="tabular-nums text-ink-3">{whenSaid(m.at)}</span>}
      </div>
      <div className="nx-comment-body t-ui">{m.body}</div>
    </div>)}
  </div>;
}

export function Suggestion({ mark }: { mark: Mark }) {
  return mark.suggestion ? <div className="nx-comment-suggestion" data-testid="comment-suggestion-shown">
    <del>{mark.quote}</del> <ins>{mark.suggestion}</ins>
  </div> : null;
}
