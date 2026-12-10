"""What has to hold on a machine that is not this one.

NextTex is developed on Linux and released for three platforms, so the
things that would break elsewhere are the things nobody here will notice.
These are the ones that can be checked without the other machine.
"""

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Modules that do not exist on Windows.  Importing one at the top of a
# module means the whole server fails to start there rather than one
# feature being unavailable.
POSIX_ONLY = {"fcntl", "pty", "termios", "grp", "pwd", "resource", "tty"}

# Whose machine this was written on.  Split so the test file itself does
# not contain the string it is looking for.
USER = "dakshi" + "tha"


def python_sources() -> list[Path]:
    paths = [
        path
        for folder in ("nexttex", "server", "texbang")
        for path in (ROOT / folder).rglob("*.py")
        if "vendor" not in path.parts
    ]
    cli = ROOT / "texbang_cli.py"
    if cli.is_file():
        paths.append(cli)
    return paths


def test_no_posix_only_module_is_imported_at_module_level():
    """`import pty` at the top of claude_auth used to be enough to stop
    NextTex starting on Windows -- not the sign-in, the whole server."""
    offenders = []
    for path in python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            # Only module level: an import inside a function or a try/except
            # is a deliberate, guarded one.
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if getattr(node, "col_offset", 0) != 0:
                continue
            names = (
                [alias.name.split(".")[0] for alias in node.names]
                if isinstance(node, ast.Import)
                else [(node.module or "").split(".")[0]]
            )
            for name in names:
                if name in POSIX_ONLY:
                    offenders.append(f"{path.relative_to(ROOT)}: {name}")
    assert not offenders, "\n".join(offenders)


def test_the_pseudo_terminal_login_says_so_rather_than_failing():
    from nexttex import claude_auth

    source = claude_auth.__doc__ or ""
    assert hasattr(claude_auth, "HAVE_PTY")
    # And the message names the two ways out, because a dead end on the
    # first screen of a new install is the worst place to have one.
    import inspect

    text = inspect.getsource(claude_auth.start_login)
    assert "OpenAI key" in text and "claude auth login" in text


def test_tex_is_looked_for_on_all_three_platforms():
    from nexttex.config import TEX_HINTS

    # Separators normalised, because `Path("/Library/TeX/texbin")` renders
    # itself with backslashes on Windows and this is an assertion about the
    # list, not about the platform reading it.
    joined = " ".join(str(hint).replace("\\", "/") for hint in TEX_HINTS)
    assert "x86_64-linux" in joined, "no Linux TinyTeX path"
    assert "universal-darwin" in joined, "no macOS TinyTeX path"
    assert "TeX/texbin" in joined, "no MacTeX path"
    assert "MiKTeX" in joined, "no Windows MiKTeX path"
    assert "texlive" in joined.lower()


def test_the_installer_looks_for_tex_where_macos_puts_it():
    """This used to grep install.sh for the path.

    The knowledge lives in `nexttex/tools.py` now, in one place rather than
    three -- it was in the two shell scripts and in config.py, and the three
    had already drifted apart.  Asserting on the real list is also an
    assertion a bug could fail: the grep version would have passed for every
    single defect this rework fixed.
    """
    from nexttex.tools import TEX_HINTS

    joined = " ".join(str(hint).replace("\\", "/") for hint in TEX_HINTS)
    assert "universal-darwin" in joined
    assert "TeX/texbin" in joined
    assert "TinyTeX/bin/windows" in joined


def test_the_installer_still_says_the_word_the_footer_watches_for():
    """The interface step is the one the footer names by that word, and the
    installer downloads the interface too, through the same wrapper."""
    from nexttex.install import steps
    import inspect

    assert "interface" in inspect.getsource(steps.fetch_interface)


# Every shell script the installer or the server runs on the user's machine.
# `install.sh` because `curl | sh` never reads a shebang; the other three
# because Alpine has no bash, and the install lane's Alpine container
# stopped at the interface download with "env: can't execute 'bash'".
SH_SCRIPTS = ("fetch-interface.sh", "gen_cert.sh")


@pytest.mark.parametrize("name", SH_SCRIPTS)
def test_the_installer_is_posix_shell_because_the_readme_pipes_it_into_sh(name):
    """`curl ... | sh` never reads the shebang: whatever `sh` is executes the
    text, and on Debian and Ubuntu that is dash.  `set -o pipefail` on line
    seven meant the documented install command died before printing a word,
    on the most common Linux there is."""
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n"), f"{name} names a shell Alpine does not have"
    # Comments stripped: the file explains at length why pipefail is not
    # here, and the explanation must not trip the check it explains.
    code = "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("#"))
    assert "pipefail" not in code
    assert "[[" not in code, "a bash conditional in a script run by dash"
    shell = shutil.which("dash") or shutil.which("sh")
    if shell is None or os.name == "nt":                 # pragma: no cover
        # Git for Windows ships a dash, and also converts LF to CRLF on
        # checkout, so the file it would be handed there has carriage
        # returns in it and fails on the first `case` whatever the syntax
        # is.  `.gitattributes` now pins `*.sh` to LF, but the check itself
        # belongs where the script actually runs.
        pytest.skip("no POSIX shell whose checkout of this file is faithful")
    assert subprocess.run([shell, "-n", str(ROOT / "scripts" / name)],
                          capture_output=True).returncode == 0


