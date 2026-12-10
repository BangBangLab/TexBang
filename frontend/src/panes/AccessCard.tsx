import { useCallback, useEffect, useRef, useState } from "react";
import api, { type AuthState } from "../api";
import { pick, usePick } from "../i18n";
import { Sheet } from "../ui/Sheet";
import { Button, IconButton } from "../ui/Button";
import { Field as KitField, Heading as KitHeading } from "../ui/controls";
import { CloseIcon } from "../ui/icons";
import { ago } from "../when";
import UserLlmCard from "../lab/UserLlmCard";

/** The password, the name collaborators see, and every browser signed in.
 *
 *  A sheet rather than another section of the settings card, which is 248px
 *  wide and already holds nine rows.  This one has a list in it whose length
 *  is not known in advance, and three of its controls are destructive enough
 *  to want a sentence of explanation beside them rather than a label.
 *
 *  The three things here belong together because they are the same subject
 *  seen three ways: what the front door is, who is currently through it, and
 *  what your name is once you are inside.  That last one reads oddly here
 *  until collaboration is switched on, at which point it is the first thing
 *  anyone looks for.
 */
/** Announced the moment a password is saved, rather than on the way out.
 *
 *  It was a callback prop, and a prop only reaches the one place that passes
 *  it.  This card has two mount points -- the nudge at the foot of the
 *  project list, and the settings row behind the cog -- and only the first
 *  passed the callback, so setting a password from the cog left the nudge
 *  three inches below still saying the install had no password, for the rest
 *  of the visit.  An event reaches both, and a third mount point later cannot
 *  forget to wire it.  The same shape as APPEARANCE_CHANGED in appearance.ts,
 *  and for the same reason: the thing that needs to know is not the thing
 *  that opened this. */
export const ACCESS_CHANGED = "nexttex:access";

