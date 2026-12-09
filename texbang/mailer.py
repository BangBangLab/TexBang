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
        return cls(
            host=str(data.get("host") or "").strip(),
            port=int(data.get("port") or 587),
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
    return MailResult(sent=True, detail=f"Invitation email sent to {recipient}.")
