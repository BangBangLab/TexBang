"""Low-level OpenSSH SFTP subsystem transport channel over a local socketpair."""

from __future__ import annotations

import select
import socket
import subprocess
import threading
from pathlib import Path


class SSHError(Exception):
    """A user-facing SSH or SFTP connectivity error."""


class Subsystem:
    """Channel methods used by Paramiko's SFTP client, over a duplex local fd."""

    def __init__(self, argv: list[str], cwd: Path, env: dict):
        self.sock, child = socket.socketpair()
        self.sock.settimeout(25)
        self.errors = bytearray()
        try:
            self.process = subprocess.Popen(
                argv,
                stdin=child,
                stdout=child,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
        except BaseException:
            self.sock.close()
            raise
        finally:
            child.close()
        self.stderr_thread = threading.Thread(target=self._drain, name="ssh-errors", daemon=True)
        self.stderr_thread.start()

    def _drain(self) -> None:
        assert self.process.stderr is not None
        with self.process.stderr as stream:
            for data in iter(lambda: stream.read(1024), b""):
                self.errors.extend(data)
                del self.errors[:-4096]

    def send(self, data: bytes) -> int:
        return self.sock.send(data)

    def recv(self, size: int) -> bytes:
        return self.sock.recv(size)

    def get_name(self) -> str:
        return "sftp"

    def recv_ready(self) -> bool:
        return bool(select.select([self.sock], [], [], 0)[0])

    def settimeout(self, value: float | None) -> None:
        self.sock.settimeout(value)

    def gettimeout(self) -> float | None:
        return self.sock.gettimeout()

    def setblocking(self, flag: bool) -> None:
        self.sock.setblocking(flag)

    def close(self) -> None:
        self.sock.close()
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.stderr_thread.join(timeout=0.5)

    def reason(self) -> str:
        message = bytes(self.errors).lower()
        if b"host key" in message or b"identification has changed" in message:
            return "SSH host key is unknown or changed. Verify the host fingerprint."
        if b"permission denied" in message or b"no such identity" in message:
            return "SSH authentication failed. Check the configured SSH key."
        if b"subsystem request failed" in message:
            return "The SSH server did not accept the SFTP subsystem."
        return "SSH connection failed. Check the host, network, and SSH configuration."