export default function AccessCard({
  onClose,
  focus = "password",
}: {
  onClose: () => void;
  /** Which field takes the cursor.  The nudge on the projects screen opens
   *  this wanting the password; the settings row opens it wanting whatever
   *  the reader came for, which is usually the name. */
  focus?: "password" | "name";
}) {
  const t = usePick();
  const [state, setState] = useState<AuthState | null>(null);
  const [reading, setReading] = useState(true);
  const [name, setName] = useState("");
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");
  const [done, setDone] = useState("");
  const first = useRef<HTMLInputElement | null>(null);
  const leaving = useRef<number | null>(null);
  const alive = useRef(true);


  // A card whose whole job is done should not need dismissing. Left open,
  // it re-rendered as *"Change the password"*, complete with a Current
  // password field -- so the writer who had just set one was looking at a
  // screen implying it had not taken. Say it worked, then leave.
  useEffect(() => {
    if (!done) return;
    leaving.current = window.setTimeout(onClose, 1800);
    return () => {
      if (leaving.current) window.clearTimeout(leaving.current);
    };
  }, [done, onClose]);

  /** Read the install's settings.  Pulled out of its effect so the failure
   *  path has something to offer: it used to be a bare one-shot, and a
   *  failed read set `error` while leaving `state` null -- but the region
   *  that draws `error` is inside the branch that requires `state`, so the
   *  card sat on "Reading…" with no message, no retry and no way to find
   *  out what had happened, and reopening it ran the same one shot again. */
  const read = useCallback(() => {
    setError("");
    setReading(true);
    return api
      .auth()
      .then((next) => {
        if (!alive.current) return;
        setState(next);
        setName(next.displayName);
      })
      .catch(() => {
        if (alive.current) setError(pick("无法读取当前安装的访问设置。", "Could not read this install's settings."));
      })
      .finally(() => {
        if (alive.current) setReading(false);
      });
  }, []);

  useEffect(() => {
    alive.current = true;
    read();
    return () => {
      alive.current = false;
    };
  }, [read]);

  // Once, when the settings first arrive. Keyed on the state itself, it ran
  // again when saving the name updated it, and took the caret from whatever
  // was being typed: a confirmation half typed into "Again" went on in the
  // password box above it, and the card said the two did not match.
  const ready = state !== null;
  useEffect(() => {
    if (ready) first.current?.focus();
  }, [ready, focus]);

  // Said out loud rather than left as a colour change, and cleared after a
  // moment so the card does not accumulate a log of everything you did.
  useEffect(() => {
    if (!said) return;
    const timer = window.setTimeout(() => setSaid(""), 4000);
    return () => window.clearTimeout(timer);
  }, [said]);

  const hasPassword = state?.hasPassword ?? false;

  const savePassword = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    if (password.length < 8) {
      setError(t("密码至少需要 8 个字符。", "Use at least eight characters."));
      return;
    }
    if (password !== confirm) {
      setError(t("两次输入的密码不一致。", "Those two do not match."));
      return;
    }
    setBusy(true);
    try {
      const chosen = name.trim();
      await api.setPassword(password, current, chosen || undefined);
      setCurrent("");
      setPassword("");
      setConfirm("");
      // Not `said`, which clears itself after four seconds and would race
      // the close; and not a re-read of the state, which is what turned
      // this back into a form.
      window.dispatchEvent(new CustomEvent(ACCESS_CHANGED));
      setDone(
        hasPassword
          ? t("密码已修改，其他浏览器已全部退出登录。", "Password changed. Your other browsers were signed out.")
          : chosen
            ? t(`密码已设置，协作者将看到你的显示名称「${chosen}」。`, `Password set, and you are ${chosen} to your collaborators.`)
            : t("密码已设置，当前浏览器将保持登录状态。", "Password set. This browser stays signed in."),
      );
    } catch (failure: any) {
      setError(failure?.message || t("操作未成功。", "That did not work."));
    } finally {
      setBusy(false);
    }
  };

  const saveName = async () => {
    const trimmed = name.trim();
    if (!state || trimmed === state.displayName) return;
    // Cleared on the way in, as saving a password already did. An error
    // wins the region below outright and has no timer, so one that is left
    // standing does not merely linger: it hides the confirmation of every
    // action that succeeds afterwards.
    setError("");
    try {
      await api.setDisplayName(trimmed);
      setState({ ...state, displayName: trimmed });
      setSaid(t("名称已保存。", "Name saved."));
    } catch {
      setError(t("无法保存名称。", "Could not save that name."));
    }
  };

  const signOutOthers = async () => {
    setError("");
    try {
      const { sessions } = await api.signOutOthers();
      setState(state ? { ...state, sessions } : state);
      setSaid(t("其他所有浏览器均已退出登录。", "Every other browser was signed out."));
    } catch {
      setError(t("无法退出其他浏览器的登录。", "Could not sign the other browsers out."));
    }
  };

  const others = (state?.sessions ?? []).filter((one) => !one.current).length;

  return (
    <Sheet open onClose={onClose} labelledBy="access-heading" testid="access-card" width={420}>
        {/* As the page draws it: the heading with the close glyph at its
            right, the labels over what they label, and the foot holding
            the two actions. */}
        <div className="flex items-center justify-between">
          <KitHeading id="access-heading">{t("访问与账号", "Access")}</KitHeading>
          <IconButton label={t("关闭", "Close")} data-testid="access-close" onClick={onClose}>
            <CloseIcon />
          </IconButton>
        </div>

        {done ? (
          <p
            role="status"
            data-testid="access-done"
            className="t-meta pt-0.5 pb-1.5 text-ok"
          >
            {done}
          </p>
        ) : !state ? (
          // Reading, or the read failed. The second case used to be
          // indistinguishable from the first, for ever.
          <div className="pb-1">
            {reading ? (
              <div className="t-meta text-ink-3">{t("正在读取…", "Reading…")}</div>
            ) : (
              <>
                <p className="t-meta text-error" data-testid="access-error">
                  {error || t("无法读取当前安装的访问设置。", "Could not read this install's settings.")}
                </p>
                <Button
                  variant="ghost"
                  className="mt-2"
                  data-testid="access-retry"
                  onClick={() => read()}
                >
                  {t("重试", "Try again")}
                </Button>
              </>
            )}
          </div>
        ) : (
          <>
            {/* --- lab account summary -------------------------------- */}
            {state.mode === "lab" && state.user?.email ? (
              <div className="mb-2 rounded border border-surface-3 bg-surround px-2.5 py-2" data-testid="lab-account-summary">
                <div className="t-meta font-medium text-ink">{state.user.email}</div>
                <div className="t-micro text-ink-3">{t(`角色：${state.user.role}`, `Role: ${state.user.role}`)}</div>
              </div>
            ) : null}

            {/* --- the name ------------------------------------------- */}
            <Heading>{t("显示名称", "Your name")}</Heading>
            <div className="py-1">
              <p className="t-micro mb-1.5 text-ink-3">
                {t(
                  "协作者将在你的光标和版本记录旁看到此名称。在共享项目之前，任何数据都不会离开本机。",
                  "What collaborators see beside your cursor and your versions. Nothing leaves this machine until you share a project.",
                )}
              </p>
              <KitField
                ref={focus === "name" ? first : undefined}
                value={name}
                data-testid="display-name"
                aria-label={t("显示名称", "Your name")}
                placeholder={t("显示名称", "Your name")}
                maxLength={60}
                frameClassName="w-full"
                onChange={(event) => setName(event.target.value)}
                onBlur={saveName}
                onKeyDown={(event) => {
                  if (event.key === "Enter") event.currentTarget.blur();
                }}
              />
            </div>

            {/* --- the password --------------------------------------- */}
            <Heading>{hasPassword ? t("修改密码", "Change the password") : t("设置密码", "Set a password")}</Heading>
            <form id="access-password" className="py-1" onSubmit={savePassword}>
              {!hasPassword ? (
                <p className="t-micro mb-2 border-l-2 border-warn pl-2 text-ink-2">
                  {t(
                    "在设置密码之前，唯一的访问方式是服务端打印的链接，任何持有该链接的人都可以读取和编辑你的项目。",
                    "Until you set one, the only way in is the link the server printed, and anyone holding that link can read and edit your projects.",
                  )}
                </p>
              ) : null}
              {hasPassword ? (
                <Field
                  label={t("当前密码", "Current password")}
                  value={current}
                  autoComplete="current-password"
                  onChange={setCurrent}
                  inputRef={focus === "password" ? first : undefined}
                />
              ) : null}
              <Field
                label={hasPassword ? t("新密码", "New password") : t("密码", "Password")}
                value={password}
                autoComplete="new-password"
                onChange={setPassword}
                inputRef={!hasPassword && focus === "password" ? first : undefined}
              />
              <Field
                label={t("确认密码", "Again")}
                value={confirm}
                autoComplete="new-password"
                onChange={setConfirm}
              />
              {hasPassword ? (
                <p className="t-micro mt-1.5 text-ink-3">
                  {t("修改密码后，其他已登录的浏览器都将退出登录。", "Changing it signs every other browser out.")}
                </p>
              ) : null}
            </form>

            {/* --- personal LLM override (lab mode) ------------------- */}
            {state.mode === "lab" ? <UserLlmCard /> : null}

            {/* --- who is signed in ----------------------------------- */}
            <Heading>{t("已登录的浏览器", "Signed-in browsers")}</Heading>
            <ul className="nx-members">
              {state.sessions.map((one) => (
                <li key={one.id} className="nx-member">
                  <span className="min-w-0 truncate text-ink">
                    {one.label || t("浏览器", "A browser")}
                    {one.current ? (
                      <span className="t-meta ml-2 text-ink-3">{t("当前设备", "this one")}</span>
                    ) : null}
                  </span>
                  <span
                    className="nx-member-tail tnum"
                    title={t(`首次登录于 ${ago(one.created)}`, `First signed in ${ago(one.created)}`)}
                  >
                    {ago(one.lastSeen)}
                  </span>
                </li>
              ))}
              {state.sessions.length === 0 ? (
                <li className="t-meta py-1.5 text-ink-3">
                  {t("无。当前浏览器正通过访问链接登录。", "None. This browser is using the printed link.")}
                </li>
              ) : null}
            </ul>

            <div aria-live="polite" className="pt-2 empty:hidden">
              {error ? (
                <p className="t-micro text-error" data-testid="access-error">
                  {error}
                </p>
              ) : said ? (
                <p className="t-micro text-ok" data-testid="access-said">
                  {said}
                </p>
              ) : null}
            </div>

            <div className="nx-sheet-foot">
              {others > 0 ? (
                <Button variant="quiet" className="mr-auto" data-testid="sign-out-others" onClick={signOutOthers}>
                  {t(`退出其他 ${others} 个浏览器`, `Sign out ${others} other browser${others === 1 ? "" : "s"}`)}
                </Button>
              ) : (
                <span className="t-meta mr-auto text-ink-3">{t("没有其他已登录的浏览器。", "No other browsers are signed in.")}</span>
              )}
              <Button
                type="submit"
                form="access-password"
                variant="ghost"
                disabled={busy}
                data-testid="save-password"
              >
                {busy ? t("正在保存…", "Saving…") : hasPassword ? t("修改密码", "Change password") : t("设置密码", "Set password")}
              </Button>
            </div>
          </>
        )}
    </Sheet>
  );
}

function Heading({ children }: { children: React.ReactNode }) {
  return <div className="nx-section-label">{children}</div>;
}

function Field({
  label,
  value,
  autoComplete,
  onChange,
  inputRef,
}: {
  label: string;
  value: string;
  autoComplete: string;
  onChange: (value: string) => void;
  inputRef?: React.RefObject<HTMLInputElement | null>;
}) {
  return (
    <label className="mt-1.5 block first:mt-0">
      {label ? (
        <span className="t-micro mb-0.75 block text-ink-3">{label}</span>
      ) : null}
      <KitField
        ref={inputRef}
        type="password"
        value={value}
        autoComplete={autoComplete}
        frameClassName="w-full"
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}
