"""At-rest authenticated encryption for sensitive credentials stored in SQLite.

Encrypts user LLM API keys, lab LLM gateway keys, and SMTP passwords before
they touch `texbang.db`. The encryption key lives outside the database
(`TEXBANG_SECRET_KEY` env var or `texbang_state_dir() / ".secret.key"` with
0600 permissions) so online SQLite backups never leak plaintext third-party
credentials.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from pathlib import Path
from typing import Iterable

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger(__name__)

ENCRYPTED_PREFIX = "enc:v1:"
KEY_FILENAME = ".secret.key"


def _normalize_fernet_key(raw: str) -> bytes:
    """Accept a valid Fernet key directly or derive a 32-byte key from a passphrase."""
    cleaned = raw.strip().encode("utf-8")
    try:
        Fernet(cleaned)
        return cleaned
    except (ValueError, TypeError):
        digest = hashlib.sha256(cleaned).digest()
        return base64.urlsafe_b64encode(digest)


class SecretBox:
    """Symmetric authenticated secret encrypter backed by an external key."""

    def __init__(self, state_dir: Path, *, explicit_key: str | None = None) -> None:
        self.state_dir = Path(state_dir)
        self.key_path = self.state_dir / KEY_FILENAME
        self._fernet = Fernet(self._load_or_create_key(explicit_key))

    def _load_or_create_key(self, explicit_key: str | None) -> bytes:
        candidate = explicit_key if explicit_key is not None else os.environ.get("TEXBANG_SECRET_KEY", "")
        if candidate and candidate.strip():
            return _normalize_fernet_key(candidate)

        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.key_path.is_file():
            existing = self.key_path.read_text(encoding="utf-8").strip()
            if existing:
                return _normalize_fernet_key(existing)

        key = Fernet.generate_key()
        tmp = self.key_path.with_suffix(".key.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(tmp), flags, 0o600)
        try:
            os.write(fd, key + b"\n")
        finally:
            os.close(fd)
        os.replace(tmp, self.key_path)
        if os.name == "posix":
            try:
                os.chmod(self.key_path, 0o600)
            except OSError:
                pass
        return key

    def encrypt(self, plain: str) -> str:
        if not plain:
            return ""
        if plain.startswith(ENCRYPTED_PREFIX):
            return plain
        token = self._fernet.encrypt(plain.encode("utf-8")).decode("ascii")
        return f"{ENCRYPTED_PREFIX}{token}"

    def decrypt(self, stored: str) -> str:
        if not stored:
            return ""
        if not stored.startswith(ENCRYPTED_PREFIX):
            return stored
        token = stored[len(ENCRYPTED_PREFIX) :].encode("ascii")
        try:
            return self._fernet.decrypt(token).decode("utf-8")
        except InvalidToken:
            log.warning("Could not decrypt stored secret; check TEXBANG_SECRET_KEY or %s", self.key_path)
            return ""

    def encrypt_fields(self, data: dict, fields: Iterable[str]) -> dict:
        out = dict(data)
        for field in fields:
            val = out.get(field)
            if isinstance(val, str) and val:
                out[field] = self.encrypt(val)
        return out

    def decrypt_fields(self, data: dict, fields: Iterable[str]) -> dict:
        out = dict(data)
        for field in fields:
            val = out.get(field)
            if isinstance(val, str) and val:
                out[field] = self.decrypt(val)
        return out