def test_nothing_shipped_hardcodes_a_path_from_the_machine_it_was_written_on():
    """A stranger opening any of this should not find somebody else's home
    directory or conda environment in it.  Scripts were the obvious place;
    a real thesis path in a docstring was the one that got through."""
    # Assembled rather than written out, so this test does not trip itself.
    mine = "/" + "home/" + USER, "/" + "data/" + USER
    offenders = []
    for path in [
        *python_sources(),
        *(ROOT / "nexttex" / "vendor").rglob("*.py"),
        *(ROOT / "scripts").glob("*.sh"),
        *(ROOT / "scripts").glob("*.ps1"),
    ]:
        text = path.read_text(encoding="utf-8")
        if any(needle in text for needle in (*mine, "miniconda")):
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders


def test_the_windows_python_probe_has_no_double_quote_for_5_1_to_mangle():
    """I-017.  Windows PowerShell 5.1 hands a native command an argument
    with a space in it wrapped in double quotes and does not escape the
    double quotes already inside it, so `-c 'print("%d.%d" % ...)'` reached
    Python as `print(%d.%d % ...)`, a syntax error, and the probe said no
    Python 3.10 was on a machine that had 3.12.  PowerShell 7.3 escapes
    them, which is why the parse job on pwsh never saw it and the install
    lane's 5.1 leg did.  Every piece of Python a .ps1 here hands to `-c`
    must be free of double quotes; single quotes are not special on a
    Windows command line and pass through."""
    offenders = []
    for path in (ROOT / "scripts").glob("*.ps1"):
        text = path.read_text(encoding="utf-8")
        # Inline: `-c '...'`.  Named: `$probe = "..."` handed to `-c $probe`.
        pieces = re.findall(r"-c\s+'([^']*)'", text)
        pieces += re.findall(r'\$probe\s*=\s*"([^"]*(?:`"[^"]*)*)"', text)
        for code in pieces:
            if '"' in code:
                offenders.append(f"{path.name}: {code}")
    assert not offenders, offenders


def test_no_two_tracked_paths_differ_only_by_case():
    """I-014.  `panes/Patch.tsx` and `panes/patch.ts` were both tracked, so
    on macOS and Windows, where the filesystem folds case, the import of
    `./Patch` resolved to `patch.ts` and the interface would not build:
    "default" is not exported by "src/panes/patch".  Every install on those
    two platforms that could not download the interface, and every update
    on one that could not reach GitHub, failed there, and a checkout on
    Linux never showed it.  The install lane's macOS update leg did."""
    if shutil.which("git") is None:
        pytest.skip("no git here")
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT,
                            capture_output=True, text=True)
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    importable = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".py"}
    seen: dict = {}
    clashes = set()
    for path in listed.stdout.split("\0"):
        if not path:
            continue
        parts = path.split("/")
        # A path and every directory on the way to it: two folders that
        # differ only by case clash before any file inside them does.
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            folded = prefix.lower()
            if folded in seen and seen[folded] != prefix:
                clashes.add((seen[folded], prefix))
            seen.setdefault(folded, prefix)
        # And for source files, the stem alone: an import names no
        # extension, so `./Patch` is resolved by trying each one, and on a
        # folding filesystem `Patch.ts` is `patch.ts`.  `words.ts` beside
        # `words.txt` is fine; nothing imports a .txt.
        stem, ext = os.path.splitext(path)
        if ext in importable:
            key = ("stem", stem.lower())
            if key in seen and seen[key].lower() != path.lower():
                clashes.add((seen[key], path))
            seen.setdefault(key, path)
    assert not sorted(clashes), sorted(clashes)


def test_nothing_private_is_committed_with_the_example_project():
    """`.nexttex/` holds a project's history, its trash, its agent
    transcript and the id of the Claude session that produced it.  It was
    committed once, along with the example project, and went out in a
    public push."""
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".nexttex/" in ignored
    assert not (ROOT / "examples" / "minimal-article" / ".nexttex").exists()


def test_the_example_project_is_generic():
    """The example is the first thing a new install opens, and it is a real
    project on disk -- so driving the running app against it edits the file
    that ships, and a `git add -A` commits whatever the session left there.
    That is exactly what happened: the published copy carried a tail of
    test detritus (`\\notarealcommand`, `A settled sentence.`) appended
    after `\\end{document}` by browser specs and by hand."""
    main = (ROOT / "examples" / "minimal-article" / "main.tex").read_text(
        encoding="utf-8"
    )
    tail = main.split("\\end{document}", 1)[1]
    assert not tail.strip(), f"detritus after the document ends: {tail[:80]!r}"
    # Nothing in it should name a person or a real project.  The person it
    # must not name is whoever holds the copyright, read from the LICENSE
    # rather than spelled out here, so this file names nobody either.
    lowered = main.lower()
    holder = (ROOT / "LICENSE").read_text(encoding="utf-8")
    holder = holder.splitlines()[2].split(")", 1)[1].split()[1:]
    for needle in ["dissertation", *(word.lower() for word in holder)]:
        assert needle not in lowered, needle


