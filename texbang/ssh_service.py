"""Per-user and per-project isolated SSH keypairs, host configs, SFTP and remote execution.

Lab members never share the server OS account's `~/.ssh/config` or `SSH_AUTH_SOCK`.
Every connection uses `IdentitiesOnly=yes`, `-F /dev/null`, an isolated private key
owned by that user, and an isolated per-user `known_hosts` file.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import subprocess
import time

from server import ssh_client
from texbang.db import Database
from texbang.models import SshHostRecord, SshKeyRecord
from texbang.paths import ssh_keys_dir, ssh_known_hosts_dir

ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,253}$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
JUMP_RE = re.compile(r"^[A-Za-z0-9._@:,-]{0,256}$")
FINGERPRINT_RE = re.compile(r"^SHA256:[A-Za-z0-9+/=]{32,64}$")


class SshConfigError(ValueError):
    """Domain validation or runtime SSH error with HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ResolvedSshTarget:
    host_id: str
    owner_user_id: str
    alias: str
    hostname: str
    port: int
    username: str
    private_key_path: Path
    known_hosts_path: Path
    proxy_jump: str = ""
    host_key_fingerprint: str = ""


def _row_to_key(row: sqlite3.Row) -> SshKeyRecord:
    return SshKeyRecord(
        id=row["id"],
        owner_user_id=row["owner_user_id"],
        project_id=row["project_id"],
        name=row["name"],
        public_key=row["public_key"],
        private_key_path=row["private_key_path"],
        fingerprint=row["fingerprint"],
        created_at=float(row["created_at"]),
    )


def _row_to_host(row: sqlite3.Row) -> SshHostRecord:
    return SshHostRecord(
        id=row["id"],
        owner_user_id=row["owner_user_id"],
        alias=row["alias"],
        hostname=row["hostname"],
        port=int(row["port"]),
        username=row["username"],
        key_id=row["key_id"],
        proxy_jump=row["proxy_jump"] or "",
        host_key_fingerprint=row["host_key_fingerprint"] or "",
        created_at=float(row["created_at"]),
    )


def _isolated_ssh_env() -> dict[str, str]:
    """Strip SSH agent variables so OpenSSH cannot borrow the server account's keys."""
    env = os.environ.copy()
    for key in ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "SSH_ASKPASS"):
        env.pop(key, None)
    env["SSH_ASKPASS_REQUIRE"] = "never"
    return env


def build_isolated_ssh_argv(
    target: ResolvedSshTarget,
    *,
    strict_host_key: str = "yes",
    subsystem: str | None = None,
    remote_command: str | None = None,
) -> list[str]:
    """Construct an OpenSSH argv that reads zero files from the server's ~/.ssh."""
    argv = [
        "ssh",
        "-F", "/dev/null",
        "-T",
        "-p", str(target.port),
        "-i", str(target.private_key_path),
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "PreferredAuthentications=publickey",
        "-o", f"UserKnownHostsFile={target.known_hosts_path}",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", f"StrictHostKeyChecking={strict_host_key}",
        "-o", "VerifyHostKeyDNS=no",
        "-o", "UpdateHostKeys=no",
        "-o", "CheckHostIP=no",
        "-o", "ControlMaster=no",
        "-o", "ControlPath=none",
        "-o", "ControlPersist=no",
        "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "PermitLocalCommand=no",
        "-o", "AddKeysToAgent=no",
        "-o", "RequestTTY=no",
        "-o", "ConnectTimeout=8",
        "-o", "ServerAliveInterval=10",
        "-o", "ServerAliveCountMax=2",
    ]
    if target.proxy_jump:
        argv.extend(["-o", f"ProxyJump={target.proxy_jump}"])
    if subsystem:
        argv.extend(["-s"])
    argv.extend(["--", f"{target.username}@{target.hostname}"])
    if subsystem:
        argv.append(subsystem)
    elif remote_command is not None:
        argv.append(remote_command)
    return argv


