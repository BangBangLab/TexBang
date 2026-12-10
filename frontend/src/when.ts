/** "4 min ago", roughly.
 *
 *  Rough is the point.  The rows that carry this exist so someone can
 *  recognise a machine or a project, and a timestamp to the second invites
 *  reading it as a security log, which none of them are.  Shared between
 *  the access card's browsers and the projects screen's rows so two lists
 *  answering "when" do not answer it two different ways.
 *
 *  `at` is Unix seconds, which is what the server sends.  A zero is a time
 *  that never happened, and the caller has the words for that; this
 *  answers with nothing rather than "56 years ago". */
import { pick } from "./i18n";

export function ago(at: number, now: number = Date.now()): string {
  if (!at) return "";
  const seconds = Math.max(0, (now - at * 1000) / 1000);
  if (seconds < 90) return pick("刚刚", "just now");
  const minutes = seconds / 60;
  if (minutes < 60) {
    const n = Math.round(minutes);
    return pick(`${n} 分钟前`, `${n} min ago`);
  }
  const hours = minutes / 60;
  if (hours < 24) {
    const n = Math.round(hours);
    return pick(`${n} 小时前`, `${n} h ago`);
  }
  const days = Math.round(hours / 24);
  return days === 1 ? pick("昨天", "yesterday") : pick(`${days} 天前`, `${days} days ago`);
}