def test_nothing_ships_with_the_authors_own_contact_details():
    """The vendored scholarly tools hard-coded the author's email address
    and a User-Agent naming their dissertation.  That was fine while this
    was one person's tooling; published, it made every user's literature
    searches identify as -- and give a contact address for -- somebody
    else."""
    import re

    leaks = []
    pattern = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
    for path in python_sources() + list((ROOT / "nexttex" / "vendor").rglob("*.py")):
        for match in pattern.findall(path.read_text(encoding="utf-8")):
            if match.endswith((".invalid", ".example", "@localhost")):
                continue          # deliberate placeholders
            leaks.append(f"{path.relative_to(ROOT)}: {match}")
    assert not leaks, "\n".join(leaks)


def test_the_scholarly_apis_are_told_who_is_calling_generically():
    """And the address, when there is one, is the user's own."""
    from nexttex.references import _load

    for name in ("lit_search", "bib_from_doi", "verify_bib"):
        module = _load(name)
        assert module.UA.startswith("nexttex-"), module.UA
        assert "thesis" not in module.UA, module.UA


# Every host the shipped code can talk to.  The README names these, and a
# reader deciding whether to run NextTex on a machine they care about is
# entitled to that list being complete.
OUTBOUND = {
    "api.anthropic.com",        # the Claude agent, via its own SDK
    "fonts.googleapis.com",     # a published page's fonts, in the viewer's browser
    "fonts.gstatic.com",        # the same, the font files
    "api.openai.com",           # the OpenAI agent
    "api.crossref.org",         # the reference pipeline
    "api.openalex.org",
    "api.semanticscholar.org",
    "export.arxiv.org",
    "arxiv.org",                # the source of a paper, when its id is typed
    "doi.org",
    "openlibrary.org",          # a book's record by ISBN
    "www.googleapis.com",       # the same, when Open Library has none
    "dx.doi.org",
    "claude.ai",                # the sign-in screen links to the download page
    "github.com",               # the prebuilt interface, and the update check
    "api.github.com",           # whether a commit's tests passed, before offering it
    "cdn.jsdelivr.net",         # a spelling list, once per machine, when a project asks
    # The installer, and only what the plan it printed said it would fetch.
    "yihui.org",                # TinyTeX on Unix
    "tinytex.yihui.org",        # TinyTeX on Windows, where the .bat is broken
    "astral.sh",                # uv, when this Python cannot make a venv
    "codeload.github.com",      # reachability probe before anything is asked
    # Named in what the installer prints, never contacted: these appear in
    # the survey's "you will have to install this yourself" lines.
    "nodejs.org",
    "tailscale.com",
    "www.apple.com",            # the DOCTYPE of a launchd plist
    "schemas.openxmlformats.org",  # XML namespace names inside Word, Excel and PowerPoint files
    "www.w3.org",               # the SVG namespace in a page's tab icon, a name and not an address
    "dlmf.nist.gov",            # LaTeXML XML namespace URI in nexttex/submission_text.py, never contacted
}

# Hosts reached through a library rather than by naming a URL directly.
THROUGH_A_LIBRARY = {
    "pypi.org":                 "pip, when you agree to install a package a figure needs",
}


def test_the_shipped_code_talks_to_nothing_the_readme_does_not_name():
    """Not a security boundary -- a promise being kept.  A new host here
    without a matching line in the README turns a stated fact into a
    stale one, which is worse than never having claimed it."""
    import re

    host = re.compile(r"https?://([a-z0-9.-]+\.[a-z]{2,})", re.I)
    found: dict[str, str] = {}
    for path in python_sources() + list((ROOT / "nexttex" / "vendor").rglob("*.py")):
        for match in host.findall(path.read_text(encoding="utf-8")):
            found.setdefault(match.lower(), str(path.relative_to(ROOT)))

    surprises = {
        name: where
        for name, where in found.items()
        if name not in OUTBOUND and not name.endswith((".example", ".invalid"))
    }
    assert not surprises, (
        "new outbound host(s); add them to the README's "
        f"'What leaves this machine' section: {surprises}"
    )


def test_the_readme_names_every_one_of_them():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## What leaves this machine")[1].split("##")[0]
    for host in ("Crossref", "OpenAlex", "Semantic Scholar", "arXiv", "doi.org", "cdn.jsdelivr.net",
                 "Open Library", "Google Books"):
        assert host in section, f"{host} is reachable but unmentioned"
    assert "Anthropic" in section and "OpenAI" in section


