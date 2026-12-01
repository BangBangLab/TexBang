"""Local SSH fixture for API/browser acceptance. No listener or real SSH account.

Initialize a new work directory with the deployment venv and --init DIRECTORY.
Set OMNITEX_SSH_CONFIG to DIRECTORY/config and OMNITEX_SSH_SYSTEM_CONFIG to
/dev/null when starting the test app. The test aliases share DIRECTORY/remote.
Creating DIRECTORY/offline interrupts connections; removing it restores access.
"""

import argparse
import errno
import functools
import os
import posixpath
import select
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import paramiko


class Pipe:
    _closed = False

    def settimeout(self, value):
        self.timeout = value

    def recv(self, size):
        if not select.select([0], [], [], self.timeout)[0]:
            raise socket.timeout()
        return os.read(0, size)

    def send(self, data):
        return os.write(1, data)

    def close(self):
        self._closed = True


class KeyOnly(paramiko.ServerInterface):
    def __init__(self, key):
        self.key = key
        self.tunnels = set()

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        if username == "fixture" and key.get_base64() == self.key:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        if destination == ("fixture-target.invalid", 22):
            self.tunnels.add(chanid)
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


def sftp_result(func):
    @functools.wraps(func)
    def wrapped(*args):
        try:
            result = func(*args)
            return paramiko.SFTP_OK if result is None else result
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
    return wrapped


class Files(paramiko.SFTPServerInterface):
    def __init__(self, server, root):
        super().__init__(server)
        self.root = root

    def canonicalize(self, path):
        return posixpath.normpath("/" + path.lstrip("/"))

    def file(self, path):
        target = self.root / self.canonicalize(path).lstrip("/")
        if not target.resolve().is_relative_to(self.root):
            raise PermissionError(errno.EACCES, "outside fixture")
        return target

    @sftp_result
    def list_folder(self, path):
        return [paramiko.SFTPAttributes.from_stat(p.lstat(), p.name) for p in self.file(path).iterdir()]

    @sftp_result
    def lstat(self, path):
        return paramiko.SFTPAttributes.from_stat(self.file(path).lstat())

    @sftp_result
    def stat(self, path):
        return paramiko.SFTPAttributes.from_stat(self.file(path).stat())

    @sftp_result
    def open(self, path, flags, attr):
        fd = os.open(self.file(path), flags, 0o600)
        handle = paramiko.SFTPHandle(flags)
        mode = "r+b" if flags & os.O_RDWR else ("wb" if flags & os.O_WRONLY else "rb")
        stream = os.fdopen(fd, mode)
        if mode in ("r+b", "wb"):
            handle.writefile = stream
        if mode in ("r+b", "rb"):
            handle.readfile = stream
        return handle

    @sftp_result
    def mkdir(self, path, attr):
        self.file(path).mkdir()

    @sftp_result
    def rmdir(self, path):
        self.file(path).rmdir()

    @sftp_result
    def remove(self, path):
        self.file(path).unlink()

    @sftp_result
    def rename(self, old, new):
        control = self.root.parent
        publishing = Path(old).name.startswith(".omnitex-transfer-") and old.endswith("-new.nexttex-tmp")
        departing = new.endswith("-original.nexttex-tmp")
        late = control / "edit-before-backup"
        if departing and late.exists():
            self.file(old).write_bytes(late.read_bytes())
            late.unlink()
        racer = control / "recreate-before-publish"
        if publishing and racer.exists():
            self.file(new).write_bytes(racer.read_bytes())
            racer.unlink()
        if self.file(new).exists():
            raise FileExistsError(errno.EEXIST, "exists")
        os.rename(self.file(old), self.file(new))
        point = "disconnect-after-publish" if publishing else "disconnect-after-backup"
        if (publishing or departing) and (control / point).exists():
            (control / point).unlink()
            os._exit(0)  # A lost server reply after the real filesystem rename.

    @sftp_result
    def posix_rename(self, old, new):
        if (self.root.parent / "disable-posix-rename").exists():
            return paramiko.SFTP_OP_UNSUPPORTED
        os.replace(self.file(old), self.file(new))

    @sftp_result
    def chattr(self, path, attr):
        if attr.st_mode is not None:
            self.file(path).chmod(attr.st_mode)


def serve(stream, folder):
    if (folder / "offline").exists():
        return
    server = KeyOnly((folder / "identity.pub").read_text().split()[1])
    transport = paramiko.Transport(stream)
    transport.add_server_key(paramiko.Ed25519Key.from_private_key_file(str(folder / "host")))
    transport.set_subsystem_handler("sftp", paramiko.SFTPServer, Files, (folder / "remote").resolve())
    try:
        transport.start_server(server=server)
        channels = []
        while transport.is_active() and not (folder / "offline").exists():
            if channel := transport.accept(timeout=0.15):
                channels.append(channel)
                if channel.chanid in server.tunnels:
                    threading.Thread(target=serve, args=(channel, folder), daemon=True).start()
    finally:
        transport.close()


def init(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise ValueError("Choose an empty directory for the SSH fixture")
    paper = folder / "remote" / "中文 paper"
    (paper / "图 figures").mkdir(parents=True)
    (paper / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nOmniTex SSH fixture.\n\\end{document}\n", encoding="utf-8")
    for name in ("host", "identity"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(folder / name)], check=True)
    public = " ".join((folder / "host.pub").read_text().split()[:2])
    (folder / "known_hosts").write_text(f"fixture-jump.invalid,fixture-target.invalid {public}\n")
    (folder / "config").write_text(f'Include "{folder / "aliases.conf"}"\n')
    proxy = shlex.join([sys.executable, "-B", str(Path(__file__).resolve()), "--serve", str(folder)])
    (folder / "aliases.conf").write_text(
        f"Host paper-direct paper-jump\n    HostName fixture-jump.invalid\n    ProxyCommand {proxy}\n"
        "Host paper-via-jump\n    HostName fixture-target.invalid\n    ProxyJump paper-jump\n"
        f'Host *\n    User fixture\n    IdentityFile "{folder / "identity"}"\n    IdentitiesOnly yes\n'
        f'    UserKnownHostsFile "{folder / "known_hosts"}"\n    GlobalKnownHostsFile /dev/null\n')
    for file in ("config", "aliases.conf"):
        (folder / file).chmod(0o600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", type=Path)
    mode.add_argument("--serve", type=Path)
    args = parser.parse_args()
    if args.init:
        init(args.init.resolve())
    else:
        serve(Pipe(), args.serve.resolve())
