"""Multi-user authentication, email-bound invite registration, and session management."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from typing import Iterable

from nexttex import auth as crypto_auth
from texbang.crypto import SecretBox
from texbang.db import Database
from texbang.mailer import SmtpConfig
from texbang.models import (
    Invite,
    Principal,
    SessionRecord,
    User,
    UserRole,
    UserStatus,
    VALID_USER_ROLES,
    VALID_USER_STATUSES,
)

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
SESSION_TTL_SECONDS = crypto_auth.SESSION_TTL_SECONDS
MAX_SESSIONS_PER_USER = 32
TOUCH_INTERVAL_SECONDS = 60 * 60
DEFAULT_INVITE_TTL_HOURS = 72
SELF_REGISTER_TTL_HOURS = 24
MAX_INVITE_TTL_HOURS = 24 * 30
MIN_PASSWORD_LEN = 8
SELF_REGISTER_IP_WINDOW_SECONDS = 900.0
SELF_REGISTER_IP_MAX_REQUESTS = 10
SELF_REGISTER_EMAIL_COOLDOWN_SECONDS = 60.0


def parse_bool_flag(raw: str | None) -> bool:
    """Parse a deployment-time boolean environment flag."""
    return (raw or "").strip().lower() in ("1", "true", "yes", "on")


class AuthError(ValueError):
    """Domain error with an HTTP status code."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def normalize_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    if not email or len(email) > 254 or not EMAIL_RE.match(email):
        raise AuthError("Enter a valid email address.", status=400)
    return email


def clean_display_name(raw: str) -> str:
    name = " ".join((raw or "").strip().split())
    if not name:
        raise AuthError("Enter a display name.", status=400)
    if len(name) > 60:
        raise AuthError("Display name must be 60 characters or fewer.", status=400)
    return name


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        raise AuthError(f"Use at least {MIN_PASSWORD_LEN} characters for the password.", status=400)
    if len(password) > 256:
        raise AuthError("Password is too long.", status=400)


class RateLimiter:
    """Thread-safe exponential backoff keyed by (client IP, account bucket)."""

    def __init__(self, max_delay: float = 8.0, reset_after: float = 900.0) -> None:
        self._lock = threading.Lock()
        self._failures: dict[str, tuple[int, float]] = {}
        self.max_delay = max_delay
        self.reset_after = reset_after

    def note_failure(self, key: str) -> float:
        now = time.monotonic()
        with self._lock:
            count, last = self._failures.get(key, (0, 0.0))
            if now - last > self.reset_after:
                count = 0
            count += 1
            self._failures[key] = (count, now)
            if len(self._failures) > 4096:
                cutoff = now - self.reset_after
                self._failures = {k: v for k, v in self._failures.items() if v[1] >= cutoff}
            if count <= 1:
                return 0.0
            return min(self.max_delay, 0.25 * (2 ** (count - 2)))

    def note_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def failure_count(self, key: str) -> int:
        with self._lock:
            count, last = self._failures.get(key, (0, 0.0))
            if count and time.monotonic() - last > self.reset_after:
                return 0
            return count

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()