def test_the_readme_names_the_hosts_a_library_reaches_for_us():
    """The scan above cannot see these, so this is the only thing that can.

    `preset_n0()` configures iroh's discovery and relays inside iroh, so no
    URL for them appears in any file of ours.  A version of this suite
    without this test passed perfectly while the README's list was wrong,
    which is the failure mode worth writing a test against.
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## What leaves this machine")[1].split("##")[0]
    for host, why in THROUGH_A_LIBRARY.items():
        assert host in section, f"{host} is reachable ({why}) but unmentioned"


def test_no_telemetry_of_any_kind():
    import re

    watched = re.compile(r"telemetry|analytics|sentry|posthog|mixpanel|gtag", re.I)
    offenders = [
        str(path.relative_to(ROOT))
        for path in python_sources() + list((ROOT / "frontend" / "src").rglob("*.ts*"))
        if watched.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, offenders


def test_every_link_the_readme_makes_resolves():
    """A README that points at a file nobody wrote is the first thing a
    stranger clicks.

    Since the README became a front door (1 October 2026), most of its
    links go to a heading inside a document under `docs/`, so the file is
    what this checks and the part after `#` is left to the anchor test in
    `tests/test_documents_match_the_code.py`. Pictures count too: the
    README's GIFs and diagrams are `src` attributes, not links."""
    import re

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    targets = re.findall(r"\]\((docs/[^)#]+)", readme)
    targets += re.findall(r'(?:src|srcset)="(docs/[^"]+)"', readme)
    broken = [target for target in targets if not (ROOT / target).exists()]
    assert not broken, broken


def test_the_docs_link_to_each_other_correctly():
    import re

    broken = []
    for path in (ROOT / "docs").glob("*.md"):
        text = path.read_text(encoding="utf-8")
        for target in re.findall(r"\]\((?!https?:)([^)#]+)\)", text):
            if not (path.parent / target).exists():
                broken.append(f"{path.name} -> {target}")
    assert not broken, broken


def test_the_readme_contains_no_em_dash():
    """`nexttex/writing.py` states the rule as an absolute, with no
    exceptions, for every agent.

    I read it narrowly for a while, as governing only prose written into
    somebody's LaTeX project, on the evidence that the repository's own
    markdown was full of em dashes. That was backwards: those were the thing
    to fix rather than a licence to add more, and the user said so. A double
    hyphen in a code comment is a different character and is fine; this is
    about the em dash itself.

    The README was the only thing held to it here for a while, because
    everything under `docs/` carried a backlog, `design.md` most of all, and
    clearing that was a pass of its own: each one wants a comma, a colon, a
    bracket or two sentences depending on the sentence, and swapping them
    mechanically leaves worse prose than it found.

    That pass has happened, so this now holds the whole repository: the
    README, every document under `docs/`, and every string and comment in
    the Python and the interface, which is the text the app says to people.
    Three files are exempt and each one is exempt for the same reason, that
    the character is the subject rather than the punctuation: this file, the
    test that asserts the rule about the agent's prompt, and the test whose
    fixture is a TeX error message *about* a stray em dash.
    """
    exempt = {
        "tests/test_cross_platform.py",
        "tests/test_agent_prompt.py",
        "tests/test_explain.py",
        # The section list renders the writer's own `---` the way TeX
        # would. That is their text and their punctuation, and the rule is
        # about what NextTex writes, not about what it displays.
        "frontend/src/outline.ts",
        "frontend/src/outline.test.ts",
    }
    looked = [
        path
        for path in (
            list((ROOT / "docs").glob("*.md"))
            + [ROOT / "README.md", ROOT / "ROADMAP.md", ROOT / "CLAUDE.md"]
            + list((ROOT / "nexttex").rglob("*.py"))
            + list((ROOT / "server").rglob("*.py"))
            + list((ROOT / "texbang").rglob("*.py"))
            + [ROOT / "texbang_cli.py"]
            + list((ROOT / "tests").rglob("*.py"))
            + list((ROOT / "frontend" / "src").rglob("*.ts"))
            + list((ROOT / "frontend" / "src").rglob("*.tsx"))
            + list((ROOT / "e2e").glob("*.ts"))
            + list((ROOT / "e2e" / "specs").glob("*.ts"))
            + list((ROOT / "e2e" / "shots").glob("*.ts"))
        )
        if str(path.relative_to(ROOT)).replace("\\", "/") not in exempt
    ]
    assert looked, "nothing was looked at, which means the globs are wrong"
    # Three spellings, because two of them walked straight past a guard
    # that only knew the first. The sign-in page is written as an HTML
    # string and had `&mdash;` in the sentence a writer with no password
    # reads; the status strip had the character as a `\u2014` escape. Both
    # reach the screen as an em dash, which is the only thing the rule is
    # about, so all three are the same offence.
    spellings = ["—", "&mdash;", "&#8212;", "\\u2014"]
    found = []
    for path in looked:
        text = path.read_text(encoding="utf-8")
        for spelling in spellings:
            if spelling in text:
                line = text[: text.index(spelling)].count("\n") + 1
                found.append(f"{path.relative_to(ROOT)}:{line} ({spelling})")
    assert not found, "em dash in: " + ", ".join(sorted(found))


