"""Isolated pure-Python Git-over-SSH server built on Paramiko.

Only accepts public-key authentication under the virtual username `texbang`,
denies shells, PTYs, port forwarding, and SFTP, and whitelists strictly
`git-upload-pack` (clone/fetch/pull) and `git-receive-pack` (push) against
existing TexBang projects authorized through SQLite ACLs.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import os
import re
import socket
import subprocess
import threading
import time

import paramiko

from server.context import get_context
from server.git_ssh_sync import (
    GIT_PACK_MAX_INPUT_BYTES,
    GitSyncContext,
    GitSyncError,
    StagingBareRepo,
    _git_env,
    apply_pushed_commit,
    prepare_repo_for_ssh,
)
from texbang.git_ssh_service import GitSshError
from texbang.models import ClientSshPublicKeyRecord, User, role_allows

log = logging.getLogger(__name__)

VIRTUAL_SSH_USER = "texbang"
MAX_CONCURRENT_CONNECTIONS = 32
HANDSHAKE_TIMEOUT = 15.0
CHANNEL_OPEN_TIMEOUT = 15.0
EXEC_WAIT_TIMEOUT = 15.0
GIT_PROCESS_TIMEOUT = 300.0

# Strictly match:
#   git-upload-pack '/<project_id>.git'
#   git-receive-pack '<project_id>'
# Also supports `git upload-pack` / `git receive-pack` variants emitted by some clients.
_EXEC_RE = re.compile(
    r"^(git[- ](?:upload|receive)-pack)\s+(['\"]?)/?([A-Za-z0-9][A-Za-z0-9_-]{0,63})(?:\.git)?\2$"
)


def parse_git_ssh_command(raw: bytes | str) -> tuple[str, str] | None:
    """Return `(operation, project_id)` where operation is `upload` or `receive`, else `None`."""
    text = raw.decode("utf-8", errors="replace").strip() if isinstance(raw, bytes) else raw.strip()
    match = _EXEC_RE.fullmatch(text)
    if match is None:
        return None
    cmd = match.group(1)
    project_id = match.group(3)
    op = "receive" if cmd.endswith("receive-pack") else "upload"
    return op, project_id


class _GitSshInterface(paramiko.ServerInterface):
    """Strict Paramiko ServerInterface permitting only publickey auth and git exec."""

    def __init__(self, peer_ip: str) -> None:
        self.peer_ip = peer_ip
        self.user: User | None = None
        self.client_key: ClientSshPublicKeyRecord | None = None
        self._exec_lock = threading.Lock()
        self._exec_cond = threading.Condition(self._exec_lock)
        self._exec_chanid: int | None = None
        self._exec_command: bytes | None = None

    def get_allowed_auths(self, username: str) -> str:
        return "publickey"

    def check_auth_none(self, username: str) -> int:
        return paramiko.AUTH_FAILED

    def check_auth_password(self, username: str, password: str) -> int:
        return paramiko.AUTH_FAILED

    def check_auth_publickey(self, username: str, key: paramiko.PKey) -> int:
        try:
            if username != VIRTUAL_SSH_USER:
                self._audit_failed(username, "wrong_username")
                return paramiko.AUTH_FAILED
            ctx = get_context()
            matched = ctx.git_ssh.authenticate_key_blob(key.asbytes(), touch=False)
            if matched is None:
                self._audit_failed(username, "unknown_or_disabled_key")
                return paramiko.AUTH_FAILED
            self.user, self.client_key = matched
            return paramiko.AUTH_SUCCESSFUL
        finally:
            with suppress(Exception):
                get_context().db.close_current_thread()

    def _audit_failed(self, username: str, reason: str) -> None:
        with suppress(Exception):
            get_context().audit.record(
                actor_id="",
                actor_type="anonymous",
                action="git_ssh.auth_failed",
                target_type="ssh",
                target_id=username[:64],
                ip_address=self.peer_ip,
                detail={"reason": reason},
            )

    def check_channel_request(self, kind: str, chanid: int) -> int:
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_shell_request(self, channel: paramiko.Channel) -> bool:
        return False

    def check_channel_pty_request(
        self,
        channel: paramiko.Channel,
        term: bytes,
        width: int,
        height: int,
        pixelwidth: int,
        pixelheight: int,
        modes: bytes,
    ) -> bool:
        return False

    def check_channel_forward_agent_request(self, channel: paramiko.Channel) -> bool:
        return False

    def check_channel_x11_request(
        self,
        channel: paramiko.Channel,
        single_connection: bool,
        auth_protocol: str,
        auth_cookie: bytes,
        screen_number: int,
    ) -> bool:
        return False

    def check_port_forward_request(self, address: str, port: int) -> int:
        return 0

    def check_channel_subsystem_request(self, channel: paramiko.Channel, name: str) -> bool:
        return False

    def check_channel_exec_request(self, channel: paramiko.Channel, command: bytes) -> bool:
        with self._exec_cond:
            if self._exec_chanid is not None:
                return False
            self._exec_chanid = channel.get_id()
            self._exec_command = command
            self._exec_cond.notify_all()
            return True

    def wait_for_channel_exec(
        self,
        channel: paramiko.Channel,
        transport: paramiko.Transport,
        timeout: float,
    ) -> bytes | None:
        """Wait until an exec request arrives for this specific channel.

        Returns the command bytes if this channel received the exec request, or
        `None` if the channel closed, timed out, or another channel on the same
        connection received the exec request (for example after a rejected shell
        channel).
        """
        chanid = channel.get_id()
        deadline = time.monotonic() + timeout
        with self._exec_cond:
            while True:
                if self._exec_chanid == chanid:
                    return self._exec_command
                if self._exec_chanid is not None:
                    return None
                if channel.closed or channel.eof_received or not transport.is_active():
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._exec_cond.wait(min(0.05, remaining))


def _pump_channel_to_stdin(channel: paramiko.Channel, proc: subprocess.Popen[bytes]) -> None:
    assert proc.stdin is not None
    try:
        while True:
            chunk = channel.recv(32768)
            if not chunk:
                break
            proc.stdin.write(chunk)
            proc.stdin.flush()
    except (OSError, EOFError, paramiko.SSHException):
        pass
    finally:
        with suppress(OSError):
            proc.stdin.close()


def _pump_stream_to_channel(stream, send_fn) -> None:
    try:
        while True:
            chunk = stream.read1(32768) if hasattr(stream, "read1") else stream.read(32768)
            if not chunk:
                break
            send_fn(chunk)
    except (OSError, EOFError, paramiko.SSHException):
        pass
    finally:
        with suppress(OSError):
            stream.close()


def _receive_output(stream, channel, report: bytearray) -> None:
    """Forward the ref advertisement immediately. Hold receive-pack's status
    until the live project, rather than just its isolated clone, has committed."""
    with stream:
        while True:
            header = stream.read(4)
            if len(header) != 4:
                return
            size = int(header, 16)
            if size == 0:
                channel.sendall(header)
                break
            channel.sendall(header + stream.read(size - 4))
        report.extend(stream.read())


def _run_git_pipe(
    channel: paramiko.Channel,
    argv: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    report: bytearray | None = None,
) -> int:
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    t_in = threading.Thread(target=_pump_channel_to_stdin, args=(channel, proc), daemon=True)
    if report is None:
        t_out = threading.Thread(
            target=_pump_stream_to_channel, args=(proc.stdout, channel.sendall), daemon=True
        )
    else:
        t_out = threading.Thread(target=_receive_output, args=(proc.stdout, channel, report), daemon=True)
    t_err = threading.Thread(
        target=_pump_stream_to_channel, args=(proc.stderr, channel.sendall_stderr), daemon=True
    )
    t_in.start()
    t_out.start()
    t_err.start()
    try:
        code = proc.wait(timeout=GIT_PROCESS_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        with suppress(Exception):
            proc.wait(timeout=5)
        with suppress(Exception):
            channel.sendall_stderr(b"fatal: Git operation timed out on TexBang.\n")
        code = 124
    finally:
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        # Ensure stdin pump stops when the process finishes.
        with suppress(OSError):
            if proc.stdin:
                proc.stdin.close()
        t_in.join(timeout=1)
    return code


class GitSshServer:
    """Lifecycle-managed TCP + Paramiko Git-over-SSH server bound to the app event loop."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        loop: asyncio.AbstractEventLoop,
        sync: GitSyncContext,
    ) -> None:
        self.sync = sync
        self.host = host
        self.requested_port = port
        self.port = port
        self.loop = loop
        self.host_key_fingerprint = ""
        self._host_key: paramiko.Ed25519Key | None = None
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._accept_thread: threading.Thread | None = None
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT_CONNECTIONS)

    def start(self) -> None:
        key_path, fingerprint = get_context().git_ssh.ensure_server_host_key()
        self._host_key = paramiko.Ed25519Key(filename=str(key_path))
        self.host_key_fingerprint = fingerprint

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.requested_port))
        sock.listen(MAX_CONCURRENT_CONNECTIONS)
        sock.settimeout(0.5)
        self.port = int(sock.getsockname()[1])
        self._sock = sock
        self._stop.clear()
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name=f"texbang-git-ssh-{self.port}",
            daemon=True,
        )
        self._accept_thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            with suppress(OSError):
                sock.close()
        thread, self._accept_thread = self._accept_thread, None
        if thread is not None:
            thread.join(timeout=3.0)

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                client_sock, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            peer_ip = str(addr[0]) if addr else ""
            if not self._slots.acquire(blocking=False):
                with suppress(OSError):
                    client_sock.close()
                continue
            worker = threading.Thread(
                target=self._handle_connection,
                args=(client_sock, peer_ip),
                daemon=True,
            )
            worker.start()

    def _handle_connection(self, client_sock: socket.socket, peer_ip: str) -> None:
        transport: paramiko.Transport | None = None
        try:
            client_sock.settimeout(HANDSHAKE_TIMEOUT)
            transport = paramiko.Transport(client_sock)
            transport.local_version = "SSH-2.0-TexBangGitSSH"
            assert self._host_key is not None
            transport.add_server_key(self._host_key)
            interface = _GitSshInterface(peer_ip)
            transport.start_server(server=interface)

            for _ in range(4):
                if not transport.is_active() or self._stop.is_set():
                    break
                channel = transport.accept(CHANNEL_OPEN_TIMEOUT)
                if channel is None:
                    break
                try:
                    command = interface.wait_for_channel_exec(channel, transport, EXEC_WAIT_TIMEOUT)
                    if command is None:
                        if not channel.closed:
                            with suppress(Exception):
                                channel.sendall_stderr(
                                    b"fatal: Interactive shell is disabled. Use 'git clone', 'git pull', or 'git push'.\n"
                                )
                                channel.send_exit_status(128)
                        continue
                    code = self._serve_exec(channel, interface, command)
                    with suppress(Exception):
                        channel.shutdown_write()
                    with suppress(Exception):
                        channel.send_exit_status(code)
                    break
                finally:
                    with suppress(Exception):
                        channel.close()
            # Let the OpenSSH client receive EOF + exit-status + CHANNEL_CLOSE and disconnect cleanly
            # before tearing down the underlying TCP socket (avoids TCP RST races).
            drain_until = time.monotonic() + 1.0
            while transport.is_active() and not self._stop.is_set() and time.monotonic() < drain_until:
                time.sleep(0.02)
        except Exception as exc:
            log.debug("Git-SSH connection from %s closed: %s", peer_ip, exc)
        finally:
            with suppress(Exception):
                get_context().db.close_current_thread()
            if transport is not None:
                with suppress(Exception):
                    transport.close()
            with suppress(OSError):
                client_sock.close()
            self._slots.release()

    def _serve_exec(
        self,
        channel: paramiko.Channel,
        interface: _GitSshInterface,
        command: bytes,
    ) -> int:
        user = interface.user
        if user is None:
            channel.sendall_stderr(b"fatal: Authentication required.\n")
            return 128

        parsed = parse_git_ssh_command(command)
        if parsed is None:
            channel.sendall_stderr(
                b"fatal: TexBang SSH only accepts git clone, pull, and push for existing projects.\n"
            )
            return 128

        op, project_id = parsed
        is_write = op == "receive"
        ctx = get_context()
        if interface.client_key is not None:
            with suppress(Exception):
                ctx.git_ssh.touch_client_key(
                    interface.client_key.id,
                    last_used_at=interface.client_key.last_used_at,
                )
        principal = ctx.git_ssh.principal_for_user(user)
        try:
            ctx.git_ssh.authorize_project(user, project_id, write=is_write)
        except GitSshError as exc:
            ctx.audit.record_principal(
                principal,
                action="git_ssh.denied",
                target_type="project",
                target_id=project_id,
                ip_address=interface.peer_ip,
                detail={"op": op, "reason": str(exc)},
            )
            channel.sendall_stderr(f"fatal: {exc}\n".encode("utf-8"))
            return 128

        can_mutate = user.role == "admin" or role_allows(
            ctx.projects.role_for(project_id, user.id), "editor"
        )
        try:
            snapshot = asyncio.run_coroutine_threadsafe(
                prepare_repo_for_ssh(project_id, self.sync, allow_mutate=can_mutate), self.loop
            ).result(timeout=60)
        except Exception as exc:
            channel.sendall_stderr(f"fatal: Could not prepare project repository: {exc}\n".encode("utf-8"))
            return 128

        try:
            if not is_write:
                code = _run_git_pipe(
                    channel,
                    [
                        "git",
                        "-c", "core.hooksPath=" + os.devnull,
                        "-c", "core.fsmonitor=false",
                        "-c", "core.attributesFile=" + os.devnull,
                        "-c", "core.symlinks=false",
                        "upload-pack",
                        "--strict",
                        str(snapshot.root / ".git"),
                    ],
                    cwd=str(snapshot.root),
                    env=_git_env(snapshot.root),
                )
                ctx.audit.record_principal(
                    principal,
                    action="git_ssh.clone",
                    target_type="project",
                    target_id=project_id,
                    ip_address=interface.peer_ip,
                    detail={"keyId": interface.client_key.id if interface.client_key else "", "code": code},
                )
                return code

            staging: StagingBareRepo | None = None
            try:
                staging = StagingBareRepo(snapshot)
                report = bytearray()
                code = _run_git_pipe(
                    channel,
                    [
                        "git",
                        "-c", f"core.hooksPath={staging.hooks_dir}",
                        "-c", "receive.denyNonFastForwards=true",
                        "-c", "receive.denyDeletes=true",
                        "-c", f"receive.maxInputSize={GIT_PACK_MAX_INPUT_BYTES}",
                        "receive-pack",
                        str(staging.bare_dir),
                    ],
                    cwd=str(staging.bare_dir),
                    env=staging.receive_pack_env(self.sync.install_root),
                    report=report,
                )
                if code != 0:
                    channel.sendall(bytes(report))
                    ctx.audit.record_principal(
                        principal,
                        action="git_ssh.push_rejected",
                        target_type="project",
                        target_id=project_id,
                        ip_address=interface.peer_ip,
                        detail={"keyId": interface.client_key.id if interface.client_key else "", "code": code},
                    )
                    return code

                try:
                    result = asyncio.run_coroutine_threadsafe(
                        apply_pushed_commit(snapshot, staging, principal, self.sync), self.loop
                    ).result(timeout=120)
                except GitSyncError as exc:
                    channel.sendall_stderr(f"fatal: {exc}\n".encode("utf-8"))
                    return 1

                channel.sendall(bytes(report))
                ctx.audit.record_principal(
                    principal,
                    action="git_ssh.push",
                    target_type="project",
                    target_id=project_id,
                    ip_address=interface.peer_ip,
                    detail={
                        "keyId": interface.client_key.id if interface.client_key else "",
                        "changed": result.get("changed", False),
                        "head": result.get("head", ""),
                        "pathCount": len(result.get("paths", [])),
                    },
                )
                return 0
            except Exception as exc:
                log.warning("Git-SSH push failed for project %s", project_id, exc_info=True)
                channel.sendall_stderr(f"fatal: Push failed on TexBang: {exc}\n".encode("utf-8"))
                return 1
            finally:
                if staging is not None:
                    staging.close()
        finally:
            snapshot.close()
