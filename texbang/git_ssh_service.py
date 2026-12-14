"""Domain service for inbound isolated Git-over-SSH authentication and ACL checks.

Lives strictly in the `texbang` domain layer (no imports from `server/`).
Manages user-uploaded client SSH public keys, constant-time public key lookup,
project ACL checks, and the persistent Ed25519 SSH host key.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from texbang.auth_service import AuthService
from texbang.db import Database
from texbang.models import (
    ClientSshPublicKeyRecord,
    Principal,
    ProjectRecord,
    User,
    role_allows,
)
from texbang.paths import ssh_dir
from texbang.project_service import ProjectService

_OPENSSH_VENDOR_SUFFIX = "@" + "openssh.com"

ALLOWED_KEY_TYPES: frozenset[str] = frozenset({
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519" + _OPENSSH_VENDOR_SUFFIX,
    "sk-ecdsa-sha2-nistp256" + _OPENSSH_VENDOR_SUFFIX,
    "ssh-rsa",
})

MIN_RSA_BITS = 2048
MAX_PUBLIC_KEY_LENGTH = 8192
MAX_KEYS_PER_USER = 32
TOUCH_INTERVAL = 60.0


class GitSshError(ValueError):
    """Domain validation or authorization error for Git-over-SSH with HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ParsedPublicKey:
    key_type: str
    key_blob: bytes
    key_blob_b64: str
    public_key: str
    fingerprint: str


def compute_ssh_fingerprint(key_blob: bytes) -> str:
    """Return the standard OpenSSH SHA256 fingerprint for a wire-format public key blob."""
    digest = hashlib.sha256(key_blob).digest()
    encoded = base64.b64encode(digest).decode("ascii").rstrip("=")
    return f"SHA256:{encoded}"


def parse_ssh_public_key(raw: str) -> ParsedPublicKey:
    """Validate and normalize an OpenSSH public key line.

    Rejects private keys, multi-line pastes, unknown algorithms, and RSA keys
    smaller than 2048 bits.
    """
    text = (raw or "").strip()
    if not text:
        raise GitSshError("Paste an OpenSSH public key (for example ~/.ssh/id_ed25519.pub).", status=400)
    if "PRIVATE KEY" in text.upper():
        raise GitSshError(
            "That looks like a private key. Paste only the public key (.pub file), never your private key.",
            status=400,
        )
    if len(text) > MAX_PUBLIC_KEY_LENGTH:
        raise GitSshError("SSH public key is too long.", status=400)
    if "\n" in text or "\r" in text:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) != 1:
            raise GitSshError("Paste a single OpenSSH public key on one line.", status=400)
        text = lines[0]

    parts = text.split()
    if len(parts) < 2:
        raise GitSshError(
            "Invalid SSH public key format. Expected '<type> <base64-key> [comment]'.",
            status=400,
        )

    key_type, raw_b64 = parts[0], parts[1]
    if key_type not in ALLOWED_KEY_TYPES:
        raise GitSshError(
            f"Unsupported SSH key type '{key_type}'. Use Ed25519, ECDSA, or RSA (>= 2048-bit).",
            status=400,
        )

    try:
        key_blob = base64.b64decode(raw_b64.encode("ascii"), validate=True)
    except Exception as exc:
        raise GitSshError("Invalid base64 data in SSH public key.", status=400) from exc
    if not key_blob:
        raise GitSshError("Empty SSH public key data.", status=400)

    canonical_line = f"{key_type} {base64.b64encode(key_blob).decode('ascii')}"
    try:
        loaded = serialization.load_ssh_public_key(canonical_line.encode("ascii"))
    except Exception as exc:
        raise GitSshError("Could not parse SSH public key. Check that the entire .pub line was copied.", status=400) from exc

    if isinstance(loaded, rsa.RSAPublicKey) and loaded.key_size < MIN_RSA_BITS:
        raise GitSshError(
            f"RSA keys must be at least {MIN_RSA_BITS} bits (got {loaded.key_size} bits). Prefer Ed25519.",
            status=400,
        )

    blob_b64 = base64.b64encode(key_blob).decode("ascii")
    fingerprint = compute_ssh_fingerprint(key_blob)
    comment = " ".join(parts[2:]).strip()[:120] if len(parts) > 2 else ""
    normalized = f"{key_type} {blob_b64} {comment}".strip() if comment else f"{key_type} {blob_b64}"
    return ParsedPublicKey(
        key_type=key_type,
        key_blob=key_blob,
        key_blob_b64=blob_b64,
        public_key=normalized,
        fingerprint=fingerprint,
    )