class SignupThrottle:
    """Thread-safe per-IP sliding window and per-email cooldown for self-registration."""

    def __init__(
        self,
        *,
        ip_window: float = SELF_REGISTER_IP_WINDOW_SECONDS,
        ip_limit: int = SELF_REGISTER_IP_MAX_REQUESTS,
        email_cooldown: float = SELF_REGISTER_EMAIL_COOLDOWN_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._ip_hits: dict[str, list[float]] = {}
        self._email_last: dict[str, float] = {}
        self.ip_window = ip_window
        self.ip_limit = ip_limit
        self.email_cooldown = email_cooldown

    def check_and_record(self, ip: str, email: str) -> None:
        """Raise AuthError(429) if the caller exceeded self-registration rate limits."""
        now = time.monotonic()
        with self._lock:
            hits = [ts for ts in self._ip_hits.get(ip, []) if now - ts < self.ip_window]
            if len(hits) >= self.ip_limit:
                self._ip_hits[ip] = hits
                raise AuthError("Too many registration requests. Please try again later.", status=429)
            last_email = self._email_last.get(email, 0.0)
            if last_email and (now - last_email) < self.email_cooldown:
                raise AuthError(
                    "A registration link was recently requested for this email. Please wait a minute and check your inbox.",
                    status=429,
                )
            hits.append(now)
            self._ip_hits[ip] = hits
            self._email_last[email] = now
            if len(self._ip_hits) > 4096:
                self._ip_hits = {
                    k: [t for t in v if now - t < self.ip_window]
                    for k, v in self._ip_hits.items()
                }
                self._ip_hits = {k: v for k, v in self._ip_hits.items() if v}
            if len(self._email_last) > 4096:
                self._email_last = {
                    k: ts for k, ts in self._email_last.items() if now - ts < self.email_cooldown
                }

    def clear(self) -> None:
        with self._lock:
            self._ip_hits.clear()
            self._email_last.clear()


def parse_trusted_proxies(raw: str | Iterable[str] | None = None) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parse CIDR / IP entries of proxies whose X-Forwarded-For headers may be trusted."""
    if raw is None:
        raw = os.environ.get("TEXBANG_TRUSTED_PROXIES", "127.0.0.1,::1")
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        try:
            nets.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return nets


def resolve_client_ip(
    socket_host: str,
    forwarded_for: str = "",
    trusted_proxies: list[ipaddress.IPv4Network | ipaddress.IPv6Network] | None = None,
) -> str:
    """Resolve the true client IP, honoring X-Forwarded-For only from trusted proxies."""
    peer = (socket_host or "").strip() or "unknown"
    if not forwarded_for:
        return peer
    nets = trusted_proxies if trusted_proxies is not None else parse_trusted_proxies()
    if not nets or not _is_trusted(peer, nets):
        return peer
    chain = [part.strip() for part in forwarded_for.split(",") if part.strip()]
    if not chain:
        return peer
    # Walk from right to left; the rightmost non-trusted entry is the direct client of the proxy.
    for candidate in reversed(chain):
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if not _is_trusted(candidate, nets):
            return candidate
    return chain[0]


def _is_trusted(address: str, nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in nets)


def _row_to_user(row: sqlite3.Row) -> User:
    return User(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        role=row["role"],
        status=row["status"],
        created_at=float(row["created_at"]),
        last_login_at=float(row["last_login_at"]) if row["last_login_at"] is not None else None,
        password_hash=row["password_hash"],
        password_salt=row["password_salt"],
        llm_config_json=row["llm_config_json"] or "",
    )


def _row_to_invite(row: sqlite3.Row) -> Invite:
    return Invite(
        id=row["id"],
        email=row["email"],
        role=row["role"],
        created_by=row["created_by"],
        created_at=float(row["created_at"]),
        expires_at=float(row["expires_at"]),
        used_at=float(row["used_at"]) if row["used_at"] is not None else None,
        used_by=row["used_by"],
        revoked_at=float(row["revoked_at"]) if row["revoked_at"] is not None else None,
    )


def _row_to_session(row: sqlite3.Row) -> SessionRecord:
    return SessionRecord(
        id=row["id"],
        user_id=row["user_id"],
        label=row["label"],
        created_at=float(row["created_at"]),
        last_seen_at=float(row["last_seen_at"]),
        expires_at=float(row["expires_at"]),
        revoked_at=float(row["revoked_at"]) if row["revoked_at"] is not None else None,
    )


_LAB_SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "smtp": ("password",),
    "llm_gateway": ("apiKey",),
}


class AuthService:
    """User directory, invite registration, password login, and session management."""

    def __init__(self, db: Database, secrets_box: SecretBox | None = None) -> None:
        self.db = db
        self.secrets = secrets_box or SecretBox(db.path.parent)
        self.limiter = RateLimiter()
        self.signup_throttle = SignupThrottle()

    # --- Lab mode & bootstrap ---------------------------------------------

    def bootstrap_token_path(self) -> Path:
        return self.db.path.parent / "bootstrap.token"

    def ensure_bootstrap_token(self) -> str | None:
        """Return the one-time setup token while no users exist, or None once initialized."""
        path = self.bootstrap_token_path()
        if self.has_users():
            path.unlink(missing_ok=True)
            return None
        env_tok = os.environ.get("TEXBANG_BOOTSTRAP_TOKEN", "").strip()
        if env_tok:
            return env_tok
        if path.is_file():
            existing = path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        token = secrets.token_urlsafe(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".token.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (token + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
        if os.name == "posix":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return token

    def verify_bootstrap_token(self, supplied: str) -> bool:
        """Validate a one-time setup token before the first administrator is created."""
        if self.has_users() or not supplied:
            return False
        expected = self.ensure_bootstrap_token()
        if not expected:
            return False
        return crypto_auth.same_secret(supplied.strip(), expected)

    def has_users(self) -> bool:
        row = self.db.query_one("SELECT 1 FROM users LIMIT 1")
        return row is not None

    def count_active_admins(self) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND status = 'active'"
        )
        return int(row["n"]) if row else 0

    def bootstrap_admin(self, email: str, display_name: str, password: str) -> User:
        """Create the very first administrator account when no users exist yet."""
        clean_email = normalize_email(email)
        clean_name = clean_display_name(display_name)
        validate_password(password)
        pw_hash, pw_salt = crypto_auth.hash_password(password)
        now = time.time()
        user_id = f"usr_{secrets.token_hex(8)}"
        with self.db.transaction() as conn:
            existing = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            if existing is not None:
                raise AuthError("An administrator already exists on this server.", status=409)
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, password_hash, password_salt, role, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'admin', 'active', ?)
                """,
                (user_id, clean_email, clean_name, pw_hash, pw_salt, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        self.bootstrap_token_path().unlink(missing_ok=True)
        return _row_to_user(row)

    def create_user(
        self,
        email: str,
        display_name: str,
        password: str,
        *,
        role: UserRole = "member",
    ) -> User:
        """Directly create a user (used by CLI / admin tools / tests)."""
        if role not in VALID_USER_ROLES:
            raise AuthError("Role must be 'admin' or 'member'.", status=400)
        clean_email = normalize_email(email)
        clean_name = clean_display_name(display_name)
        validate_password(password)
        pw_hash, pw_salt = crypto_auth.hash_password(password)
        now = time.time()
        user_id = f"usr_{secrets.token_hex(8)}"
        with self.db.transaction() as conn:
            dup = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
            if dup is not None:
                raise AuthError("A user with this email already exists.", status=409)
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, password_hash, password_salt, role, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (user_id, clean_email, clean_name, pw_hash, pw_salt, role, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        self.bootstrap_token_path().unlink(missing_ok=True)
        return _row_to_user(row)

    # --- Email-bound single-use invites -----------------------------------

    def create_invite(
        self,
        email: str,
        *,
        role: UserRole = "member",
        created_by: str | None = None,
        ttl_hours: int = DEFAULT_INVITE_TTL_HOURS,
    ) -> tuple[str, Invite]:
        """Issue a single-use invite token locked to `email`."""
        if role not in VALID_USER_ROLES:
            raise AuthError("Role must be 'admin' or 'member'.", status=400)
        clean_email = normalize_email(email)
        if not isinstance(ttl_hours, int) or ttl_hours < 1 or ttl_hours > MAX_INVITE_TTL_HOURS:
            raise AuthError(f"Invite expiry must be between 1 and {MAX_INVITE_TTL_HOURS} hours.", status=400)

        raw_token = f"tb_inv_{secrets.token_urlsafe(32)}"
        token_hash = crypto_auth.token_fingerprint(raw_token)
        invite_id = f"inv_{secrets.token_hex(8)}"
        now = time.time()
        expires_at = now + ttl_hours * 3600

        with self.db.transaction() as conn:
            dup = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
            if dup is not None:
                raise AuthError("This email already belongs to a registered member.", status=409)
            creator = created_by if created_by and conn.execute(
                "SELECT 1 FROM users WHERE id = ?", (created_by,)
            ).fetchone() else None
            # Revoke any earlier pending invites for the same email so only the latest link is active.
            conn.execute(
                """
                UPDATE invites SET revoked_at = ?
                WHERE email = ? AND used_at IS NULL AND revoked_at IS NULL
                """,
                (now, clean_email),
            )
            conn.execute(
                """
                INSERT INTO invites (id, token_hash, email, role, created_by, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (invite_id, token_hash, clean_email, role, creator, now, expires_at),
            )
            row = conn.execute("SELECT * FROM invites WHERE id = ?", (invite_id,)).fetchone()
        return raw_token, _row_to_invite(row)

    def create_self_register_invite(
        self,
        email: str,
        *,
        ttl_hours: int = SELF_REGISTER_TTL_HOURS,
    ) -> tuple[str, Invite] | None:
        """Issue a non-admin (`member`) single-use registration invite for open self-registration.

        Returns `None` (without revoking anything) if an administrator has
        already issued a pending invite for this email, preventing anonymous
        self-registration probes from revoking or downgrading admin invites.
        """
        if not self.has_users():
            raise AuthError(
                "No administrator account exists yet. Initialize the first administrator before self-registration.",
                status=403,
            )
        clean_email = normalize_email(email)
        now = time.time()
        pending_admin = self.db.query_one(
            """
            SELECT id FROM invites
            WHERE email = ? AND created_by IS NOT NULL
              AND used_at IS NULL AND revoked_at IS NULL AND expires_at > ?
            LIMIT 1
            """,
            (clean_email, now),
        )
        if pending_admin is not None:
            return None
        return self.create_invite(
            clean_email,
            role="member",
            created_by=None,
            ttl_hours=ttl_hours,
        )

    def preview_invite(self, raw_token: str) -> Invite:
        """Validate an invite token without consuming it."""
        if not raw_token or len(raw_token) > 200:
            raise AuthError("Invalid or missing invitation link.", status=404)
        token_hash = crypto_auth.token_fingerprint(raw_token)
        row = self.db.query_one("SELECT * FROM invites WHERE token_hash = ?", (token_hash,))
        if row is None:
            raise AuthError("This invitation link is invalid.", status=404)
        invite = _row_to_invite(row)
        status = invite.status_at(time.time())
        if status == "used":
            raise AuthError("This invitation link has already been used.", status=410)
        if status == "revoked":
            raise AuthError("This invitation link was revoked by an administrator.", status=410)
        if status == "expired":
            raise AuthError("This invitation link has expired. Ask an administrator for a new one.", status=410)
        return invite

    def register_with_invite(
        self,
        raw_token: str,
        display_name: str,
        password: str,
    ) -> User:
        """Consume a valid single-use invite and create the invited user atomically."""
        clean_name = clean_display_name(display_name)
        validate_password(password)
        if not raw_token or len(raw_token) > 200:
            raise AuthError("Invalid or missing invitation link.", status=404)
        token_hash = crypto_auth.token_fingerprint(raw_token)
        pw_hash, pw_salt = crypto_auth.hash_password(password)
        now = time.time()
        user_id = f"usr_{secrets.token_hex(8)}"

        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM invites WHERE token_hash = ?", (token_hash,)).fetchone()
            if row is None:
                raise AuthError("This invitation link is invalid.", status=404)
            invite = _row_to_invite(row)
            status = invite.status_at(now)
            if status == "used":
                raise AuthError("This invitation link has already been used.", status=410)
            if status == "revoked":
                raise AuthError("This invitation link was revoked by an administrator.", status=410)
            if status == "expired":
                raise AuthError("This invitation link has expired.", status=410)
            if conn.execute("SELECT 1 FROM users WHERE email = ?", (invite.email,)).fetchone():
                raise AuthError("This email is already registered.", status=409)

            conn.execute(
                """
                INSERT INTO users (id, email, display_name, password_hash, password_salt, role, status, created_at, last_login_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (user_id, invite.email, clean_name, pw_hash, pw_salt, invite.role, now, now),
            )
            conn.execute(
                "UPDATE invites SET used_at = ?, used_by = ? WHERE id = ?",
                (now, user_id, invite.id),
            )
            user_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(user_row)

    def list_invites(self, limit: int = 100) -> list[Invite]:
        rows = self.db.query_all(
            "SELECT * FROM invites ORDER BY created_at DESC LIMIT ?",
            (max(1, min(limit, 500)),),
        )
        return [_row_to_invite(r) for r in rows]

    def revoke_invite(self, invite_id: str) -> Invite:
        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM invites WHERE id = ?", (invite_id,)).fetchone()
            if row is None:
                raise AuthError("Invitation not found.", status=404)
            invite = _row_to_invite(row)
            if invite.used_at is not None:
                raise AuthError("Used invitations cannot be revoked.", status=409)
            if invite.revoked_at is None:
                conn.execute("UPDATE invites SET revoked_at = ? WHERE id = ?", (now, invite_id))
                row = conn.execute("SELECT * FROM invites WHERE id = ?", (invite_id,)).fetchone()
        return _row_to_invite(row)

    # --- Login & sessions -------------------------------------------------

    def authenticate_user(self, email: str, password: str) -> User | None:
        """Verify email + password for an active user. Call off the event loop (scrypt)."""
        try:
            clean_email = normalize_email(email)
        except AuthError:
            return None
        row = self.db.query_one("SELECT * FROM users WHERE email = ?", (clean_email,))
        if row is None:
            return None
        user = _row_to_user(row)
        if user.status != "active":
            return None
        if not crypto_auth.verify_password(password, user.password_hash, user.password_salt):
            return None
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, user.id))
            updated = conn.execute("SELECT * FROM users WHERE id = ?", (user.id,)).fetchone()
        return _row_to_user(updated)

    def issue_session(self, user_id: str, label: str = "") -> tuple[str, SessionRecord]:
        raw_token = f"tb_ses_{secrets.token_urlsafe(32)}"
        token_hash = crypto_auth.token_fingerprint(raw_token)
        session_id = f"ses_{secrets.token_hex(8)}"
        now = time.time()
        expires_at = now + SESSION_TTL_SECONDS
        clean_label = (label or "")[:80]

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions (id, token_hash, user_id, label, created_at, last_seen_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, token_hash, user_id, clean_label, now, now, expires_at),
            )
            # Prune expired and excess sessions for this user.
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND (expires_at <= ? OR revoked_at IS NOT NULL)",
                (user_id, now),
            )
            excess = conn.execute(
                """
                SELECT id FROM sessions
                WHERE user_id = ? AND revoked_at IS NULL
                ORDER BY last_seen_at DESC
                LIMIT -1 OFFSET ?
                """,
                (user_id, MAX_SESSIONS_PER_USER),
            ).fetchall()
            if excess:
                conn.executemany("DELETE FROM sessions WHERE id = ?", [(r["id"],) for r in excess])
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return raw_token, _row_to_session(row)

    def resolve_session(self, raw_token: str) -> tuple[User, SessionRecord] | None:
        if not raw_token:
            return None
        token_hash = crypto_auth.token_fingerprint(raw_token)
        now = time.time()
        row = self.db.query_one(
            """
            SELECT s.id AS s_id, s.user_id AS s_user_id, s.label AS s_label,
                   s.created_at AS s_created_at, s.last_seen_at AS s_last_seen_at,
                   s.expires_at AS s_expires_at, s.revoked_at AS s_revoked_at,
                   u.*
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        )
        if row is None:
            return None
        if row["s_revoked_at"] is not None or float(row["s_expires_at"]) <= now:
            return None
        user = _row_to_user(row)
        if user.status != "active":
            return None
        session = SessionRecord(
            id=row["s_id"],
            user_id=row["s_user_id"],
            label=row["s_label"],
            created_at=float(row["s_created_at"]),
            last_seen_at=float(row["s_last_seen_at"]),
            expires_at=float(row["s_expires_at"]),
            revoked_at=None,
        )
        if now - session.last_seen_at >= TOUCH_INTERVAL_SECONDS:
            with self.db.transaction() as conn:
                conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now, session.id))
            session = SessionRecord(
                id=session.id,
                user_id=session.user_id,
                label=session.label,
                created_at=session.created_at,
                last_seen_at=now,
                expires_at=session.expires_at,
                revoked_at=None,
            )
        return user, session

    def principal_from_session(self, raw_token: str) -> Principal | None:
        resolved = self.resolve_session(raw_token)
        if resolved is None:
            return None
        user, session = resolved
        return Principal(
            kind="user",
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            session_id=session.id,
        )

    def revoke_session_token(self, raw_token: str) -> None:
        if not raw_token:
            return
        token_hash = crypto_auth.token_fingerprint(raw_token)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (time.time(), token_hash),
            )

    def revoke_other_sessions(self, user_id: str, keep_session_id: str | None) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            if keep_session_id:
                conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND id != ? AND revoked_at IS NULL",
                    (now, user_id, keep_session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, user_id),
                )

    def list_user_sessions(self, user_id: str, current_session_id: str | None = None) -> list[dict]:
        now = time.time()
        rows = self.db.query_all(
            """
            SELECT * FROM sessions
            WHERE user_id = ? AND revoked_at IS NULL AND expires_at > ?
            ORDER BY last_seen_at DESC
            """,
            (user_id, now),
        )
        return [
            {
                "id": r["id"],
                "created": float(r["created_at"]),
                "lastSeen": float(r["last_seen_at"]),
                "label": r["label"] or "",
                "current": bool(current_session_id and r["id"] == current_session_id),
            }
            for r in rows
        ]

    # --- User profile & admin directory -----------------------------------

    def get_user(self, user_id: str) -> User | None:
        row = self.db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
        return _row_to_user(row) if row else None

    def get_user_by_email(self, email: str) -> User | None:
        try:
            clean_email = normalize_email(email)
        except AuthError:
            return None
        row = self.db.query_one("SELECT * FROM users WHERE email = ?", (clean_email,))
        return _row_to_user(row) if row else None

    def update_display_name(self, user_id: str, display_name: str) -> User:
        clean_name = clean_display_name(display_name)
        with self.db.transaction() as conn:
            conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (clean_name, user_id))
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise AuthError("User not found.", status=404)
        return _row_to_user(row)

    def change_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
        *,
        display_name: str | None = None,
    ) -> User:
        validate_password(new_password)
        user = self.get_user(user_id)
        if user is None:
            raise AuthError("User not found.", status=404)
        if not crypto_auth.verify_password(current_password, user.password_hash, user.password_salt):
            raise AuthError("That is not the current password.", status=403)
        pw_hash, pw_salt = crypto_auth.hash_password(new_password)
        new_name = clean_display_name(display_name) if display_name is not None else user.display_name
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, password_salt = ?, display_name = ? WHERE id = ?",
                (pw_hash, pw_salt, new_name, user_id),
            )
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        self.bootstrap_token_path().unlink(missing_ok=True)
        return _row_to_user(row)

    def list_users(self) -> list[User]:
        rows = self.db.query_all("SELECT * FROM users ORDER BY created_at ASC")
        return [_row_to_user(r) for r in rows]

    def search_active_members(self, query: str = "", limit: int = 50) -> list[dict]:
        q = (query or "").strip().lower()
        cap = max(1, min(limit, 100))
        if q:
            like = f"%{q}%"
            rows = self.db.query_all(
                """
                SELECT id, email, display_name, role
                FROM users
                WHERE status = 'active'
                  AND (lower(email) LIKE ? OR lower(display_name) LIKE ?)
                ORDER BY display_name ASC, email ASC
                LIMIT ?
                """,
                (like, like, cap),
            )
        else:
            rows = self.db.query_all(
                """
                SELECT id, email, display_name, role
                FROM users
                WHERE status = 'active'
                ORDER BY display_name ASC, email ASC
                LIMIT ?
                """,
                (cap,),
            )
        return [
            {
                "id": r["id"],
                "email": r["email"],
                "displayName": r["display_name"],
                "role": r["role"],
            }
            for r in rows
        ]

    def update_user_by_admin(
        self,
        target_user_id: str,
        *,
        role: UserRole | None = None,
        status: UserStatus | None = None,
        display_name: str | None = None,
    ) -> User:
        if role is not None and role not in VALID_USER_ROLES:
            raise AuthError("Role must be 'admin' or 'member'.", status=400)
        if status is not None and status not in VALID_USER_STATUSES:
            raise AuthError("Status must be 'active' or 'disabled'.", status=400)
        clean_name = clean_display_name(display_name) if display_name is not None else None

        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
            if row is None:
                raise AuthError("User not found.", status=404)
            current = _row_to_user(row)
            next_role = role if role is not None else current.role
            next_status = status if status is not None else current.status
            next_name = clean_name if clean_name is not None else current.display_name

            # Never allow removing or disabling the last active administrator.
            was_active_admin = current.role == "admin" and current.status == "active"
            remains_active_admin = next_role == "admin" and next_status == "active"
            if was_active_admin and not remains_active_admin:
                admin_count = conn.execute(
                    "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND status = 'active'"
                ).fetchone()["n"]
                if int(admin_count) <= 1:
                    raise AuthError("Cannot demote or disable the last active administrator.", status=409)

            conn.execute(
                "UPDATE users SET role = ?, status = ?, display_name = ? WHERE id = ?",
                (next_role, next_status, next_name, target_user_id),
            )
            if next_status == "disabled":
                conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, target_user_id),
                )
            updated = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        return _row_to_user(updated)

    # --- Lab global settings helpers (SMTP, sandbox, LLM gateway) ---------

    def get_lab_setting(self, key: str, default: dict | None = None) -> dict:
        row = self.db.query_one("SELECT value_json FROM lab_settings WHERE key = ?", (key,))
        if row is None:
            return dict(default) if default is not None else {}
        try:
            parsed = json.loads(row["value_json"])
            if not isinstance(parsed, dict):
                return {}
            secret_fields = _LAB_SECRET_FIELDS.get(key)
            return self.secrets.decrypt_fields(parsed, secret_fields) if secret_fields else parsed
        except ValueError:
            return {}

    def set_lab_setting(self, key: str, value: dict) -> dict:
        now = time.time()
        secret_fields = _LAB_SECRET_FIELDS.get(key)
        to_store = self.secrets.encrypt_fields(value, secret_fields) if secret_fields else value
        encoded = json.dumps(to_store, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO lab_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, encoded, now),
            )
        return value

    def smtp_config(self) -> SmtpConfig:
        stored = self.get_lab_setting("smtp")
        if stored and stored.get("host"):
            return SmtpConfig.from_dict(stored)
        return SmtpConfig.from_env()

    # --- User personal preferences & LLM override -------------------------

    def get_preference(self, user_id: str, scope: str, key: str, default=None):
        row = self.db.query_one(
            "SELECT value_json FROM user_preferences WHERE user_id = ? AND scope = ? AND key = ?",
            (user_id, scope, key),
        )
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except ValueError:
            return default

    def set_preference(self, user_id: str, scope: str, key: str, value) -> None:
        now = time.time()
        encoded = json.dumps(value, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO user_preferences (user_id, scope, key, value_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, scope, key)
                DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (user_id, scope, key, encoded, now),
            )

    def _transform_llm_secrets(self, config: dict, *, encrypt: bool) -> dict:
        fn = self.secrets.encrypt_fields if encrypt else self.secrets.decrypt_fields
        out = fn(config, ("apiKey",))
        providers = out.get("providers")
        if isinstance(providers, dict):
            next_providers: dict = {}
            for pid, entry in providers.items():
                if isinstance(entry, dict):
                    next_providers[pid] = fn(entry, ("apiKey",))
                else:
                    next_providers[pid] = entry
            out["providers"] = next_providers
        return out

    def get_user_llm_config(self, user_id: str) -> dict:
        row = self.db.query_one("SELECT llm_config_json FROM users WHERE id = ?", (user_id,))
        if row is None or not row["llm_config_json"]:
            return {}
        try:
            data = json.loads(row["llm_config_json"])
            if not isinstance(data, dict):
                return {}
            return self._transform_llm_secrets(data, encrypt=False)
        except ValueError:
            return {}

    def set_user_llm_config(self, user_id: str, config: dict) -> None:
        if config:
            stored = self._transform_llm_secrets(config, encrypt=True)
            encoded = json.dumps(stored, ensure_ascii=False)
        else:
            encoded = ""
        with self.db.transaction() as conn:
            conn.execute("UPDATE users SET llm_config_json = ? WHERE id = ?", (encoded, user_id))
