import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import api from "../api";
import { usePick } from "../i18n";
import { under, useOnScreen } from "../place-menu";
import { Button } from "../ui/Button";
import { Chip, Pressable } from "../ui/controls";
import { shellTheme } from "../ui/FloatingCard";
import { ChevronDownIcon, LogOutIcon, UserIcon } from "../ui/icons";
import { useDismiss } from "../useDismiss";

export type CurrentUserInfo = {
  role: "admin" | "member";
  name: string;
  email: string;
  sessions?: number;
};

const MENU_WIDTH = 276;

/** Clickable current-user pill in the app bar that reveals basic account
 *  details (display name, email, role, active sessions) and a sign-out button. */
export default function UserMenu({
  user,
  onSignedOut,
}: {
  user: CurrentUserInfo;
  onSignedOut?: () => void;
}) {
  const t = usePick();
  const [open, setOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onResize = () => setRevision((count) => count + 1);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [open]);

  const wanted = useMemo(
    () => (open ? under(triggerRef.current, MENU_WIDTH, "right", 6) : null),
    [open, revision],
  );
  const placed = useOnScreen(panelRef, wanted, String(revision));
  useDismiss(panelRef, open, () => setOpen(false), triggerRef);

  const label = user.name || user.email;
  const roleShort = user.role === "admin" ? t("管理员", "Admin") : t("成员", "Member");
  const roleFull =
    user.role === "admin" ? t("实验室管理员", "Lab administrator") : t("普通成员", "Lab member");

  const signOut = async () => {
    if (signingOut) return;
    setSigningOut(true);
    setError("");
    try {
      await api.signOut();
      if (onSignedOut) {
        onSignedOut();
      } else {
        window.location.reload();
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : t("退出登录失败，请稍后重试。", "Could not sign out. Please try again."),
      );
      setSigningOut(false);
    }
  };

  const at = placed ?? (wanted ? { left: wanted.left, top: wanted.top } : null);
  const host = typeof document !== "undefined" ? document.getElementById("root") ?? document.body : null;

  return (
    <>
      <Pressable
        ref={triggerRef}
        type="button"
        className="nx-appbar-user"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={t(`当前账号：${label}，点击查看基本信息或退出登录`, `Signed in as ${label}. View account info or sign out.`)}
        title={t(`当前账号：${label}`, `Account: ${label}`)}
        data-open={open || undefined}
        data-testid="lab-current-user"
        onClick={() => {
          setError("");
          setOpen((current) => !current);
        }}
      >
        <UserIcon size={14} />
        <span className="nx-appbar-user-name">{label}</span>
        <ChevronDownIcon size={11} />
      </Pressable>

      {open && at && host
        ? createPortal(
            <div
              ref={panelRef}
              role="dialog"
              aria-label={t("账号信息", "Account")}
              data-testid="user-menu-popover"
              className={`nx-user-menu nx-arrive ${shellTheme()}`}
              style={{ left: at.left, top: at.top, width: MENU_WIDTH }}
              onClick={(event) => event.stopPropagation()}
            >
              <div className="nx-user-menu-head">
                <span className="nx-user-menu-avatar" aria-hidden="true">
                  <UserIcon size={16} />
                </span>
                <div className="nx-user-menu-identity">
                  <div className="nx-user-menu-name-row">
                    <span className="nx-user-menu-name" data-testid="user-menu-name">
                      {label}
                    </span>
                    <Chip data-testid="user-menu-role">{roleShort}</Chip>
                  </div>
                  {user.email ? (
                    <div className="nx-user-menu-email" data-testid="user-menu-email">
                      {user.email}
                    </div>
                  ) : null}
                </div>
              </div>

              <div className="nx-user-menu-body">
                <div className="nx-user-menu-row">
                  <span className="nx-user-menu-label">{t("身份角色", "Role")}</span>
                  <span className="nx-user-menu-val">{roleFull}</span>
                </div>
                {typeof user.sessions === "number" && user.sessions > 0 ? (
                  <div className="nx-user-menu-row">
                    <span className="nx-user-menu-label">{t("当前会话", "Active sessions")}</span>
                    <span className="nx-user-menu-val tnum">{user.sessions}</span>
                  </div>
                ) : null}
              </div>

              {error ? (
                <p className="nx-user-menu-error" role="alert" data-testid="user-menu-error">
                  {error}
                </p>
              ) : null}

              <div className="nx-user-menu-foot">
                <Button
                  variant="ghost"
                  size="sm"
                  className="nx-user-menu-signout"
                  icon={<LogOutIcon size={14} />}
                  disabled={signingOut}
                  data-testid="user-sign-out"
                  onClick={() => void signOut()}
                >
                  {signingOut ? t("正在退出…", "Signing out…") : t("退出登录", "Sign out")}
                </Button>
              </div>
            </div>,
            host,
          )
        : null}
    </>
  );
}
