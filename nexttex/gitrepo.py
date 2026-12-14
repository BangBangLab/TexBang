"""Just enough git to back a writing project up without leaving the browser.

This is deliberately not a git client.  A thesis needs four things -- see
what changed, commit it, send it somewhere safe, and pull it back on another
machine -- and every one of those is a single command.  Branching, merging
and history rewriting stay in the terminal, where the tools are better and
the mistakes are recoverable.
"""

from __future__ import annotations

import contextlib
import difflib
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from .atomic import write_atomically

TIMEOUT = 120

# Reaching the network gets its own, much shorter limit.  A fetch with no
# route to the remote hangs for the whole of `TIMEOUT`, and the caller is
# a screen the writer is waiting to look at.
FETCH_TIMEOUT = 10


class GitError(RuntimeError):
    """A git command failed; the message is what git said."""


def _environment(root: Path | None = None, *, isolate_host_auth: bool = False) -> dict[str, str]:
    """A deliberately small environment for git, and what has to be in it.

    Built from nothing rather than inherited, so a writer's own git config
    variables and credential helpers cannot change what this app does. The
    four things below are the ones that being absent actually breaks.

    `GIT_TERMINAL_PROMPT` and `GIT_ASKPASS` stop git waiting for a password
    nobody will ever see on a headless machine.

    `LC_ALL` is set rather than left out. The parsing below reads git's
    English, and an empty environment happened to give it English by
    accident; stating it means a machine that starts passing a locale
    through cannot quietly break the parsing.

    The ssh agent's socket, because without it a project with an `ssh://`
    or `git@` remote cannot push at all: git finds no key, cannot ask for a
    passphrase either, and the writer is told authentication failed by an
    app that never gave their agent a chance to answer.

    `SystemRoot`, because on Windows the socket stack will not initialise
    without it and every name lookup then fails. What that looked like from
    the outside was a laptop whose update check said "Could not resolve
    host: github.com", persistently and across restarts, while `git
    ls-remote` from a shell on the same machine over the same URL worked
    perfectly. It was diagnosed by running this builder verbatim and
    varying one variable: with `SystemRoot` the lookup succeeds, with
    `SystemDrive` instead of it the lookup fails, so it is that one name
    and not a general shortage of environment. Passed unconditionally: it
    does not exist on POSIX, so there is nothing to guard against.
    """
    environment = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(Path.home()),
        "LC_ALL": "C",
    }
    if root is not None:
        # An uninitialised paper may live inside the OmniTex source checkout.
        # Address its own git directory (or worktree gitfile) explicitly.
        environment["GIT_DIR"] = str(root.resolve() / ".git")
    if isolate_host_auth:
        environment["GIT_SSH_COMMAND"] = "ssh -F /dev/null -o IdentitiesOnly=yes -o BatchMode=yes"
        if os.environ.get("SystemRoot"):
            environment["SystemRoot"] = os.environ["SystemRoot"]
    else:
        for passed in ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "SystemRoot"):
            if os.environ.get(passed):
                environment[passed] = os.environ[passed]
    return environment


_SAFE_GIT_CONFIG_ARGS: tuple[str, ...] = (
    "-c", "core.fsmonitor=false",
    "-c", f"core.hooksPath={os.devnull}",
    "-c", f"core.attributesFile={os.devnull}",
    "-c", "protocol.file.allow=never",
    "-c", "core.symlinks=false",
)


_THREAD_STATE = threading.local()


@contextlib.contextmanager
def _host_auth_isolation(enabled: bool):
    prev = getattr(_THREAD_STATE, "isolate_host_auth", False)
    _THREAD_STATE.isolate_host_auth = bool(enabled)
    try:
        yield
    finally:
        _THREAD_STATE.isolate_host_auth = prev


