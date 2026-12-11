"""Optional SMTP mailer for sending TexBang invite links.

SMTP is deliberately optional: when unconfigured, invite creation still succeeds
and returns the one-time invite URL for the admin to copy and share directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
import os
import smtplib
import ssl


@dataclass(frozen=True)
class SmtpConfig:
    host: str = ""
    port: int = 587
    username: str = ""
    password: str = ""
    sender: str = ""
    use_tls: bool = True
    use_ssl: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.host.strip() and (self.sender.strip() or self.username.strip()))

    @classmethod
    def from_dict(cls, data: dict | None) -> SmtpConfig:
        if not isinstance(data, dict):
            return cls()
        raw_port = data.get("port")
        try:
            port = int(raw_port) if raw_port not in (None, "") else 587
        except (TypeError, ValueError):
            port = 587
        if not (1 <= port <= 65535):
            port = 587
        return cls(
            host=str(data.get("host") or "").strip(),
            port=port,
            username=str(data.get("username") or "").strip(),
            password=str(data.get("password") or ""),
            sender=str(data.get("sender") or "").strip(),
            use_tls=bool(data.get("useTls", data.get("use_tls", True))),
            use_ssl=bool(data.get("useSsl", data.get("use_ssl", False))),
        )

    @classmethod
    def from_env(cls) -> SmtpConfig:
        host = os.environ.get("TEXBANG_SMTP_HOST", "").strip()
        if not host:
            return cls()
        port_raw = os.environ.get("TEXBANG_SMTP_PORT", "587").strip()
        port = int(port_raw) if port_raw.isdigit() else 587
        return cls(
            host=host,
            port=port,
            username=os.environ.get("TEXBANG_SMTP_USER", "").strip(),
            password=os.environ.get("TEXBANG_SMTP_PASSWORD", ""),
            sender=os.environ.get("TEXBANG_SMTP_FROM", "").strip(),
            use_tls=os.environ.get("TEXBANG_SMTP_TLS", "1").strip().lower() not in ("0", "false", "no"),
            use_ssl=os.environ.get("TEXBANG_SMTP_SSL", "0").strip().lower() in ("1", "true", "yes"),
        )


@dataclass(frozen=True)
class MailResult:
    sent: bool
    detail: str


def _deliver_email(config: SmtpConfig, msg: EmailMessage, success_detail: str) -> MailResult:
    try:
        if config.use_ssl:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(config.host, config.port, timeout=15, context=context) as server:
                if config.username:
                    server.login(config.username, config.password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(config.host, config.port, timeout=15) as server:
                server.ehlo()
                if config.use_tls:
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                if config.username:
                    server.login(config.username, config.password)
                server.send_message(msg)
    except OSError as error:
        return MailResult(sent=False, detail=f"Could not send email: {error}")
    return MailResult(sent=True, detail=success_detail)


def send_invite_email(
    config: SmtpConfig,
    recipient: str,
    invite_url: str,
    *,
    invited_by: str = "",
    role: str = "member",
    expires_hours: int = 72,
) -> MailResult:
    """Send a plain-text invitation email if SMTP is configured."""
    if not config.configured:
        return MailResult(sent=False, detail="SMTP is not configured; copy and share the invite link manually.")

    sender = config.sender or config.username
    msg = EmailMessage()
    msg["Subject"] = "You have been invited to TexBang"
    msg["From"] = sender
    msg["To"] = recipient
    by_line = f" by {invited_by}" if invited_by else ""
    msg.set_content(
        f"Hello,\n\n"
        f"You have been invited{by_line} to join TexBang as a {role}.\n\n"
        f"Open this one-time registration link within {expires_hours} hours to create your account:\n"
        f"{invite_url}\n\n"
        f"This link is locked to {recipient} and expires after a single use.\n"
    )
    return _deliver_email(config, msg, f"Invitation email sent to {recipient}.")


def send_self_register_email(
    config: SmtpConfig,
    recipient: str,
    register_url: str,
    *,
    expires_hours: int = 24,
) -> MailResult:
    """Send a plain-text one-time self-registration link for a member account."""
    if not config.configured:
        return MailResult(sent=False, detail="SMTP is not configured on this server.")

    sender = config.sender or config.username
    msg = EmailMessage()
    msg["Subject"] = "TexBang 注册验证链接 / Complete your TexBang registration"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(
        f"您好，\n\n"
        f"有人正在使用邮箱 {recipient} 申请注册 TexBang 成员账号（非管理员）。\n"
        f"请在 {expires_hours} 小时内打开下方一次性注册链接，设置显示名称与密码以完成注册：\n"
        f"{register_url}\n\n"
        f"该链接仅限 {recipient} 使用一次；如果这不是您本人发起的操作，请直接忽略此邮件。\n\n"
        f"---\n\n"
        f"Hello,\n\n"
        f"A TexBang member account registration was requested for {recipient}.\n"
        f"Open this one-time link within {expires_hours} hours to set your display name and password:\n"
        f"{register_url}\n\n"
        f"This link is locked to {recipient} and expires after a single use. If you did not request this, you can safely ignore this email.\n"
    )
    return _deliver_email(config, msg, f"Registration link sent to {recipient}.")