def test_an_install_without_the_claude_sdk_still_runs(monkeypatch, tmp_path):
    """A writer who chose OpenAI, or no agent, should not be stopped by a
    package for the one they did not choose -- and if they did choose it
    and it is missing, the reason belongs in the chat panel rather than in
    a 500 from whatever route touched a session first."""
    import sys

    from nexttex.providers import agent_for

    # Both, and in this order: dropping the cached module is what makes the
    # import actually run, and `None` in sys.modules is what makes it fail.
    # Without the first, this passes alone and fails in a full run, because
    # by then something else has already imported it.
    monkeypatch.delitem(sys.modules, "nexttex.agent", raising=False)
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)
    monkeypatch.delenv("NEXTTEX_SCRIPTED_AGENT", raising=False)

    agent = agent_for("claude", tmp_path, tmp_path)
    assert type(agent).__name__ == "Unavailable"
    assert agent.busy is False


def test_an_unavailable_agent_says_why_rather_than_failing(tmp_path):
    import asyncio

    from nexttex.providers import Unavailable

    agent = Unavailable("the reason")
    seen = []

    async def drive():
        await agent.ask("anything")
        async for event in agent.events():
            seen.append(event)
            if event["type"] == "done":
                return

    asyncio.run(asyncio.wait_for(drive(), timeout=5))
    assert seen[0]["type"] == "error" and seen[0]["message"] == "the reason"
    assert seen[-1]["type"] == "done"


def test_choosing_openai_never_loads_the_claude_sdk(monkeypatch, tmp_path):
    import builtins

    from nexttex.providers import agent_for

    real = builtins.__import__

    def without_sdk(name, *args, **kwargs):
        if name.startswith("claude_agent_sdk"):
            raise AssertionError("the Claude SDK was imported for an OpenAI agent")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_sdk)
    monkeypatch.delenv("NEXTTEX_SCRIPTED_AGENT", raising=False)
    agent = agent_for("openai", tmp_path, tmp_path, api_key="k")
    assert type(agent).__name__ == "OpenAIAgent"


def test_two_installs_never_default_to_the_same_port(monkeypatch):
    """A second NextTex that defaults to 8450 does not start; it says the
    port is taken, which is a message about the wrong thing entirely."""
    import importlib
    from nexttex import config, project

    ports = set()
    for name in ("", "dev", "test", "scratch"):
        monkeypatch.setenv("NEXTTEX_INSTANCE", name)
        importlib.reload(project)
        importlib.reload(config)
        ports.add(config.default_port())
    assert len(ports) == 4
    monkeypatch.delenv("NEXTTEX_INSTANCE", raising=False)
    importlib.reload(project)
    importlib.reload(config)
    assert config.default_port() == 8450


def test_an_instance_name_cannot_escape_its_directory(monkeypatch):
    import importlib
    from nexttex import project

    for hostile in ("../..", "a/b", "..", "x" * 40, "  ", "a b"):
        monkeypatch.setenv("NEXTTEX_INSTANCE", hostile)
        importlib.reload(project)
        assert project.state_home().name == "nexttex", hostile
    monkeypatch.delenv("NEXTTEX_INSTANCE", raising=False)
    importlib.reload(project)


# Cmdlets that a Windows machine can be too old to have, and the PowerShell
# version each one arrived in.  `Invoke-WebRequest` is 3.0 and is used, which
# is the floor these scripts already stand on.
TOO_NEW_FOR_SOME_WINDOWS = {
    "Get-FileHash": "4.0",
    "Expand-Archive": "5.0",
    "Compress-Archive": "5.0",
    "Get-ItemPropertyValue": "5.0",
    "New-TemporaryFile": "5.0",
}


def _powershell_code(text: str) -> str:
    """A script with its comments taken out.

    Crude on purpose: a `#` inside a string literal would take the rest of
    the line with it, and none of these scripts has one.  It exists so that
    a cmdlet named in a comment, explaining why it is not called, does not
    read as a call.
    """
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line.split("#")[0] for line in text.splitlines())


def test_no_windows_script_needs_a_powershell_newer_than_three():
    """A user's install downloaded both halves of the interface and then
    stopped on "the term 'Get-FileHash' is not recognized", which is what a
    `powershell` older than 4.0 says.  Everything else in that script is
    3.0, so one cmdlet cost the whole interface, and the install had no way
    to say what was wrong.  The .NET class underneath works everywhere, and
    this keeps the dependency from creeping back in.
    """
    for script in sorted((ROOT / "scripts").glob("*.ps1")):
        code = _powershell_code(script.read_text(encoding="utf-8"))
        for cmdlet, version in TOO_NEW_FOR_SOME_WINDOWS.items():
            assert cmdlet not in code, (
                f"{script.name} calls {cmdlet}, which needs PowerShell "
                f"{version}, and Windows machines older than that exist"
            )