def run_git_raw(
    root: Path | None,
    *arguments: str,
    timeout: int = TIMEOUT,
    input_bytes: bytes | None = None,
    isolate_host_auth: bool | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run git with hardened config args and a minimal environment, returning raw bytes."""
    effective_isolate = (
        bool(getattr(_THREAD_STATE, "isolate_host_auth", False))
        if isolate_host_auth is None
        else bool(isolate_host_auth)
    )
    return subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_ARGS, *arguments],
        cwd=cwd if cwd is not None else root,
        capture_output=True,
        input=input_bytes,
        timeout=timeout,
        # Never let git stop for a password prompt: on a headless server
        # nobody would ever see it, and the request would simply hang.
        env=_environment(root, isolate_host_auth=effective_isolate),
    )


def _run(
    root: Path,
    *arguments: str,
    timeout: int = TIMEOUT,
    isolate_host_auth: bool | None = None,
) -> str:
    try:
        result = run_git_raw(
            root, *arguments, timeout=timeout, isolate_host_auth=isolate_host_auth,
        )
    except subprocess.TimeoutExpired:
        raise GitError("git took too long and was stopped")
    except OSError as error:
        raise GitError(f"could not run git: {error}")
    stdout = result.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
    stderr = result.stderr.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if result.returncode != 0:
        raise GitError(said_by(stderr or stdout or "", "git failed"))
    return stdout


def said_by(output: str, fallback: str) -> str:
    """The one line of a command's output worth showing somebody.

    The last line was taken for a long time, on the reasoning that git
    prints its progress first and its complaint last.  That holds for a
    push and fails for exactly the case somebody meets when their remote
    is wrong, because git says this:

        fatal: 'C:/Users/daksh/test' does not appear to be a git repository
        fatal: Could not read from remote repository.

        Please make sure you have the correct access rights
        and the repository exists.

    and the last line of it is "and the repository exists.", a fragment
    beginning with "and" that names nothing.  The update footer showed
    precisely that to a writer whose remote was unreachable, with the
    diagnosis thrown away before it ever left the server.  Seen on a real
    install on 23 September 2026.

    So: the first line git marked as the failure, which is its own
    convention for the sentence that matters, and the last non-empty line
    otherwise, which is what everything written against the old behaviour
    expects.
    """
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    if not lines:
        return fallback
    for line in lines:
        if line.startswith("fatal:") or line.startswith("error:"):
            return line
    return lines[-1]


@dataclass
class Status:
    repository: bool
    branch: str = ""
    ahead: int = 0
    behind: int = 0
    remote: str = ""
    changes: list[dict] | None = None
    detail: str = ""
    #: A merge started in a terminal and not finished, and the paths it
    #: left in conflict. `git add -A` marks a conflicted file resolved
    #: whatever it holds, so the drawer's commit wrote the markers into
    #: the manuscript (Q-023); the drawer says so and does not commit.
    merging: bool = False
    conflicts: list[str] | None = None
    #: The commit a detached head is at, short, and "" on a branch. The
    #: status header says "HEAD (no branch)" there, which the drawer showed
    #: as the branch's name (Q-024).
    detached: str = ""

    def as_dict(self) -> dict:
        return {
            "repository": self.repository,
            "branch": self.branch,
            "merging": self.merging,
            "conflicts": self.conflicts or [],
            "detached": self.detached,
            "ahead": self.ahead,
            "behind": self.behind,
            "remote": self.remote,
            "changes": self.changes or [],
            "detail": self.detail,
        }


def fetch(root: Path, timeout: int = FETCH_TIMEOUT) -> None:
    """Bring the remote-tracking refs up to date, and nothing else.

    `status` reports how far behind the local tracking ref says it is,
    which is a fact about the last fetch rather than about the remote.
    Asking whether an update exists means asking the remote first.
    """
    _run(root, "fetch", "--quiet", timeout=timeout)


def status(root: Path) -> Status:
    if not (root / ".git").exists():
        return Status(repository=False)
    try:
        # `-z` rather than the default. Without it git quotes any path
        # that is not plain ASCII, so `café.tex` came back as
        # `"caf\303\251.tex"` and a rename came back as one field reading
        # `old -> new`: the panel showed the escape sequence, and clicking
        # the row opened nothing, because no such file exists.
        raw = _run(root, "status", "--porcelain=v1", "-z", "--branch", timeout=30)
    except GitError as error:
        return Status(repository=True, detail=str(error))

    branch = ""
    ahead = behind = 0
    changes: list[dict] = []
    # NUL separated, and a rename or a copy spends a second field on the
    # name it had before, which is why this is an index rather than a loop
    # over the whole list.
    fields = [field for field in raw.split("\0") if field]
    at = 0
    while at < len(fields):
        line = fields[at]
        at += 1
        if line.startswith("## "):
            head = line[3:]
            branch = head.split("...")[0].strip()
            if branch.startswith("HEAD (no branch)"):
                branch = ""
            if match := re.search(r"ahead (\d+)", head):
                ahead = int(match.group(1))
            if match := re.search(r"behind (\d+)", head):
                behind = int(match.group(1))
            continue
        if len(line) <= 3:
            continue
        state = line[:2].strip() or "?"
        change: dict = {"state": state, "path": line[3:]}
        if state and state[0] in {"R", "C"} and at < len(fields):
            change["from"] = fields[at]
            at += 1
        changes.append(change)

    remote = ""
    try:
        remote = _run(root, "remote", "get-url", "origin", timeout=15).strip()
    except GitError:
        pass
    # A URL can carry a token if someone pasted one in; never send it back.
    remote = re.sub(r"//[^/@]*@", "//", remote)
    detached = ""
    if not branch:
        try:
            detached = _run(root, "rev-parse", "--short", "HEAD", timeout=15).strip()
        except GitError:
            detached = ""
    return Status(
        True, branch, ahead, behind, remote, changes,
        merging=_merging(root), conflicts=_conflicted(changes), detached=detached,
    )


#: The two-letter states `git status` gives a path a merge left unmerged.
UNMERGED = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}


def _conflicted(changes: list[dict]) -> list[str]:
    return [change["path"] for change in changes if change.get("state") in UNMERGED]


def _merging(root: Path) -> bool:
    """Whether a merge is in progress, which `MERGE_HEAD` says. Asked of
    git for the directory, since a worktree keeps it somewhere else."""
    try:
        where = _run(root, "rev-parse", "--git-path", "MERGE_HEAD", timeout=15).strip()
    except GitError:
        return False
    target = Path(where)
    return (target if target.is_absolute() else root / target).exists()


def diff(root: Path, relative: str) -> str:
    """The patch for one file, as a unified diff.

    "See what changed" has been one of the four git buttons since the
    README named them, and what it showed was a status letter and a path.
    This is the rest of the promise.

    Against `HEAD` rather than against the index, so a change that has been
    staged and one that has not both show: the panel has no notion of the
    index and a writer who has never typed `git add` should not be shown an
    empty patch for a file the panel itself says is modified. A file git
    has never seen prints nothing under `git diff`, so its patch is built
    here instead, every line an addition, which is what it is.

    The `--` before the path is not decoration: without it a file named
    `--output` is an option.
    """
    if not (root / ".git").exists():
        return ""
    tracked = True
    for change in status(root).changes or []:
        if change.get("path") == relative and str(change.get("state", "")).startswith("?"):
            tracked = False
            break
    if not tracked:
        try:
            lines = (root / relative).read_text(encoding="utf-8").splitlines(
                keepends=True)
        except (OSError, UnicodeDecodeError):
            return ""
        return "".join(difflib.unified_diff(
            [], lines, fromfile="/dev/null", tofile=relative,
        ))
    try:
        return _run(root, "diff", "--no-ext-diff", "HEAD", "--", relative, timeout=30)
    except GitError:
        # A repository with no commit yet has no HEAD to diff against, and
        # git says so with a non-zero exit. The index is the only other
        # side there is.
        try:
            return _run(root, "diff", "--", relative, timeout=30)
        except GitError:
            return ""


def commit(root: Path, message: str) -> str:
    if not message.strip():
        raise GitError("a commit needs a message")
    # Refused before `git add -A`, which would mark every conflicted file
    # resolved whatever it holds and commit the markers (Q-023).
    if _merging(root):
        stuck = _conflicted(status(root).changes or [])
        if stuck:
            raise GitError(
                "a merge is in progress and " + ", ".join(stuck[:3])
                + (" and more" if len(stuck) > 3 else "")
                + (" still has" if len(stuck) == 1 else " still have")
                + " conflicts; finish the merge in a terminal first"
            )
    _run(root, "add", "-A")
    try:
        return _run(root, "commit", "-m", message)
    except GitError as error:
        if "nothing to commit" in str(error):
            raise GitError("nothing has changed since the last commit")
        raise


def push(root: Path, *, isolate_host_auth: bool = False) -> str:
    branch = _run(root, "rev-parse", "--abbrev-ref", "HEAD", isolate_host_auth=isolate_host_auth).strip()
    try:
        return _run(root, "push", "origin", branch, isolate_host_auth=isolate_host_auth)
    except GitError as error:
        if "no upstream" in str(error) or "does not appear" in str(error):
            return _run(root, "push", "--set-upstream", "origin", branch, isolate_host_auth=isolate_host_auth)
        raise


def pull(root: Path, *, isolate_host_auth: bool = False) -> str:
    return _run(root, "pull", "--ff-only", isolate_host_auth=isolate_host_auth)


def initialise(root: Path, ignore: str = "") -> None:
    """Make a repository, with a first commit, if there is not one already."""
    contents = (
        ignore
        or (
            "build/\n.nexttex/\n.agents/\n.claude/\n.nexttex-preview*\n"
            "*.aux\n*.log\n*.out\n*.synctex.gz\n*.bbl\n*.bcf\n"
        )
    )
    gitignore = root / ".gitignore"
    if (root / ".git").exists():
        # A repository the writer made themselves, before NextTex saw the
        # project. Ensure generated build, state, and harness sync folders are
        # ignored without replacing existing user entries.
        if not gitignore.exists():
            gitignore.write_text(contents, encoding="utf-8")
        elif "build/" not in gitignore.read_text(encoding="utf-8"):
            existing = gitignore.read_text(encoding="utf-8")
            joiner = "" if existing.endswith("\n") else "\n"
            gitignore.write_text(
                existing + joiner + "\n# What NextTex generates\n" + contents,
                encoding="utf-8",
            )
        return
    _run(root, "init", "-b", "main")
    if not gitignore.exists():
        gitignore.write_text(contents, encoding="utf-8")
    _run(root, "add", "-A")
    _run(root, *_who(root), "commit", "-m", "Start this writing project")


#: What keeps NextTex's preview stand-ins out of git: one per document,
#: `.nexttex-preview-<document>.tex`, where an older NextTex wrote one file
#: and an ignore line naming it alone.
PREVIEW_IGNORE = ".nexttex-preview*"
LEGACY_PREVIEW_IGNORE = ".nexttex-preview.tex"


def stop_tracking(root: Path, relative: str) -> None:
    """Take one of NextTex's own files out of the repository, keeping it on
    disk, and make sure the ignore file keeps it and its kind out.

    The thesis tracked `.nexttex-preview-main.tex`, so its git panel always
    showed it changed, and its `.gitignore` named only the older single
    file.  The caller has checked the path is one of NextTex's own."""
    _run(root, "rm", "--cached", "--quiet", "--", relative)
    gitignore = root / ".gitignore"
    try:
        existing = gitignore.read_text(encoding="utf-8")
    except OSError:
        existing = ""
    lines = existing.splitlines()
    if PREVIEW_IGNORE in (line.strip() for line in lines):
        return
    kept = [line for line in lines if line.strip() != LEGACY_PREVIEW_IGNORE]
    kept.append(PREVIEW_IGNORE)
    gitignore.write_text("\n".join(kept) + "\n", encoding="utf-8")


def _who(root: Path) -> list[str]:
    """A name to commit under, only when git cannot find one itself.

    "Just keep versions here" is a button for somebody who does not use git
    and has therefore never run `git config --global user.name`. On such a
    machine the first commit fails outright with "empty ident name", and
    what they see is a button that does nothing and an error about a tool
    they were not using.

    Asked of git rather than read out of the config, because git will build
    an identity from the account's own details when the config is silent,
    and a check on `user.name` alone would override a perfectly good name
    it was about to invent. `-c` rather than the environment for the same
    reason from the other side: this has to lose to whatever the writer has
    set, and `GIT_AUTHOR_NAME` would win.
    """
    try:
        _run(root, "var", "GIT_COMMITTER_IDENT")
    except GitError:
        return ["-c", "user.name=NextTex", "-c", "user.email=nexttex@localhost"]
    return []


# How long an answer from `gh auth status` is believed. The Git drawer's
# route is asked after every build, and the command asks GitHub whether its
# token is still good: 379 ms and a request to github.com per build, for an
# answer that changes when somebody signs in or out in a terminal. A yes is
# kept for ten minutes. A no is kept for half a minute, so somebody who has
# just run `gh auth login` sees the drawer notice before they wonder why.
GH_KNOWN_FOR = 600.0
GH_UNKNOWN_FOR = 30.0
_gh_answer: tuple[float, tuple[bool, str]] | None = None


def gh_available() -> tuple[bool, str]:
    """Is the GitHub CLI here and signed in?"""
    global _gh_answer
    import time

    now = time.monotonic()
    if _gh_answer is not None:
        at, answer = _gh_answer
        if now - at < (GH_KNOWN_FOR if answer[0] else GH_UNKNOWN_FOR):
            return answer
    answer = _ask_gh()
    _gh_answer = (now, answer)
    return answer


def forget_gh() -> None:
    """Ask again next time, because something here has just used it."""
    global _gh_answer
    _gh_answer = None


def _ask_gh() -> tuple[bool, str]:
    import shutil

    if not shutil.which("gh"):
        return False, "The GitHub CLI is not installed."
    result = subprocess.run(
        ["gh", "auth", "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20
    )
    if result.returncode != 0:
        return False, "The GitHub CLI is installed but not signed in."
    return True, ""


def create_github(root: Path, name: str, private: bool = True) -> str:
    """Make the repository on GitHub and push this project into it."""
    ready, reason = gh_available()
    if not ready:
        raise GitError(reason)
    initialise(root)
    visibility = "--private" if private else "--public"
    try:
        _run(root, "remote", "get-url", "origin", timeout=15)
        has_remote = True
    except GitError:
        has_remote = False
    if has_remote:
        raise GitError("this project already has an origin remote")
    # A repository name is typed by a person into a field, so it is checked
    # rather than trusted: `gh` has no `--` to hide behind here, since the
    # name is a positional among other options.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name):
        raise GitError(
            "a repository name may only hold letters, digits, dot, dash and "
            "underscore, and may not begin with a dash"
        )
    result = subprocess.run(
        ["gh", "repo", "create", name, visibility, "--source", ".",
         "--remote", "origin", "--push"],
        cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
    )
    if result.returncode != 0:
        # A remembered yes may be what let this through, and a token that
        # has lapsed since is the likeliest reason it failed.
        forget_gh()
        message = (result.stderr or result.stdout).strip()
        raise GitError(said_by(message, "gh failed"))
    return _run(root, "remote", "get-url", "origin", timeout=15).strip()


#: A clone reaches the network and copies a history, which on a large
#: repository over a slow link is minutes; `TIMEOUT` is for a command on
#: a folder that is already here.
CLONE_TIMEOUT = 600


def _strip_unsafe_cloned_entries(into: Path) -> None:
    """Remove any symlinks or control files (outside `.git/`) after cloning."""
    from .project import is_control_path

    for dirpath, dirnames, filenames in os.walk(into, topdown=True, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(into)
        if rel_dir.parts and rel_dir.parts[0] == ".git":
            dirnames[:] = []
            continue
        kept_dirs: list[str] = []
        for dname in dirnames:
            child = here / dname
            if dname == ".git" and rel_dir == Path("."):
                continue
            rel = child.relative_to(into).as_posix()
            if child.is_symlink():
                child.unlink(missing_ok=True)
                continue
            if is_control_path(rel):
                shutil.rmtree(child, ignore_errors=True)
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs
        for fname in filenames:
            child = here / fname
            rel = child.relative_to(into).as_posix()
            if child.is_symlink() or is_control_path(rel):
                child.unlink(missing_ok=True)


_SAFE_REMOTE_URL_RE = re.compile(r"^(?:https?://[^\s\r\n]+|ssh://[^\s\r\n]+|git@[^\s\r\n:]+:[^\s\r\n]+)$")
_SAFE_CLONE_URL_RE = re.compile(
    r"^(?:(?:https?|ssh|git)://[^\s\r\n]+|[A-Za-z0-9._-]+@[^\s\r\n:]+:[^\s\r\n]+)$"
)


def validate_remote_url(
    url: str,
    *,
    isolate_host_auth: bool = False,
    allow_git_scheme: bool = False,
) -> str:
    """Validate and normalize a git remote URL for clone or remote attachment."""
    clean_url = (url or "").strip()
    if not clean_url or any(ch in clean_url for ch in ("\r", "\n", "\x00")) or clean_url.startswith("-"):
        raise GitError("invalid repository URL")
    pattern = _SAFE_CLONE_URL_RE if allow_git_scheme else _SAFE_REMOTE_URL_RE
    if not pattern.match(clean_url):
        raise GitError("remote URL must use https://, http://, or ssh://")
    if isolate_host_auth and not re.match(r"^https?://", clean_url, re.IGNORECASE):
        raise GitError("only https:// or http:// repository URLs are allowed in multi-user mode")
    return clean_url


def clone(
    url: str,
    into: Path,
    timeout: int = CLONE_TIMEOUT,
    *,
    isolate_host_auth: bool = False,
) -> None:
    """Clone `url` into `into`, an existing empty folder.

    The caller has held the URL to the transports that reach a host, so
    `file://`, a bare path and `ext::` never get here; `--` still goes
    before it, since a value from a form must not be read as an option,
    and `protocol.file.allow=never` + `core.symlinks=false` are set so
    nothing the clone reads can pull local files or plant symlinks.
    """
    clean_url = validate_remote_url(
        url, isolate_host_auth=isolate_host_auth, allow_git_scheme=True,
    )
    with _host_auth_isolation(isolate_host_auth):
        _run(
            into,
            "-c",
            "protocol.file.allow=never",
            "clone",
            "--",
            clean_url,
            ".",
            timeout=timeout,
        )
    _strip_unsafe_cloned_entries(into)


def attach_remote(
    root: Path,
    url: str,
    token: str = "",
    *,
    isolate_credentials: bool = False,
    credential_store: Path | None = None,
) -> str:
    """Point this project at an existing repository.

    A token, if given, is stored in a 0600 credential file rather than in the
    remote URL, so it never appears in `git remote -v` or in a log line.
    In multi-user mode (`isolate_credentials=True`), credentials are stored
    in `credential_store` (outside the project sandbox when provided by the
    server, or `.git/.texbang-credentials` as a fallback) rather than the
    shared host `~/.git-credentials`, and SSH remotes using host keys are refused.
    """
    clean_url = validate_remote_url(url, isolate_host_auth=isolate_credentials)

    initialise(root)
    if token:
        if any(ch in token for ch in ("\r", "\n", "\x00", "@")):
            raise GitError("invalid characters in access token")
        match = re.match(r"^https://([^/@\s]+)/(.+)$", clean_url)
        if not match:
            raise GitError("a token can only be used with an https:// URL")
        host = match.group(1)
        line = f"https://x-access-token:{token}@{host}\n"
        if isolate_credentials:
            store = (
                credential_store.resolve()
                if credential_store is not None
                else root.resolve() / ".git" / ".texbang-credentials"
            )
            store.parent.mkdir(parents=True, exist_ok=True)
            write_atomically(store, line, mode=0o600)
            _run(root, "config", "credential.helper", f"store --file={store}")
        else:
            store = Path.home() / ".git-credentials"
            existing = store.read_text(encoding="utf-8") if store.exists() else ""
            if line not in existing:
                write_atomically(store, existing + line, mode=0o600)
            _run(root, "config", "credential.helper", "store")
    try:
        _run(root, "remote", "remove", "origin", timeout=15)
    except GitError:
        pass
    # `--` first: a URL beginning with a dash is otherwise read by git as an
    # option rather than as a remote, and this value comes from a form.
    _run(root, "remote", "add", "origin", "--", clean_url)
    return clean_url


def head_text(root: Path, relative: str) -> str | None:
    """What `HEAD` holds for a tracked file, or None.

    None for a repository with no commit, an untracked path, a binary, or
    a path that is not a plain relative one: the path sits inside the one
    argument `HEAD:<path>`, so `--` cannot fence it, and a leading dash or
    a `..` is refused here rather than handed to git.
    """
    if not (root / ".git").exists():
        return None
    parts = Path(relative).parts
    if (
        not parts or Path(relative).is_absolute() or ".." in parts
        or relative.startswith("-") or ":" in relative
    ):
        return None
    try:
        result = run_git_raw(root, "show", f"HEAD:{Path(*parts).as_posix()}", timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    try:
        text = result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # As `Path.read_text` would give it: a repository that stores CRLF would
    # otherwise differ from the working copy on every line, and a merge
    # against it would see both sides changing everything.
    return text.replace("\r\n", "\n")


def merge_three(root: Path, base: str, mine: str, theirs: str) -> tuple[str, int]:
    """`git merge-file`, on three texts, outside the project.

    Returns the merged text and the number of conflicts. With conflicts
    the text carries git's markers, which a caller into a shared `.tex`
    must not write; the count is the exit status, which `git merge-file`
    uses for the number of conflicts up to 127 and for an error above.
    """
    with tempfile.TemporaryDirectory(prefix="nexttex-merge-") as scratch:
        where = Path(scratch)
        for name, text in (("base", base), ("mine", mine), ("theirs", theirs)):
            # Bytes, not text: written in text mode on Windows these went
            # to disk with CRLF, git merged CRLF, and the merged text
            # carried `\r\n` into a shared document that had never held
            # a carriage return. The projection then wrote `\r\r\n`, read
            # it back as two newlines, and folded that in as an edit made
            # outside; the desktop ended up with a blank line after every
            # line of the file.
            (where / name).write_bytes(text.encode("utf-8"))
        try:
            result = run_git_raw(
                None,
                "merge-file", "-p", "-L", "yours", "-L", "before",
                "-L", "shared", "mine", "base", "theirs",
                cwd=where, timeout=30,
            )
        except subprocess.TimeoutExpired:
            raise GitError("git took too long and was stopped")
        except OSError as error:
            raise GitError(f"could not run git: {error}")
    if result.returncode < 0 or result.returncode >= 128:
        message = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise GitError(said_by(message, "git merge-file failed"))
    merged = result.stdout.decode("utf-8", "replace")
    # And the same on the way out, whatever git did with the endings.
    return merged.replace("\r\n", "\n"), result.returncode


# -- reading history ----------------------------------------------------------
#
# Reading is not one of the four operations: nothing below changes the
# repository. The drawer lists the commits, a commit opens to its patch,
# and the line under the caret says which commit last touched it.

#: How many commits the drawer lists; a thesis's whole history is rarely
#: more, and the rest is a terminal's job.
LOG_LIMIT = 100
#: How much of one commit's patch is sent: a commit that added a dataset
#: is megabytes nobody reads in a drawer.
SHOW_LIMIT = 400_000
SHA = re.compile(r"[0-9a-f]{7,40}")
_FIELD, _RECORD = "\x1f", "\x1e"


def _me(root: Path) -> str:
    """The email git would commit under here, lower-cased, or ""."""
    try:
        ident = _run(root, "var", "GIT_COMMITTER_IDENT", timeout=10)
    except GitError:
        return ""
    found = re.search(r"<([^>]*)>", ident)
    return found.group(1).strip().lower() if found else ""


def log(root: Path, limit: int = LOG_LIMIT) -> list[dict]:
    """The newest commits on the current branch, newest first: hash, short
    hash, subject, author, whether the author is this machine's git
    identity, and when, in Unix seconds. A repository with no commit yet
    has an empty history, not an error."""
    if not (root / ".git").exists():
        return []
    fields = _FIELD.join(["%H", "%h", "%s", "%an", "%ae", "%at"])
    try:
        out = _run(root, "log", f"-n{max(1, int(limit))}", f"--format={fields}{_RECORD}", timeout=30)
    except GitError:
        return []
    me = _me(root)
    rows = []
    for record in out.split(_RECORD):
        parts = record.strip("\n").split(_FIELD)
        if len(parts) != 6:
            continue
        sha, short, subject, author, email, when = parts
        rows.append({
            "sha": sha, "short": short, "subject": subject, "author": author,
            "mine": bool(me) and email.strip().lower() == me,
            "when": int(when) if when.isdigit() else 0,
        })
    return rows


def show(root: Path, sha: str) -> str:
    """One commit's patch, without its header, cut at `SHOW_LIMIT`. The
    hash is checked for its shape before git sees it, so nothing that
    reads as an option or a range reaches the command line."""
    if not SHA.fullmatch(sha or ""):
        raise GitError("that is not a commit")
    out = _run(root, "show", "--no-color", "--format=", "--patch", sha, "--", timeout=30)
    if len(out) > SHOW_LIMIT:
        cut = out.rfind("\n", 0, SHOW_LIMIT)
        out = out[: cut if cut > 0 else SHOW_LIMIT] + "\n"
    return out


def blame(root: Path, relative: str, line: int, contents: str | None = None) -> dict | None:
    """Which commit last touched one line: its hash, subject, author and
    when, or `{"uncommitted": True}` for a line no commit has. None for a
    path that is not tracked or not a plain relative one, or a line past
    the end.

    `contents` is the file as the editor holds it, handed to git on stdin
    with `--contents -`, so the answer is about the line on screen even
    before the save reaches disk, and a line typed since the last commit
    is the uncommitted one it is.
    """
    if not (root / ".git").exists() or line < 1:
        return None
    parts = Path(relative).parts
    if (
        not parts or Path(relative).is_absolute() or ".." in parts
        or relative.startswith("-")
    ):
        return None
    argv = ["blame", "--porcelain", "-L", f"{line},{line}"]
    if contents is not None:
        argv += ["--contents", "-"]
    argv += ["--", Path(*parts).as_posix()]
    try:
        result = run_git_raw(
            root, *argv, timeout=30,
            input_bytes=(contents or "").encode("utf-8") if contents is not None else None,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    lines = result.stdout.decode("utf-8", errors="replace").splitlines()
    if not lines:
        return None
    sha = lines[0].split(" ", 1)[0]
    if set(sha) == {"0"}:
        return {"uncommitted": True, "line": line}
    info: dict[str, str] = {}
    for row in lines[1:]:
        if row.startswith("\t"):
            break
        key, _, value = row.partition(" ")
        info[key] = value
    me = _me(root)
    email = info.get("author-mail", "").strip("<>").lower()
    when = info.get("author-time", "0")
    return {
        "uncommitted": False, "line": line, "sha": sha, "short": sha[:7],
        "subject": info.get("summary", ""), "author": info.get("author", ""),
        "mine": bool(me) and email == me,
        "when": int(when) if when.isdigit() else 0,
    }