def _known_hosts_entry_matches(target: ResolvedSshTarget) -> bool:
    """Check whether `target.known_hosts_path` already pins `target.host_key_fingerprint`."""
    if not target.known_hosts_path.is_file():
        return False
    host_token = target.hostname if target.port == 22 else f"[{target.hostname}]:{target.port}"
    try:
        proc = subprocess.run(
            ["ssh-keygen", "-lf", str(target.known_hosts_path), "-F", host_token],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == target.host_key_fingerprint:
            return True
    return False


def ensure_pinned_host_key(target: ResolvedSshTarget) -> None:
    """Verify remote SSH host key against `target.host_key_fingerprint` and pin it in isolated known_hosts."""
    if not target.host_key_fingerprint:
        return
    target.known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
    if not target.known_hosts_path.exists():
        target.known_hosts_path.touch(mode=0o600)
    if _known_hosts_entry_matches(target):
        return
    try:
        scan = subprocess.run(
            ["ssh-keyscan", "-T", "5", "-p", str(target.port), target.hostname],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
    except OSError as exc:
        raise ssh_client.SSHError(f"Cannot verify pinned SSH host key: {exc}") from exc
    if scan.returncode != 0 or not scan.stdout.strip():
        raise ssh_client.SSHError(
            f"Could not fetch host key from {target.hostname}:{target.port} to verify pinned fingerprint."
        )
    matched_line = ""
    for raw_line in scan.stdout.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        fp_proc = subprocess.run(
            ["ssh-keygen", "-lf", "-"],
            input=(line + "\n").encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
        )
        if fp_proc.returncode != 0:
            continue
        tokens = fp_proc.stdout.decode("utf-8", errors="replace").strip().split()
        if len(tokens) >= 2 and secrets.compare_digest(tokens[1], target.host_key_fingerprint):
            matched_line = line
            break
    if not matched_line:
        raise ssh_client.SSHError(
            f"SSH host key fingerprint mismatch for {target.hostname}:{target.port} "
            f"(expected {target.host_key_fingerprint})."
        )
    existing = target.known_hosts_path.read_text(encoding="utf-8") if target.known_hosts_path.exists() else ""
    sep = "" if (not existing or existing.endswith("\n")) else "\n"
    target.known_hosts_path.write_text(f"{existing}{sep}{matched_line}\n", encoding="utf-8")
    if os.name == "posix":
        try:
            os.chmod(target.known_hosts_path, 0o600)
        except OSError:
            pass


def connect_isolated_sftp(target: ResolvedSshTarget):
    """Open a Paramiko SFTPClient over an isolated OpenSSH subsystem channel."""
    from paramiko import SFTPClient, SSHException

    if not target.private_key_path.is_file():
        raise ssh_client.SSHError("The configured SSH private key is missing on the server.")
    target.known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
    if not target.known_hosts_path.exists():
        target.known_hosts_path.touch(mode=0o600)

    if target.host_key_fingerprint:
        ensure_pinned_host_key(target)
    strict = "yes" if target.host_key_fingerprint else "accept-new"
    argv = build_isolated_ssh_argv(target, strict_host_key=strict, subsystem="sftp")
    channel = ssh_client.Subsystem(argv, target.private_key_path.parent, _isolated_ssh_env())
    try:
        return SFTPClient(channel)
    except (OSError, EOFError, SSHException) as exc:
        channel.close()
        raise ssh_client.SSHError(channel.reason()) from exc


def run_remote_command(
    target: ResolvedSshTarget,
    cwd: str,
    command: str,
    *,
    timeout: int = 120,
) -> dict:
    """Run a non-interactive shell command on an isolated SSH target inside `cwd`."""
    if not target.private_key_path.is_file():
        return {"ok": False, "code": -1, "stdout": "", "stderr": "Missing SSH private key.", "durationMs": 0}
    target.known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
    if not target.known_hosts_path.exists():
        target.known_hosts_path.touch(mode=0o600)
    if target.host_key_fingerprint:
        try:
            ensure_pinned_host_key(target)
        except ssh_client.SSHError as exc:
            return {"ok": False, "code": -1, "stdout": "", "stderr": str(exc), "durationMs": 0}
    strict = "yes" if target.host_key_fingerprint else "accept-new"
    wrapped = f"cd -- {shlex.quote(cwd)} && {command}"
    argv = build_isolated_ssh_argv(target, strict_host_key=strict, remote_command=wrapped)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            env=_isolated_ssh_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(5, min(timeout, 600)),
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "code": -1,
            "stdout": "",
            "stderr": f"Remote SSH command timed out after {timeout}s.",
            "durationMs": int((time.monotonic() - started) * 1000),
        }
    except OSError as error:
        return {
            "ok": False,
            "code": -1,
            "stdout": "",
            "stderr": str(error),
            "durationMs": int((time.monotonic() - started) * 1000),
        }
    return {
        "ok": proc.returncode == 0,
        "code": proc.returncode,
        "stdout": proc.stdout[:65536].decode("utf-8", errors="replace"),
        "stderr": proc.stderr[:65536].decode("utf-8", errors="replace"),
        "durationMs": int((time.monotonic() - started) * 1000),
    }


class SshService:
    """Manages isolated SSH keys, per-user host configs, known_hosts, and project bindings."""

    def __init__(self, db: Database, state_dir: Path | None = None) -> None:
        self.db = db
        self._state_dir = state_dir

    def _keys_root(self) -> Path:
        if self._state_dir is not None:
            path = self._state_dir / "ssh" / "keys"
            path.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                try:
                    os.chmod(path, 0o700)
                except OSError:
                    pass
            return path
        return ssh_keys_dir()

    def _known_hosts_for(self, user_id: str) -> Path:
        safe_uid = re.sub(r"[^A-Za-z0-9_-]+", "_", user_id) or "default"
        if self._state_dir is not None:
            root = self._state_dir / "ssh" / "known_hosts"
            root.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                try:
                    os.chmod(root, 0o700)
                except OSError:
                    pass
        else:
            root = ssh_known_hosts_dir()
        return root / f"{safe_uid}.known_hosts"

    # --- Keys -------------------------------------------------------------

    def generate_key(
        self,
        owner_user_id: str,
        name: str,
        *,
        project_id: str | None = None,
    ) -> SshKeyRecord:
        clean_name = " ".join((name or "").strip().split())
        if not clean_name or len(clean_name) > 64:
            raise SshConfigError("Enter a key name between 1 and 64 characters.", status=400)
        key_id = f"sshk_{secrets.token_hex(8)}"
        key_path = self._keys_root() / key_id
        pub_path = Path(f"{key_path}.pub")
        comment = f"texbang:{clean_name}"
        try:
            proc = subprocess.run(
                ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
        except OSError as error:
            raise SshConfigError(f"ssh-keygen is unavailable: {error}", status=500) from error
        if proc.returncode != 0 or not key_path.is_file() or not pub_path.is_file():
            raise SshConfigError(
                proc.stderr.decode("utf-8", errors="replace").strip() or "Failed to generate SSH keypair.",
                status=500,
            )
        if os.name == "posix":
            os.chmod(key_path, 0o600)
            os.chmod(pub_path, 0o644)
        public_key = pub_path.read_text(encoding="utf-8").strip()
        fp_proc = subprocess.run(
            ["ssh-keygen", "-lf", str(pub_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        fingerprint = ""
        if fp_proc.returncode == 0:
            tokens = fp_proc.stdout.decode("utf-8", errors="replace").strip().split()
            if len(tokens) >= 2:
                fingerprint = tokens[1]

        now = time.time()
        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO ssh_keys
                        (id, owner_user_id, project_id, name, public_key, private_key_path, fingerprint, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (key_id, owner_user_id, project_id, clean_name, public_key, str(key_path), fingerprint, now),
                )
                row = conn.execute("SELECT * FROM ssh_keys WHERE id = ?", (key_id,)).fetchone()
        except Exception:
            key_path.unlink(missing_ok=True)
            pub_path.unlink(missing_ok=True)
            raise
        return _row_to_key(row)

    def list_keys(self, owner_user_id: str) -> list[SshKeyRecord]:
        rows = self.db.query_all(
            "SELECT * FROM ssh_keys WHERE owner_user_id = ? ORDER BY created_at DESC",
            (owner_user_id,),
        )
        return [_row_to_key(r) for r in rows]

    def get_key(self, owner_user_id: str, key_id: str) -> SshKeyRecord | None:
        row = self.db.query_one(
            "SELECT * FROM ssh_keys WHERE id = ? AND owner_user_id = ?",
            (key_id, owner_user_id),
        )
        return _row_to_key(row) if row else None

    def delete_key(self, owner_user_id: str, key_id: str) -> None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM ssh_keys WHERE id = ? AND owner_user_id = ?",
                (key_id, owner_user_id),
            ).fetchone()
            if row is None:
                raise SshConfigError("SSH key not found.", status=404)
            key_path = Path(row["private_key_path"])
            conn.execute("DELETE FROM ssh_keys WHERE id = ?", (key_id,))
        key_path.unlink(missing_ok=True)
        Path(f"{key_path}.pub").unlink(missing_ok=True)

    # --- Hosts ------------------------------------------------------------

    def _validate_host_fields(
        self,
        alias: str,
        hostname: str,
        port: int,
        username: str,
        proxy_jump: str,
    ) -> tuple[str, str, int, str, str]:
        clean_alias = (alias or "").strip()
        clean_host = (hostname or "").strip()
        clean_user = (username or "").strip()
        clean_jump = (proxy_jump or "").strip()
        if not ALIAS_RE.match(clean_alias):
            raise SshConfigError("Host alias may contain only letters, numbers, dots, underscores and hyphens.")
        if not HOST_RE.match(clean_host):
            raise SshConfigError("Enter a valid hostname or IP address.")
        if not isinstance(port, int) or port < 1 or port > 65535:
            raise SshConfigError("Port must be between 1 and 65535.")
        if not USER_RE.match(clean_user):
            raise SshConfigError("Enter a valid remote username.")
        if clean_jump and not JUMP_RE.match(clean_jump):
            raise SshConfigError("Invalid ProxyJump specification.")
        return clean_alias, clean_host, port, clean_user, clean_jump

    def _validate_fingerprint(self, raw: str) -> str:
        clean = (raw or "").strip()
        if clean and not FINGERPRINT_RE.match(clean):
            raise SshConfigError("Host key fingerprint must use the format 'SHA256:...'.")
        return clean

    def create_host(
        self,
        owner_user_id: str,
        *,
        alias: str,
        hostname: str,
        username: str,
        port: int = 22,
        key_id: str | None = None,
        proxy_jump: str = "",
        host_key_fingerprint: str = "",
    ) -> SshHostRecord:
        clean_alias, clean_host, clean_port, clean_user, clean_jump = self._validate_host_fields(
            alias, hostname, port, username, proxy_jump
        )
        clean_fp = self._validate_fingerprint(host_key_fingerprint)
        host_id = f"sshh_{secrets.token_hex(8)}"
        now = time.time()
        with self.db.transaction() as conn:
            if key_id:
                owns = conn.execute(
                    "SELECT 1 FROM ssh_keys WHERE id = ? AND owner_user_id = ?",
                    (key_id, owner_user_id),
                ).fetchone()
                if owns is None:
                    raise SshConfigError("Selected SSH key does not belong to your account.", status=404)
            dup = conn.execute(
                "SELECT 1 FROM ssh_hosts WHERE owner_user_id = ? AND alias = ?",
                (owner_user_id, clean_alias),
            ).fetchone()
            if dup is not None:
                raise SshConfigError(f"You already have an SSH host named '{clean_alias}'.", status=409)
            conn.execute(
                """
                INSERT INTO ssh_hosts
                    (id, owner_user_id, alias, hostname, port, username, key_id, proxy_jump, host_key_fingerprint, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    host_id, owner_user_id, clean_alias, clean_host, clean_port,
                    clean_user, key_id or None, clean_jump, clean_fp, now,
                ),
            )
            row = conn.execute("SELECT * FROM ssh_hosts WHERE id = ?", (host_id,)).fetchone()
        return _row_to_host(row)

    def update_host(
        self,
        owner_user_id: str,
        host_id: str,
        *,
        alias: str | None = None,
        hostname: str | None = None,
        username: str | None = None,
        port: int | None = None,
        key_id: str | None = None,
        proxy_jump: str | None = None,
        host_key_fingerprint: str | None = None,
    ) -> SshHostRecord:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM ssh_hosts WHERE id = ? AND owner_user_id = ?",
                (host_id, owner_user_id),
            ).fetchone()
            if row is None:
                raise SshConfigError("SSH host not found.", status=404)
            current = _row_to_host(row)
            clean_alias, clean_host, clean_port, clean_user, clean_jump = self._validate_host_fields(
                alias if alias is not None else current.alias,
                hostname if hostname is not None else current.hostname,
                port if port is not None else current.port,
                username if username is not None else current.username,
                proxy_jump if proxy_jump is not None else current.proxy_jump,
            )
            next_key = key_id if key_id is not None else current.key_id
            if next_key:
                owns = conn.execute(
                    "SELECT 1 FROM ssh_keys WHERE id = ? AND owner_user_id = ?",
                    (next_key, owner_user_id),
                ).fetchone()
                if owns is None:
                    raise SshConfigError("Selected SSH key does not belong to your account.", status=404)
            next_fp = (
                self._validate_fingerprint(host_key_fingerprint)
                if host_key_fingerprint is not None
                else current.host_key_fingerprint
            )
            try:
                conn.execute(
                    """
                    UPDATE ssh_hosts
                    SET alias = ?, hostname = ?, port = ?, username = ?, key_id = ?,
                        proxy_jump = ?, host_key_fingerprint = ?
                    WHERE id = ?
                    """,
                    (clean_alias, clean_host, clean_port, clean_user, next_key or None, clean_jump, next_fp, host_id),
                )
            except sqlite3.IntegrityError as error:
                raise SshConfigError(f"You already have an SSH host named '{clean_alias}'.", status=409) from error
            updated = conn.execute("SELECT * FROM ssh_hosts WHERE id = ?", (host_id,)).fetchone()
        return _row_to_host(updated)

    def delete_host(self, owner_user_id: str, host_id: str) -> None:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM ssh_hosts WHERE id = ? AND owner_user_id = ?",
                (host_id, owner_user_id),
            )
            if cur.rowcount == 0:
                raise SshConfigError("SSH host not found.", status=404)

    def list_hosts(self, owner_user_id: str) -> list[SshHostRecord]:
        rows = self.db.query_all(
            "SELECT * FROM ssh_hosts WHERE owner_user_id = ? ORDER BY alias COLLATE NOCASE ASC",
            (owner_user_id,),
        )
        return [_row_to_host(r) for r in rows]

    def get_host(self, owner_user_id: str, host_id: str) -> SshHostRecord | None:
        row = self.db.query_one(
            "SELECT * FROM ssh_hosts WHERE id = ? AND owner_user_id = ?",
            (host_id, owner_user_id),
        )
        return _row_to_host(row) if row else None

    def resolve_target(self, owner_user_id: str, *, host_id: str | None = None, alias: str | None = None) -> ResolvedSshTarget:
        if host_id:
            row = self.db.query_one(
                "SELECT * FROM ssh_hosts WHERE id = ? AND owner_user_id = ?",
                (host_id, owner_user_id),
            )
        elif alias:
            row = self.db.query_one(
                "SELECT * FROM ssh_hosts WHERE alias = ? AND owner_user_id = ?",
                (alias.strip(), owner_user_id),
            )
        else:
            row = None
        if row is None:
            raise SshConfigError("SSH host configuration not found for your account.", status=404)
        host = _row_to_host(row)
        if not host.key_id:
            raise SshConfigError("Attach one of your SSH keys to this host before connecting.", status=400)
        key = self.get_key(owner_user_id, host.key_id)
        if key is None:
            raise SshConfigError("The SSH key attached to this host was deleted.", status=400)
        return ResolvedSshTarget(
            host_id=host.id,
            owner_user_id=owner_user_id,
            alias=host.alias,
            hostname=host.hostname,
            port=host.port,
            username=host.username,
            private_key_path=Path(key.private_key_path),
            known_hosts_path=self._known_hosts_for(owner_user_id),
            proxy_jump=host.proxy_jump,
            host_key_fingerprint=host.host_key_fingerprint,
        )

    # --- Project SSH bindings ---------------------------------------------

    def bind_project(
        self,
        project_id: str,
        owner_user_id: str,
        host_id: str,
        remote_path: str,
        *,
        allow_remote_exec: bool = False,
    ) -> dict:
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ssh_project_bindings
                    (project_id, owner_user_id, host_id, remote_path, allow_remote_exec, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    owner_user_id = excluded.owner_user_id,
                    host_id = excluded.host_id,
                    remote_path = excluded.remote_path,
                    allow_remote_exec = excluded.allow_remote_exec
                """,
                (project_id, owner_user_id, host_id, remote_path, 1 if allow_remote_exec else 0, now),
            )
        return self.get_project_binding(project_id) or {}

    def get_project_binding(self, project_id: str) -> dict | None:
        row = self.db.query_one(
            """
            SELECT b.project_id, b.owner_user_id, b.host_id, b.remote_path,
                   b.allow_remote_exec, b.created_at,
                   h.alias, h.hostname, h.port, h.username
            FROM ssh_project_bindings b
            LEFT JOIN ssh_hosts h ON h.id = b.host_id
            WHERE b.project_id = ?
            """,
            (project_id,),
        )
        if row is None:
            return None
        return {
            "projectId": row["project_id"],
            "ownerUserId": row["owner_user_id"],
            "hostId": row["host_id"],
            "alias": row["alias"] or "",
            "hostname": row["hostname"] or "",
            "port": int(row["port"]) if row["port"] is not None else 22,
            "username": row["username"] or "",
            "remotePath": row["remote_path"],
            "allowRemoteExec": bool(row["allow_remote_exec"]),
            "createdAt": float(row["created_at"]),
        }

    def set_allow_remote_exec(self, project_id: str, allow: bool) -> dict:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE ssh_project_bindings SET allow_remote_exec = ? WHERE project_id = ?",
                (1 if allow else 0, project_id),
            )
            if cur.rowcount == 0:
                raise SshConfigError("This project is not bound to an isolated SSH host.", status=404)
        return self.get_project_binding(project_id) or {}

    def resolve_project_target(self, project_id: str) -> tuple[ResolvedSshTarget, str, bool] | None:
        """Resolve `(target, remote_path, allow_remote_exec)` for an SSH-backed project."""
        row = self.db.query_one(
            "SELECT owner_user_id, host_id, remote_path, allow_remote_exec FROM ssh_project_bindings WHERE project_id = ?",
            (project_id,),
        )
        if row is None or not row["host_id"]:
            return None
        target = self.resolve_target(row["owner_user_id"], host_id=row["host_id"])
        return target, str(row["remote_path"]), bool(row["allow_remote_exec"])