def test_windows_powershell_does_not_inherit_powershell_sevens_modules():
    """The bug that cost a user three installs.

    Windows PowerShell and PowerShell 7 use the same variable name for
    different directories. An install line typed into pwsh 7 hands
    PowerShell 7's `PSModulePath` to this installer, which hands it to the
    `powershell.exe` it starts; 5.1 then imports PowerShell 7's
    `Microsoft.PowerShell.Utility` instead of its own, and `Get-FileHash`
    is not in it. The install stops on "the term is not recognized" on a
    machine that has the cmdlet.

    The upper-case key is the whole point of the test: `os.environ`
    upper-cases its keys on Windows, so a `pop("PSModulePath")` written the
    way PowerShell spells it removes nothing and looks like it worked.
    """
    from nexttex.install.ui import child_env

    polluted = {
        "PSMODULEPATH": r"C:\Program Files\PowerShell\7\Modules",
        "PATH": r"C:\Windows",
    }
    cleaned = child_env(["powershell", "-File", "x.ps1"], polluted)
    assert not any(key.upper() == "PSMODULEPATH" for key in cleaned), cleaned
    assert cleaned["PATH"] == r"C:\Windows"

    mixed = child_env(["C:\\Windows\\powershell.exe"], {"PSModulePath": "x", "PATH": "y"})
    assert not any(key.upper() == "PSMODULEPATH" for key in mixed), mixed


def test_powershell_seven_keeps_the_module_path_it_was_given():
    """Only Windows PowerShell is corrected. pwsh wants what it inherits,
    and a child that is not PowerShell at all is not this function's
    business."""
    from nexttex.install.ui import child_env

    env = {"PSMODULEPATH": "keep me"}
    assert child_env(["pwsh", "-File", "x.ps1"], env) == env
    assert child_env(["git", "status"], env) == env
    assert child_env(["git", "status"], None) is None


def test_the_powershell_correction_reaches_the_process_that_is_started(monkeypatch):
    """The helper being right is worth nothing if `run` does not use it,
    and `run` is the one place the installer starts anything."""
    import io

    from nexttex.install import ui as installer_ui

    seen = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            seen["argv"] = argv
            seen["env"] = kwargs.get("env")
            self.stdout = io.StringIO("")
            self.stdin = None
            self.returncode = 0

        def poll(self):
            return 0

        def terminate(self):
            pass

    monkeypatch.setattr(installer_ui.subprocess, "Popen", FakePopen)
    monkeypatch.setitem(os.environ, "PSMODULEPATH", r"C:\Program Files\PowerShell\7\Modules")

    console = installer_ui.Console(stream=io.StringIO(), plain=True)
    console.run("probe", ["powershell", "-NoProfile", "-File", "x.ps1"])
    assert seen["env"] is not None, "the child inherited the polluted environment"
    assert not any(key.upper() == "PSMODULEPATH" for key in seen["env"])

    console.run("probe", ["git", "status"])
    assert seen["env"] is None, "a child that is not PowerShell should inherit"


POWERSHELL_SPAWNS = (
    ("nexttex/install/ui.py", "run"),
    ("nexttex/claude_auth.py", "_run_install"),
)