def _row_to_client_key(row: sqlite3.Row) -> ClientSshPublicKeyRecord:
    return ClientSshPublicKeyRecord(
        id=row["id"],
        owner_user_id=row["owner_user_id"],
        name=row["name"],
        key_type=row["key_type"],
        public_key=row["public_key"],
        key_blob_b64=row["key_blob_b64"],
        fingerprint=row["fingerprint"],
        created_at=float(row["created_at"]),
        last_used_at=float(row["last_used_at"]) if row["last_used_at"] is not None else None,
    )


class GitSshService:
    """Manages per-user client SSH public keys, Git-SSH ACL checks, and server host key."""

    def __init__(
        self,
        db: Database,
        auth: AuthService,
        projects: ProjectService,
        state_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.auth = auth
        self.projects = projects
        self._state_dir = state_dir

    def _ssh_root(self) -> Path:
        if self._state_dir is not None:
            path = self._state_dir / "ssh"
            path.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                try:
                    os.chmod(path, 0o700)
                except OSError:
                    pass
            return path
        return ssh_dir()

    # --- Server Ed25519 host key ------------------------------------------

    def host_key_path(self) -> Path:
        return self._ssh_root() / "server_host_ed25519_key"

    def ensure_server_host_key(self) -> tuple[Path, str]:
        """Load or generate a persistent Ed25519 SSH host key and return `(path, sha256_fingerprint)`."""
        key_path = self.host_key_path()
        if not key_path.is_file():
            private_key = ed25519.Ed25519PrivateKey.generate()
            pem = private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.OpenSSH,
                encryption_algorithm=serialization.NoEncryption(),
            )
            tmp = key_path.with_name(f".{key_path.name}.{secrets.token_hex(6)}.tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(tmp, flags, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(pem)
                if os.name == "posix":
                    os.chmod(tmp, 0o600)
                os.replace(tmp, key_path)
            except BaseException:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            if os.name == "posix":
                os.chmod(key_path, 0o600)
        else:
            pem = key_path.read_bytes()
            private_key = serialization.load_ssh_private_key(pem, password=None)

        pub_openssh = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        ).decode("ascii")
        parsed = parse_ssh_public_key(pub_openssh)
        return key_path, parsed.fingerprint

    def server_host_key_fingerprint(self) -> str:
        """Return the server Ed25519 host key fingerprint if initialized (or initialize on demand)."""
        _, fingerprint = self.ensure_server_host_key()
        return fingerprint

    # --- Client SSH public keys -------------------------------------------

    def add_client_key(
        self,
        owner_user_id: str,
        name: str,
        raw_public_key: str,
    ) -> ClientSshPublicKeyRecord:
        clean_name = " ".join((name or "").strip().split())
        if not clean_name or len(clean_name) > 64:
            raise GitSshError("Enter a device or key name between 1 and 64 characters.", status=400)
        parsed = parse_ssh_public_key(raw_public_key)
        key_id = f"csk_{secrets.token_hex(8)}"
        now = time.time()
        with self.db.transaction() as conn:
            count_row = conn.execute(
                "SELECT COUNT(*) AS n FROM user_ssh_public_keys WHERE owner_user_id = ?",
                (owner_user_id,),
            ).fetchone()
            if count_row and int(count_row["n"]) >= MAX_KEYS_PER_USER:
                raise GitSshError(
                    f"You can register at most {MAX_KEYS_PER_USER} client SSH keys.",
                    status=400,
                )
            dup = conn.execute(
                "SELECT owner_user_id FROM user_ssh_public_keys WHERE key_blob_b64 = ?",
                (parsed.key_blob_b64,),
            ).fetchone()
            if dup is not None:
                if dup["owner_user_id"] == owner_user_id:
                    raise GitSshError("This SSH public key is already registered on your account.", status=409)
                raise GitSshError("This SSH public key is already in use by another account.", status=409)
            conn.execute(
                """
                INSERT INTO user_ssh_public_keys
                    (id, owner_user_id, name, key_type, public_key, key_blob_b64, fingerprint, created_at, last_used_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    key_id,
                    owner_user_id,
                    clean_name,
                    parsed.key_type,
                    parsed.public_key,
                    parsed.key_blob_b64,
                    parsed.fingerprint,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM user_ssh_public_keys WHERE id = ?", (key_id,)).fetchone()
        return _row_to_client_key(row)

    def list_client_keys(self, owner_user_id: str) -> list[ClientSshPublicKeyRecord]:
        rows = self.db.query_all(
            "SELECT * FROM user_ssh_public_keys WHERE owner_user_id = ? ORDER BY created_at DESC",
            (owner_user_id,),
        )
        return [_row_to_client_key(r) for r in rows]

    def delete_client_key(self, owner_user_id: str, key_id: str) -> None:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM user_ssh_public_keys WHERE id = ? AND owner_user_id = ?",
                (key_id, owner_user_id),
            )
            if cur.rowcount == 0:
                raise GitSshError("Client SSH public key not found.", status=404)

    # --- Inbound SSH authentication & project ACL -------------------------

    def authenticate_key_blob(
        self,
        key_blob: bytes,
        *,
        touch: bool = True,
    ) -> tuple[User, ClientSshPublicKeyRecord] | None:
        """Resolve an active TexBang user from a raw wire-format SSH public key blob."""
        if not key_blob:
            return None
        candidate_b64 = base64.b64encode(key_blob).decode("ascii")
        row = self.db.query_one(
            "SELECT * FROM user_ssh_public_keys WHERE key_blob_b64 = ?",
            (candidate_b64,),
        )
        if row is None:
            return None
        stored_b64 = str(row["key_blob_b64"])
        if not secrets.compare_digest(stored_b64, candidate_b64):
            return None
        user = self.auth.get_user(str(row["owner_user_id"]))
        if user is None or user.status != "active":
            return None
        record = _row_to_client_key(row)
        if touch:
            self.touch_client_key(record.id, last_used_at=record.last_used_at)
        return user, record

    def touch_client_key(self, key_id: str, *, last_used_at: float | None = None) -> None:
        """Record recent authenticated use of a client SSH public key."""
        now = time.time()
        if last_used_at is None or (now - last_used_at) >= TOUCH_INTERVAL:
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE user_ssh_public_keys SET last_used_at = ? WHERE id = ?",
                    (now, key_id),
                )

    @staticmethod
    def principal_for_user(user: User) -> Principal:
        return Principal(
            kind="user",
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
        )

    def authorize_project_access(
        self,
        user: User,
        project_id: str,
        *,
        write: bool,
    ) -> tuple[ProjectRecord, bool]:
        """Verify Git-SSH access and return `(project, can_mutate)` in one role lookup."""
        if user.status != "active":
            raise GitSshError("Your TexBang account is disabled.", status=403)
        project = self.projects.get_project(project_id)
        role = None if user.role == "admin" else self.projects.role_for(project_id, user.id)
        # Check membership before revealing project state or source_kind so
        # non-members cannot probe archived/trashed/SSH-bound project IDs.
        if project is None or (user.role != "admin" and role is None):
            raise GitSshError(
                f"Project '{project_id}' was not found or access denied. "
                "Create the project in TexBang web UI first.",
                status=404,
            )
        if project.state != "active":
            raise GitSshError(
                f"Project '{project_id}' is {project.state}. Restore it in TexBang before pushing or pulling.",
                status=403,
            )
        if write and project.source_kind == "ssh":
            raise GitSshError(
                "Git push is not supported for projects already bound to remote SSH folder sync.",
                status=409,
            )
        if user.role == "admin":
            return project, True
        required = "editor" if write else "viewer"
        if not role_allows(role, required):
            raise GitSshError(
                f"Permission denied: pushing requires editor or owner access (your role is {role}).",
                status=403,
            )
        return project, role_allows(role, "editor")

    def authorize_project(
        self,
        user: User,
        project_id: str,
        *,
        write: bool,
    ) -> ProjectRecord:
        """Verify that `user` may read or write an existing active project over Git-SSH."""
        project, _ = self.authorize_project_access(user, project_id, write=write)
        return project
