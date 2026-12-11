"""Persistent three-way synchronization between an ordinary project tree and SFTP."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import posixpath
import shutil
import stat
import tempfile
import time
import uuid
from contextlib import suppress
from pathlib import Path

from nexttex import sshpaths
from nexttex.atomic import SUFFIX, write_atomically
from nexttex.project import (
    BUILD_FOLDERS, CONFIG_NAME, IGNORED_DIRS, ProjectConfig, TEX_LEFTOVERS,
    is_control_path, is_ours, tomllib,
)
from nexttex.ssh_transport import SSHError

BLOCKED = "!special"
CHUNK = 256 * 1024
IGNORED = IGNORED_DIRS | {".omnitex", ".ssh", ".aws", ".gnupg"}
TEMP_PREFIX = ".omnitex-transfer-"


class Changed(SSHError):
    """Another writer changed a path in the middle of a transfer."""


def write_json(file, value):
    write_atomically(file, json.dumps(value, ensure_ascii=False, sort_keys=True), mode=0o600)


def read_json(file):
    return json.loads(file.read_text(encoding="utf-8"))


def safe_name(name):
    return isinstance(name, str) and name not in ("", ".", "..") and "/" not in name and "\x00" not in name


def safe_absolute(value):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value:
        raise SSHError("The SFTP server did not return an absolute directory path.")
    return posixpath.normpath(value)


def kind(node):
    if isinstance(node, dict):
        return "directory"
    return "deleted" if node is None else "file"


def blocked(node):
    return any(blocked(child) for child in node.values()) if isinstance(node, dict) else node == BLOCKED


def leaves(node):
    if isinstance(node, dict):
        for child in node.values():
            yield from leaves(child)
    elif node is not None and node != BLOCKED:
        yield node


def count_changes(left, right):
    if left == right:
        return 0
    if isinstance(left, dict) and isinstance(right, dict):
        return sum(count_changes(left.get(k), right.get(k)) for k in left.keys() | right.keys())
    return 1


def fingerprint(stream, destination=None):
    digest = hashlib.sha256()
    while data := stream.read(CHUNK):
        digest.update(data)
        if destination is not None:
            destination.write(data)
    return digest.hexdigest()


class Store:
    """Immutable transfer cache. Only unresolved or archived conflicts keep old bytes."""

    def __init__(self, directory):
        self.directory = directory
        directory.mkdir(mode=0o700, exist_ok=True)

    def capture(self, stream):
        with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as handle:
            temp = Path(handle.name)
            try:
                result = fingerprint(stream, handle)
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
        try:
            if not (self.directory / result).exists():
                temp.replace(self.directory / result)
        finally:
            temp.unlink(missing_ok=True)
        return result

    def collect(self, *trees):
        keep = {digest for tree in trees for digest in leaves(tree)}
        for entry in self.directory.iterdir():
            if entry.name not in keep:
                entry.unlink(missing_ok=True)

    def preserve(self, node, target):
        if isinstance(node, dict):
            target.mkdir(mode=0o700)
            for name, child in node.items():
                self.preserve(child, target / name)
        elif node is not None and node != BLOCKED:
            shutil.copyfile(self.directory / node, target)


class Tree:
    """The same scan and guarded single-path writes for local files and SFTP."""

    def __init__(self, root, store, sftp=None):
        self.root = str(root)
        self.sftp = sftp
        self.store = store
        self.cache = {}
        self.build_dirs = set(BUILD_FOLDERS)
        self.replace_existing = None

    def full(self, relative):
        if relative and any(not safe_name(p) for p in relative.split("/")):
            raise SSHError("Invalid project-relative path.")
        return posixpath.join(self.root, relative) if relative else self.root

    def stat(self, relative):
        path = self.full(relative)
        try:
            return self.sftp.lstat(path) if self.sftp else os.lstat(path)
        except FileNotFoundError:
            return None

    def guard(self, relative):
        parent = ""
        for part in [*relative.split("/")[:-1], None]:
            info = self.stat(parent)
            if info is None or not stat.S_ISDIR(info.st_mode):
                raise Changed("A parent directory moved or was replaced. Synchronization will retry.")
            if part is not None:
                parent = posixpath.join(parent, part)

    def open(self, relative):
        path = self.full(relative)
        if self.sftp:
            return self.sftp.open(path, "rb")
        return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")

    def build_setting(self):
        info = self.stat(CONFIG_NAME)
        if info and stat.S_ISREG(info.st_mode) and info.st_size <= 1024 * 1024:
            try:
                with self.open(CONFIG_NAME) as handle:
                    conf = tomllib.loads(handle.read().decode())
                section = conf.get("project", conf)
                return ProjectConfig._inside(section.get("build_dir"))
            except (ValueError, AttributeError):
                pass
        return None

    def list(self, relative):
        path = self.full(relative)
        if self.sftp:
            return [(item.filename, item) for item in self.sftp.listdir_attr(path)]
        with os.scandir(path) as scan:
            return [(item.name, item.stat(follow_symlinks=False)) for item in scan]

    def excluded(self, name, relative, neighbors):
        if (name in IGNORED or relative in self.build_dirs or is_ours(name)
                or ".tmp." in name or name.endswith((".part", ".swp", "~"))
                or is_control_path(relative) or name.startswith(TEMP_PREFIX) or name.endswith(SUFFIX)):
            return True
        return any(name.endswith(ext) and name[:-len(ext)] + ".tex" in neighbors for ext in TEX_LEFTOVERS)

    def protected_shell(self, relative):
        """Folders that must stay in place because they contain excluded entries."""
        entries = self.list(relative)
        names = {name for name, _ in entries}
        keep = None
        for name, info in entries:
            child = posixpath.join(relative, name)
            if self.excluded(name, child, names):
                keep = keep or {}
            elif stat.S_ISDIR(info.st_mode):
                nested = self.protected_shell(child)
                if nested is not None:
                    keep = keep or {}
                    keep[name] = nested
            elif not stat.S_ISREG(info.st_mode):
                keep = keep or {}
                keep[name] = BLOCKED
        return keep

    def snapshot(self, relative="", fresh=False, info=None):
        if info is None:
            info = self.stat(relative)
        if info is None:
            if not relative:
                raise SSHError("Project directory is unavailable.")
            return None
        if stat.S_ISDIR(info.st_mode):
            entries = self.list(relative)
            names = {name for name, _ in entries}
            result = {}
            for name, item in entries:
                if not safe_name(name):
                    raise SSHError("The SFTP server returned an invalid file name.")
                child = posixpath.join(relative, name)
                if not self.excluded(name, child, names):
                    result[name] = self.snapshot(child, fresh, item)
            return result
        if not relative:
            raise SSHError("Project directory is no longer a directory.")
        if not stat.S_ISREG(info.st_mode):
            return BLOCKED
        stamp = (info.st_size, info.st_mtime) if self.sftp else (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        cached = self.cache.get(relative)
        if not fresh and cached and cached[0] == stamp and (self.store.directory / cached[1]).is_file():
            return cached[1]
        with self.open(relative) as handle:
            digest = self.store.capture(handle)
        self.cache[relative] = stamp, digest
        return digest

    def replace_file(self, relative, prior, digest):
        if self.replace_existing and prior is not None:
            self.replace_existing(relative, prior, digest)
            return
        path = self.full(relative)
        tmp = posixpath.join(posixpath.dirname(path), TEMP_PREFIX + uuid.uuid4().hex + SUFFIX)
        info = self.stat(relative)
        source = self.store.directory / digest
        if self.sftp:
            with self.sftp.open(tmp, "wx") as output:
                try:
                    with source.open("rb") as stream:
                        shutil.copyfileobj(stream, output, CHUNK)
                except BaseException:
                    with suppress(OSError, EOFError):
                        self.sftp.remove(tmp)
                    raise
            try:
                if info:
                    self.sftp.chmod(tmp, stat.S_IMODE(info.st_mode))
                self.check(relative, prior)
                self.sftp.rename(tmp, path)  # SFTP v3 rename refuses a raced-in target.
            finally:
                with suppress(OSError, EOFError):
                    self.sftp.remove(tmp)
        else:
            try:
                with open(tmp, "xb") as output, source.open("rb") as stream:
                    shutil.copyfileobj(stream, output, CHUNK)
                if info:
                    os.chmod(tmp, stat.S_IMODE(info.st_mode))
                self.check(relative, prior)
                if prior is None:
                    os.link(tmp, path)
                else:
                    os.replace(tmp, path)
            finally:
                Path(tmp).unlink(missing_ok=True)

    def check(self, relative, expected):
        self.guard(relative)
        if self.snapshot(relative, fresh=True) != expected:
            raise Changed("A project file changed during synchronization. Both sides will be checked again.")

    def apply(self, relative, before, after):
        if before == after:
            return
        self.check(relative, before)
        self._apply(relative, before, after)

    def _apply(self, relative, before, after):
        if before == after:
            return
        path = self.full(relative)
        if isinstance(before, dict) and isinstance(after, dict):
            for name in sorted(before.keys() | after.keys(), key=lambda n: (n not in after, n)):
                self.apply(posixpath.join(relative, name), before.get(name), after.get(name))
            return
        if blocked(before) or blocked(after):
            raise SSHError("A symbolic link or special file prevents replacing this directory.")
        if isinstance(before, dict):
            for name, entry in before.items():
                self.apply(posixpath.join(relative, name), entry, None)
            self.check(relative, {})
            try:
                self.sftp.rmdir(path) if self.sftp else os.rmdir(path)
            except OSError:
                if self.sftp and self.protected_shell(relative) is not None:
                    raise Changed("A remote folder gained excluded entries. Its contents will be checked again.")
                raise
            before = None
        elif before is not None and (after is None or isinstance(after, dict)):
            self.check(relative, before)
            if self.replace_existing:
                self.replace_existing(relative, before, None)
            else:
                os.unlink(path)
            before = None
        if isinstance(after, dict):
            self.guard(relative)
            self.sftp.mkdir(path) if self.sftp else os.mkdir(path)
            for name, entry in after.items():
                self.apply(posixpath.join(relative, name), None, entry)
        elif after is not None:
            self.replace_file(relative, before, after)


def active_children(node):
    """A special entry may never have its counterpart removed, or be followed."""
    if not isinstance(node, dict):
        return None if node == BLOCKED else node
    return {key: active_children(value) for key, value in node.items() if value != BLOCKED}


def subtree(node, path):
    for part in path.split("/"):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def put(root, path, node):
    parts = path.split("/")
    parent = root
    for name in parts[:-1]:
        parent = parent.setdefault(name, {})
    if node is None:
        parent.pop(parts[-1], None)
    else:
        parent[parts[-1]] = node


class Mirror:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.source = self.directory / "source"
        self.store = Store(self.directory / "objects")
        self.local = Tree(self.source, self.store)
        self.local.replace_existing = lambda path, before, after: self.replace(self.local, path, before, after)
        self.origin = read_json(self.directory / "origin.json")
        state = read_json(self.directory / "sync.json")
        self.base = state["base"]
        self.conflicts = state["conflicts"]
        self.last = state["lastSyncedAt"]
        self.notice = state.get("notice", "")
        self.remote = None
        self.audit_at = 0

    def save(self):
        write_json(self.directory / "sync.json", {"base": self.base, "conflicts": self.conflicts,
                                                  "lastSyncedAt": self.last, "notice": self.notice})

    def attach(self, sftp):
        path = self.origin["path"]
        if safe_absolute(sftp.normalize(path)) != path:
            raise SSHError("The saved SSH directory now points to another location.")
        self.remote = Tree(path, self.store, sftp)
        self.remote.replace_existing = lambda path, before, after: self.replace(self.remote, path, before, after)
        self.audit_at = 0

    def pending(self):
        local = self.local.snapshot()
        # Offline edits are retained by the ordinary worktree; content hashes are
        # taken only once per unchanged file stamp.
        return count_changes(active_children(local), self.base)

    def conflict(self, path, local, remote, *, manual=False, protected=False):
        previous = self.conflicts.get(path)
        if (previous and previous["local"] == local and previous["remote"] == remote
                and (not manual or previous.get("manual")) and previous.get("protected", False) == protected):
            return previous
        record = {"id": uuid.uuid4().hex, "path": path, "local": local, "remote": remote}
        if manual:
            record["manual"] = True
        if protected:
            record["protected"] = True
        archive = self.directory / "conflicts" / record["id"]
        archive.mkdir(mode=0o700, parents=True)
        self.store.preserve(local, archive / "local")
        self.store.preserve(remote, archive / "remote")
        write_json(archive / "record.json", record)
        self.conflicts[path] = record
        return record

    @property
    def transfer(self):
        # One remote writer per project. This file is durable before the first
        # rename and is outside both the writer's sources and the SFTP tree.
        return self.directory / "replacement.json"

    def replace(self, tree, relative, prior, wanted):
        tree.check(relative, prior)
        parent = posixpath.dirname(relative)
        token = TEMP_PREFIX + uuid.uuid4().hex
        staged = posixpath.join(parent, token + "-new" + SUFFIX) if wanted is not None else None
        backup = posixpath.join(parent, token + "-original" + SUFFIX)
        tx = {"path": relative, "new": staged, "backup": backup, "prior": prior, "wanted": wanted,
              "side": "local" if tree is self.local else "remote"}

        def phase(value):
            tx["phase"] = value
            write_json(self.transfer, tx)

        if self.transfer.exists():
            raise Changed("An interrupted replacement is being recovered.")
        if staged is not None:
            phase("staging")
            info = tree.stat(relative)
            output = tree.sftp.open(tree.full(staged), "wx") if tree.sftp else open(tree.full(staged), "xb")
            with output, (self.store.directory / wanted).open("rb") as data:
                shutil.copyfileobj(data, output, CHUNK)
            if info is not None:
                chmod = tree.sftp.chmod if tree.sftp else os.chmod
                chmod(tree.full(staged), stat.S_IMODE(info.st_mode))

        # Standard v3 RENAME refuses an existing destination. The old bytes
        # remain intact under a unique sibling name during the name change.
        phase("moving-original")
        tree.check(relative, prior)
        move = tree.sftp.rename if tree.sftp else os.rename
        move(tree.full(relative), tree.full(backup))
        try:
            tree.check(backup, prior)
        except Changed:
            self.recover_replacement()
            raise
        if staged is None:
            phase("deleting")
            self.recover_replacement()
            return
        phase("publishing")
        try:
            self.publish(tree, staged, relative)
        except OSError:
            # A re-created destination belongs to its writer. Do not replace
            # it, even if they put back exactly the previous file's content.
            self.recover_replacement()
            if relative in self.conflicts:
                raise Changed("Another writer re-created the destination during replacement.")
            raise
        self.recover_replacement()

    @staticmethod
    def publish(tree, src, dest):
        source, target = tree.full(src), tree.full(dest)
        if tree.sftp:
            tree.sftp.rename(source, target)
        else:
            os.link(source, target)  # Fail if another writer already claimed this name.
            os.unlink(source)

    def recover_local(self):
        if self.transfer.is_file() and read_json(self.transfer).get("side") == "local":
            self.recover_replacement()

    def recover_replacement(self):
        if not self.transfer.is_file():
            return
        tx = read_json(self.transfer)
        local_target = tx.get("side") == "local"
        tree = self.local if local_target else self.remote
        path, staged, backup = tx["path"], tx["new"], tx["backup"]
        try:
            tree.guard(path)
        except Changed:
            # A writer moved or replaced a whole ancestor. The reserved names
            # are no longer reachable safely. Leave them alone and let the
            # normal directory-level three-way merge account for the change.
            self.transfer.unlink()
            return
        new_exists = staged is not None and tree.stat(staged) is not None
        old = tree.snapshot(backup, fresh=True)
        current = tree.snapshot(path, fresh=True)
        linked = (not tree.sftp and new_exists and current is not None
                  and os.path.samefile(tree.full(staged), tree.full(path)))
        published = ((tx["phase"] == "publishing" and (not new_exists or linked))
                     or (tx["phase"] == "deleting" and old in (None, tx["prior"])))
        if blocked(old) or blocked(current):
            raise SSHError("A symbolic link or special file prevents recovering an interrupted replacement.")
        raced = (old is not None and current is not None and not linked and (new_exists or staged is None))
        if old is not None and current is None and not published:
            # No overwrite: if someone creates the name between this read
            # and RENAME, the backup and their new entry both survive.
            self.publish(tree, backup, path)
            current = tree.snapshot(path, fresh=True)
            old = None
        if published:
            # A lost acknowledgement after publishing has already advanced
            # the common version. A later offline edit can now build on it.
            put(self.base, path, tx["wanted"])
        expected = tx["wanted"] if published else tx["prior"]
        if raced or current != expected or (old is not None and old != tx["prior"]):
            if local_target:
                local = current
                remote = self.remote.snapshot(path, fresh=True) if self.remote else tx["wanted"]
            else:
                local, remote = self.local.snapshot(path, fresh=True), current
            record = self.conflict(path, local, remote, manual=True)
            archive = self.directory / "conflicts" / record["id"]
            displaced = "displaced-local" if local_target else "displaced-remote"
            for name, value in (("before-replacement", tx["prior"]), (displaced, old)):
                if value is not None and not (archive / name).exists():
                    self.store.preserve(value, archive / name)
        self.save()
        # The original, local draft and any extra remote version are accounted
        # for before recovery drops either of the reserved remote names.
        remove = tree.sftp.remove if tree.sftp else os.unlink
        if old is not None:
            tree.check(backup, old)
            remove(tree.full(backup))
        if new_exists:
            remove(tree.full(staged))
        self.transfer.unlink()
        if raced and path in self.conflicts:
            raise Changed("Another writer re-created the destination during synchronization.")

    def configure(self):
        builds = set(BUILD_FOLDERS)
        for tree in [self.local, self.remote]:
            if configured := tree.build_setting():
                builds.add(configured)
        self.local.build_dirs = self.remote.build_dirs = builds

    def sync(self, *, force=False):
        self.recover_replacement()
        self.configure()
        local = self.local.snapshot()
        audit = force or time.monotonic() >= self.audit_at
        remote = self.remote.snapshot(fresh=audit)
        if audit:
            self.audit_at = time.monotonic() + 45
        plans = []
        current_conflicts = {}

        def merge(path, base, left, right):
            if path and (left == BLOCKED or right == BLOCKED):
                return base
            if (path and isinstance(right, dict) and not isinstance(left, dict)
                    and left != base and self.remote.protected_shell(path) is not None):
                current_conflicts[path] = self.conflict(path, left, right, manual=True, protected=True)
                return base
            if left != right and self.conflicts.get(path, {}).get("manual"):
                current_conflicts[path] = self.conflict(path, left, right, manual=True)
                return base
            # Descend when both copies are directories (including an added
            # directory on each side). Independent edits to different children
            # merge even when their common parent changed on both machines.
            if isinstance(left, dict) and isinstance(right, dict) and (isinstance(base, dict) or base is None):
                children = {}
                old = base or {}
                for name in left.keys() | right.keys() | old.keys():
                    child = merge(posixpath.join(path, name), old.get(name), left.get(name), right.get(name))
                    if child is not None:
                        children[name] = child
                return children
            if left == right:
                return active_children(left)
            if not isinstance(base, dict) and left is None and isinstance(right, dict):
                right = active_children(right)
            if not isinstance(base, dict) and right is None and isinstance(left, dict):
                left = active_children(left)
            if blocked(left) or blocked(right):
                return base
            if left != base and right != base:
                current_conflicts[path] = self.conflict(path, left, right)
                return base
            if left == base:
                plans.append((self.local, path, left, right))
                return right
            plans.append((self.remote, path, right, left))
            return left

        newbase = merge("", self.base, local, remote)
        # A conflict over a whole folder supersedes its descendants. Rebuild
        # the live set from this tree; every previous snapshot stays archived.
        self.conflicts = current_conflicts
        try:
            for target, path, prior, wanted in sorted(plans, key=lambda item: (item[3] is None, item[1])):
                target.apply(path, prior, wanted)
        except BaseException:
            # Preserve conflict records even if an unrelated file failed.
            self.save()
            raise
        previous = self.base
        self.base = newbase
        # Persist a completion time, but avoid forcing an fsync on every quiet poll.
        now = time.time()
        if previous != self.base or plans or self.conflicts or now - (self.last or 0) >= 30:
            self.last = now
        self.save()
        self.store.collect(local, remote)
        return len(plans)

    def resolve(self, conflict_id, choose):
        self.recover_replacement()
        record = next((item for item in self.conflicts.values() if item["id"] == conflict_id), None)
        if not record:
            raise Changed("This conflict is no longer current. Refresh the sync status.")
        path = record["path"]
        self.local.guard(path)
        self.remote.guard(path)
        local = self.local.snapshot(path, fresh=True)
        remote = self.remote.snapshot(path, fresh=True)
        if local != record["local"] or remote != record["remote"]:
            raise Changed("This file changed again. Review the newest versions before choosing.")
        target, before, wanted = (self.remote, remote, local) if choose == "local" else (self.local, local, remote)
        shell = self.remote.protected_shell(path) if choose == "local" and isinstance(remote, dict) else None
        if shell is not None and not isinstance(local, dict):
            if local is not None:
                raise Changed("This remote folder contains excluded entries. Move them on the host before replacing the folder with a file.")
            target.apply(path, before, shell)
            wanted = active_children(shell)
            self.local.apply(path, local, wanted)
            self.notice = f"Kept the remote folder {path} and its excluded entries. Only synced contents were removed."
        else:
            target.apply(path, before, wanted)
        put(self.base, path, wanted)
        self.conflicts = {key: item for key, item in self.conflicts.items()
                          if key != path and not key.startswith(path + "/")}
        self.last = time.time()
        self.save()
        return str(self.directory / "conflicts" / conflict_id)

    def status(self, project_id, state, pending, message=""):
        conflicts = []
        for record in sorted(self.conflicts.values(), key=lambda r: r["path"]):
            entry = {"id": record["id"], "path": record["path"]}
            for side in ("local", "remote"):
                entry[side + "Kind"] = kind(record[side])
                if entry[side + "Kind"] == "file":
                    entry[side + "Url"] = f"/api/projects/{project_id}/ssh-sync/conflicts/{record['id']}/{side}"
            conflicts.append(entry)
        result = {"state": state, "pending": pending, "conflicts": conflicts, "lastSyncedAt": self.last}
        protected = next((item["path"] for item in self.conflicts.values() if item.get("protected")), "")
        if protected and not message:
            message = (f"Remote folder {protected} contains excluded entries. Keeping the local deletion removes "
                       "only synced contents and preserves the folder. Keeping the remote version restores the local folder.")
        if message or self.notice:
            result["message"] = message or self.notice
        return result


def import_project_with_path(sftp, alias, selected, *, scope: str = "") -> tuple[Path, str]:
    path = safe_absolute(sftp.normalize(selected))
    if not stat.S_ISDIR(sftp.lstat(path).st_mode):
        raise SSHError("Select a remote directory.")
    target = sshpaths.directory_for(alias, path, scope=scope)
    if (target / "origin.json").is_file():
        return target / "source", path
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".import-", dir=target.parent) as temp:
        stage = Path(temp) / "project"
        stage.mkdir(mode=0o700)
        source = stage / "source"
        source.mkdir(mode=0o700)
        write_json(stage / "origin.json", {"alias": alias, "path": path})
        write_json(stage / "sync.json", {"base": {}, "conflicts": {}, "lastSyncedAt": None})
        mirror = Mirror(stage)
        mirror.attach(sftp)
        mirror.sync(force=True)
        try:
            stage.rename(target)
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST) or not (target / "origin.json").is_file():
                raise
    return target / "source", path


def import_project(sftp, alias, selected, *, scope: str = ""):
    root, _path = import_project_with_path(sftp, alias, selected, scope=scope)
    return root