# Names that start a process. Deliberately wider than what is used today,
# because the rule is about what anyone might reach for next.
_SPAWN_ATTRS = {
    "subprocess": {"Popen", "run", "call", "check_call", "check_output"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
    "os": {"system", "spawnv", "spawnve", "popen"},
}
_SPAWN_NAMES = {
    "Popen", "check_call", "check_output",
    "create_subprocess_exec", "create_subprocess_shell",
}


def _is_spawn(node) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.attr in _SPAWN_ATTRS.get(func.value.id, ())
    return isinstance(func, ast.Name) and func.id in _SPAWN_NAMES


def _corrects_the_module_path(call) -> bool:
    """Whether this call passes `env=child_env(...)`, not merely `env=`."""
    for keyword in call.keywords:
        if keyword.arg != "env":
            continue
        value = keyword.value
        if isinstance(value, ast.Call):
            func = value.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "child_env":
                return True
    return False


def _functions(tree, text):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node, ast.get_source_segment(text, node) or ""


def test_every_named_powershell_spawn_corrects_the_module_path():
    """The three known sites, asserted on the call and not on the file.

    Windows PowerShell inherits PowerShell 7's `PSModulePath` through any
    process that is not itself PowerShell, and then loads PowerShell 7's
    `Microsoft.PowerShell.Utility` instead of its own. There is no single
    choke point to fix it at: the installer starts children, the settings
    sheet starts the Claude CLI installer, and the server starts the
    updater.
    """
    for name, function in POWERSHELL_SPAWNS:
        text = (ROOT / name).read_text(encoding="utf-8")
        tree = ast.parse(text)
        found = [
            call
            for node, _ in _functions(tree, text)
            if node.name == function
            for call in ast.walk(node)
            if _is_spawn(call)
        ]
        assert found, f"no process is started in {name}::{function} any more"
        for call in found:
            assert _corrects_the_module_path(call), (
                f"{name}::{function} line {call.lineno} starts a process "
                "without env=child_env(...)"
            )


def test_no_unguarded_spawn_sits_next_to_the_word_powershell():
    """The sweep that has to hold for files nobody has listed, including
    the listed ones: a fourth spawn added inside `run`, `_run_install` or
    `main.py` must fail here rather than reach a user's machine."""
    for path in python_sources():
        text = path.read_text(encoding="utf-8")
        if "powershell" not in text.lower():
            continue
        tree = ast.parse(text)
        relative = path.relative_to(ROOT)
        for node, source in _functions(tree, text):
            if "powershell" not in source.lower():
                continue
            for call in ast.walk(node):
                if _is_spawn(call) and not _corrects_the_module_path(call):
                    raise AssertionError(
                        f"{relative}::{node.name} line {call.lineno} starts a "
                        "process in a function that names PowerShell, without "
                        "env=child_env(...)"
                    )


def test_the_claude_cli_is_found_where_its_own_installer_puts_it(tmp_path, monkeypatch):
    """A successful install that NextTex reported as a failure.

    The official Windows installer writes `~/.local/bin/claude.exe`, prints
    "Claude Code successfully installed", and then warns that the directory
    is not on PATH and asks the person to add it by hand through System
    Properties. So the ordinary outcome of a success is a CLI that
    `shutil.which` cannot see. The fallback looked for `~/.local/bin/claude`
    with no extension and missed it, and the setup screen said "The Claude
    CLI did not install" with the installer's success message still on the
    screen above it.
    """
    import shutil as shutil_module

    from nexttex import claude_auth

    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    installed = home / ".local" / "bin" / "claude.exe"
    installed.write_text("", encoding="utf-8")

    monkeypatch.delenv("NEXTTEX_CLAUDE_BINARY", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(shutil_module, "which", lambda _name: None)

    assert claude_auth.claude_binary() == str(installed)


def test_no_claude_anywhere_is_still_no_claude(tmp_path, monkeypatch):
    import shutil as shutil_module

    from nexttex import claude_auth

    monkeypatch.delenv("NEXTTEX_CLAUDE_BINARY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "empty"))
    monkeypatch.setattr(shutil_module, "which", lambda _name: None)

    assert claude_auth.claude_binary() is None


# ---------------------------------------------------------------------------
# The shortcut on the desktop


def test_a_headless_machine_gets_no_desktop_invented_for_it(tmp_path):
    """NextTex runs on boxes reached from another machine. Creating a
    `~/Desktop` on one of those would be inventing a directory nobody asked
    for, so the absence is an answer rather than something to fix."""
    from nexttex.install.desktop import desktop_dir, write

    home = tmp_path / "home"
    home.mkdir()
    assert desktop_dir(home, environ={}) is None
    assert write(tmp_path / "root", "linux", home, Path("/usr/bin/python3"),
                 environ={}) is None


def test_a_translated_desktop_is_the_one_used(tmp_path):
    """`XDG_DESKTOP_DIR` first: a desktop called Skrivebord with a `~/Desktop`
    beside it means the file manager shows the first and the shortcut would
    have gone in the second."""
    from nexttex.install.desktop import desktop_dir

    home = tmp_path / "home"
    (home / "Skrivebord").mkdir(parents=True)
    (home / "Desktop").mkdir()
    found = desktop_dir(home, environ={"XDG_DESKTOP_DIR": '"$HOME/Skrivebord"'})
    assert found == home / "Skrivebord"


def test_the_linux_shortcut_launches_rather_than_bookmarks(tmp_path):
    """It runs `run.py --open`, not a saved URL. A URL in a file is a copy of
    the access token that goes stale when the token or the port changes, and
    it does nothing at all when the server is not running."""
    from nexttex.install.desktop import write

    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    root = tmp_path / "NextTex"
    made = write(root, "linux", home, Path("/opt/py"), environ={})

    assert made == home / "Desktop" / "NextTex.desktop"
    text = made.read_text(encoding="utf-8")
    assert "--open" in text
    assert "run.py" in text
    assert "Terminal=false" in text
    assert "token" not in text, "the shortcut must not carry a copy of the token"
    # A .desktop without the executable bit shows as a text file on GNOME.
    # Asserted only where the bit exists: Windows has no such thing, `chmod`
    # there does almost nothing, and this file is never written on a Windows
    # machine anyway. The content above is worth checking on every runner.
    if os.name != "nt":
        assert made.stat().st_mode & 0o100


def test_the_linux_shortcut_carries_the_mark(tmp_path):
    """Against the real checkout, not a fabricated root.

    `desktop_entry` writes `Icon=` only if the file it names is there, which
    is right: an `Icon=` pointing at nothing shows as a broken image rather
    than as no image. But it made the missing file invisible. `frontend/public`
    did not exist for the life of this feature, so every desktop entry NextTex
    ever wrote went out with no icon line and the guard never said so.

    The other tests here build a root under `tmp_path`, where the file is
    legitimately absent, so none of them could have caught it. This one uses
    the checkout the test is running from.
    """
    from nexttex.install.desktop import desktop_entry

    icon = ROOT / "frontend" / "public" / "icon.png"
    assert icon.exists(), "the desktop entry has no mark to point at"

    text = desktop_entry(ROOT, Path("/opt/py"), "")
    assert f"Icon={icon}" in text


def test_the_windows_shortcut_has_an_icon_to_point_at():
    """The same bug, on the other platform, and unreachable from here.

    `desktop-shortcut.ps1` sets `IconLocation` only if the file exists, so a
    missing one is silent there too and the shortcut gets Python's own icon.
    The path is read out of the script rather than repeated here, so moving
    the file and forgetting the script fails this.
    """
    script = (ROOT / "scripts" / "desktop-shortcut.ps1").read_text(encoding="utf-8")
    match = re.search(r"\$icon\s*=\s*Join-Path \$Root '([^']+)'", script)
    assert match, "the script no longer builds an icon path from $Root"
    assert (ROOT / match.group(1).replace("\\", "/")).exists()


def test_the_macos_shortcut_is_runnable(tmp_path):
    from nexttex.install.desktop import write

    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    made = write(tmp_path / "NextTex", "macos", home, Path("/opt/py"), environ={})

    assert made == home / "Desktop" / "NextTex.command"
    assert made.read_text(encoding="utf-8").startswith("#!/bin/sh")
    assert "--open" in made.read_text(encoding="utf-8")
    if os.name != "nt":
        assert made.stat().st_mode & 0o100


def test_a_second_install_gets_its_own_shortcut(tmp_path):
    """Two NextTexes on one machine must not write the same filename over
    each other, for the same reason they do not share a port."""
    from nexttex.install.desktop import write

    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    made = write(tmp_path / "NextTex", "linux", home, Path("/opt/py"),
                 instance="thesis", environ={})
    assert made == home / "Desktop" / "NextTex (thesis).desktop"


# I-007.  A named instance is carried by NEXTTEX_INSTANCE, and the unit and
# the plist set it.  A Windows scheduled task, a Startup shortcut and a
# desktop shortcut on any platform are a command line with no environment,
# so every one of them started the *default* instance: the default port,
# the default state directory, somebody else's projects.  `run.py
# --instance` is the argument that travels, and every launcher writes it.


def test_a_named_instance_travels_on_every_launcher_command_line(tmp_path):
    from nexttex.install.desktop import command_script, desktop_entry, shortcut_argv
    from nexttex.install.service import register_task_argv

    root = tmp_path / "NextTex"
    assert "--open --instance thesis" in desktop_entry(root, Path("/opt/py"), "thesis")
    assert "--open --instance thesis" in command_script(root, Path("/opt/py"), "thesis")
    assert "--instance" not in desktop_entry(root, Path("/opt/py"), "")
    assert "--instance" not in command_script(root, Path("/opt/py"), "")
    for argv in (shortcut_argv(root, "thesis"), register_task_argv(root, "thesis")):
        assert argv[argv.index("-Instance") + 1] == "thesis"


def test_run_py_takes_the_instance_as_an_argument():
    """Before Settings.load(), which is the first thing to ask where the
    state directory is; a flag read after it would name the wrong one."""
    text = (ROOT / "server" / "run.py").read_text(encoding="utf-8")
    assert '"--instance"' in text
    sets = text.index('os.environ["NEXTTEX_INSTANCE"] = arguments.instance')
    loads = text.index("settings = Settings.load()")
    assert sets < loads


def test_windows_leaves_the_shortcut_to_powershell(tmp_path):
    """A .lnk is a COM object, and `GetFolderPath('Desktop')` is the only
    thing that knows where the desktop is once OneDrive has moved it."""
    from nexttex.install.desktop import shortcut_argv, write

    assert write(tmp_path, "windows", tmp_path, Path("py"), environ={}) is None
    argv = shortcut_argv(Path("C:/NextTex"), "")
    assert argv[0] == "powershell"
    assert "desktop-shortcut.ps1" in " ".join(argv)


def test_a_windowless_server_gives_its_children_no_window_either(monkeypatch):
    """A console program started by a windowless one opens a console window
    of its own unless asked not to, so every child is given
    CREATE_NO_WINDOW; a caller that chose a console of its own keeps it."""
    import subprocess

    from nexttex import winproc

    seen = []

    def fake_init(self, *args, creationflags=0, **kwargs):
        seen.append(creationflags)

    monkeypatch.setattr(subprocess.Popen, "__init__", fake_init)
    monkeypatch.setattr(winproc, "_installed", False)
    assert winproc.quiet_children("linux") is False
    assert winproc.quiet_children("win32") is True
    subprocess.Popen(["latexmk"])
    subprocess.Popen(["x"], creationflags=0x200)
    subprocess.Popen(["y"], creationflags=0x10)      # CREATE_NEW_CONSOLE
    assert seen == [winproc.CREATE_NO_WINDOW, 0x200 | winproc.CREATE_NO_WINDOW, 0x10]
    assert winproc.quiet_children("win32") is False  # once
