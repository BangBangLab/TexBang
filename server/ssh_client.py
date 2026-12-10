"""Use OpenSSH's configured identities, trust databases and jumps for SFTP."""

from __future__ import annotations

import glob
import os
import re
import select
import shlex
import socket
import subprocess
import threading
from pathlib import Path

from nexttex import sshpaths
from nexttex.atomic import write_atomically
from nexttex.ssh_transport import SSHError, Subsystem


def configs() -> tuple[Path, Path]:
    return (Path(os.environ.get("OMNITEX_SSH_CONFIG") or Path.home() / ".ssh/config"),
            Path(os.environ.get("OMNITEX_SSH_SYSTEM_CONFIG") or "/etc/ssh/ssh_config"))


def aliases() -> list[str]:
    user, _ = configs()
    found = set()
    seen = set()

    def visit(file: Path, depth: int):
        file = file.resolve()
        if file in seen or depth > 16:
            return
        seen.add(file)
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, IsADirectoryError):
            return
        except (OSError, UnicodeError) as exc:
            raise SSHError("Could not read the SSH configuration.") from exc
        for line in lines:
            # OpenSSH accepts "Host a", "Host=a", and "Host = a".
            match = re.match(r"^\s*(Host|Include)(?:\s*=\s*|\s+)(.*)$", line, re.I)
            if not match:
                continue
            try:
                items = shlex.split(match[2], comments=True)
            except ValueError as exc:
                raise SSHError("Invalid quoting in the SSH configuration.") from exc
            if match[1].lower() == "host":
                found.update(item for item in items if re.fullmatch(r"[\w][\w.+-]*", item))
            else:
                for item in items:
                    pattern = Path(item).expanduser()
                    if not pattern.is_absolute():
                        pattern = user.parent / pattern
                    for included in sorted(glob.glob(str(pattern))):
                        visit(Path(included), depth + 1)

    visit(user, 0)
    return sorted(found, key=str.casefold)


POLICY = """Host *
    BatchMode yes
    PreferredAuthentications publickey
    StrictHostKeyChecking yes
    VerifyHostKeyDNS no
    UpdateHostKeys no
    CheckHostIP no
    ControlMaster no
    ControlPath none
    ControlPersist no
    ForwardAgent no
    ForwardX11 no
    ClearAllForwardings yes
    PermitLocalCommand no
    AddKeysToAgent no
    RequestTTY no
    RemoteCommand none
    StdinNull no
    ForkAfterAuthentication no
    ConnectTimeout 8
    ServerAliveInterval 10
    ServerAliveCountMax 2
"""

_policy_lock = threading.Lock()


def policy_path() -> Path:
    with _policy_lock:
        return _write_policy()


def _write_policy() -> Path:
    # -F also propagates to OpenSSH's internally spawned ProxyJump children.
    workspace = sshpaths.workspace()
    relative = Path(".omnitex/run/ssh-client.conf")
    file = workspace / relative
    includes = []
    for path in configs():
        if path == Path(os.devnull):
            continue
        quoted = str(path).replace("\\", "\\\\").replace('"', '\\"')
        includes.append(f'Host *\n    Include "{quoted}"\n')
    content = POLICY + "".join(includes)
    try:
        if file.read_text() == content:
            return relative
    except FileNotFoundError:
        pass
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomically(file, content)
    return relative


def connect(alias: str):
    from paramiko import SFTPClient, SSHException

    if alias not in aliases():
        raise SSHError("This SSH host alias is no longer available in the server configuration.")
    env = os.environ.copy()
    if "OMNITEX_SSH_XDG_RUNTIME_DIR" in env:
        original = env.pop("OMNITEX_SSH_XDG_RUNTIME_DIR")
        if original:
            env["XDG_RUNTIME_DIR"] = original
        else:
            env.pop("XDG_RUNTIME_DIR", None)
    env["SSH_ASKPASS_REQUIRE"] = "never"
    argv = ["ssh", "-F", str(policy_path()), "-T", "-s", "--", alias, "sftp"]
    channel = Subsystem(argv, sshpaths.workspace(), env)
    try:
        return SFTPClient(channel)
    except (OSError, EOFError, SSHException) as exc:
        channel.close()
        raise SSHError(channel.reason()) from exc
