"""The installer.

Run as `python -m nexttex.install` by `scripts/install.sh` and
`scripts/install.ps1`, which do only what cannot be done in Python: guard
the platform, check for git, ask where to put the checkout, clone it, and
find an interpreter to run this with.  Everything after that is here, once,
for all three platforms.

The shape is five phases and questions happen in exactly one of them:

    where  ->  survey  ->  plan  ->  work  ->  ready

`where` is the bootstrap's, because before the clone there is no checkout
and nothing to survey.  `survey` asks nothing and prints everything,
including the things NextTex will not install for you, with the command for
each.  `plan` prices the whole job and takes one confirmation.  `work` is
unattended.  That order is the answer to the complaint that produced this
file: you should not have to start an install to find out what it is going
to do.

Nothing in this package imports anything outside the standard library.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from ..paths import instance_name, state_home
from . import service as service_mod
from . import steps
from .plan import build_plan
from .survey import (FETCHED, NOT_NEEDED, PRESENT, TEX_EXTRAS, YOURS,
                     survey, tex_tool, this_platform)
from .ui import Console


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m nexttex.install",
        description="Install NextTex.",
    )
    parser.add_argument("--yes", "-y", action="store_true",
                        help="take the defaults and ask nothing")
    parser.add_argument("--plain", action="store_true",
                        help="no animation, one line per step")
    parser.add_argument("--dir", default="",
                        help="accepted and ignored: the bootstrap already used it")
    parser.add_argument("--tex", choices=["tinytex", "miktex", "none"], default="")
    parser.add_argument("--agent", choices=["codex", "agy", "claude", "dsh", "none"], default="")
    parser.add_argument("--bind", choices=["localhost", "both"], default="")
    parser.add_argument("--service", dest="service", action="store_const",
                        const="yes", default="")
    parser.add_argument("--no-service", dest="service", action="store_const",
                        const="no")
    parser.add_argument("--shortcut", dest="shortcut", action="store_const",
                        const="yes", default="")
    parser.add_argument("--no-shortcut", dest="shortcut", action="store_const",
                        const="no")
    parser.add_argument("--instance", default=os.environ.get("NEXTTEX_INSTANCE", ""))
    parser.add_argument("--root", default="", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def is_interactive(args) -> bool:
    """Whether there is anybody to ask.

    Unattended when `--yes`, when either end of the terminal is a pipe, or
    when CI is set.  The plan is printed either way -- that is what stops
    `--yes` from being a silent 200 MB download, which is what it used to be.
    """
    if args.yes or args.plain:
        return False
    if os.environ.get("CI"):
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def main(argv=None) -> int:
    args = parse_args(argv)
    root = Path(args.root or os.getcwd()).resolve()
    platform = this_platform()
    interactive = is_interactive(args)

    if args.instance:
        os.environ["NEXTTEX_INSTANCE"] = args.instance
    state = state_home()
    console = Console(plain=not interactive, log=state / "install.log")

    # The log is appended to across every install this machine has run, so
    # each run opens with a line saying when it was and what it was asked,
    # the way update.log does.  The last block is the one to read.
    import datetime
    console.log_line("=== " + datetime.datetime.now().isoformat(timespec="seconds")
                     + " python -m nexttex.install " + " ".join(sys.argv[1:]))

    console.write("")
    console.write("  " + console.bold("NextTex"))
    console.note(f"installing the checkout at {root}")

    _tidy_stray_state(console, platform)

    result = survey(platform, root)
    show_survey(console, result)

    answers = {}
    for key in ("tex", "agent", "bind", "service", "shortcut"):
        value = getattr(args, key)
        if value:
            answers[key] = value
    plan = build_plan(result, interactive=interactive, answers=answers)

    if not confirm(console, plan, interactive):
        console.write("")
        console.note("Nothing was installed.")
        return 1

    return execute(console, plan, root, platform, args.instance)


# ---------------------------------------------------------------------------
# The survey on screen


GROUP_TITLES = [
    (PRESENT, "Found"),
    (FETCHED, "NextTex will fetch these"),
    (YOURS, "You will have to install these yourself"),
    (NOT_NEEDED, "Not needed here"),
]


NAME_WIDTH = 16
RIGHT_WIDTH = 13


def show_survey(console: Console, result) -> None:
    """The four groups, wrapped to the terminal rather than off the edge of it.

    Wrapping is not a nicety here.  Several of these explanations are a full
    sentence, and at a column of 34 they ran to a hundred characters -- so
    the first screen of the first thing anybody runs was a wall of wrapped
    stumps in an eighty-column terminal.
    """
    import textwrap

    width = min(console.width - 2, 78)
    indent = " " * (6 + NAME_WIDTH + RIGHT_WIDTH)
    body = max(24, width - len(indent))

    console.rule("What is on this machine")
    for kind, title in GROUP_TITLES:
        findings = result.of_kind(kind)
        if not findings:
            continue
        console.write("")
        console.note(console.bold(title))
        for finding in findings:
            right = finding.version or finding.size or ""
            # A column that is too narrow for its text still ends in a gap.
            # Git for Windows reports `2.55.0.windows.5`, sixteen
            # characters for a column of thirteen, and the survey printed
            # `2.55.0.windows.5C:\Program Files\Git...` as one word.
            head = f"  {_column(finding.name, NAME_WIDTH)}{_column(right, RIGHT_WIDTH)}"
            # What goes in the wide column, in order of what is worth saying.
            # Where it is, for something already here; why it matters, for
            # something that is not.  A thing that is missing and does not
            # matter gets no install command: an instruction under "not
            # needed here" is one nobody asked for.
            said = [finding.why] if finding.why else []
            if finding.where:
                said.append(finding.where)
            if finding.command and finding.kind == YOURS:
                said.append(finding.command)
            if not said:
                console.note(head.rstrip())
                continue
            first = True
            for paragraph in said:
                # A command is never wrapped: it is meant to be copied.
                pieces = ([paragraph] if paragraph == finding.command
                          else _wrap_path(paragraph, body)
                          if paragraph == finding.where
                          else textwrap.wrap(paragraph, body) or [""])
                if paragraph == finding.command:
                    # Never wrapped, and pulled left rather than off the edge
                    # when the window is narrow: a copy-paste line has to
                    # arrive in one piece whatever size the terminal is.
                    room = max(6, min(len(indent) + 2, width - len(paragraph)))
                    console.write(" " * room + paragraph)
                    continue
                for piece in pieces:
                    if first:
                        console.note((head + piece).rstrip())
                        first = False
                    else:
                        console.write(indent + piece)
    if result.offline:
        console.write("")
        console.note(console.red("Cannot reach: " + ", ".join(result.offline)))
        console.note("  The downloads below will fail. Check your connection first.")


def _wrap_path(text: str, width: int) -> list:
    """A location wrapped at its separators rather than inside a name.

    `textwrap` breaks a word longer than the line wherever the line ends,
    so a Mac's Homebrew Python was printed as `.../bin/python3.1` with `3`
    on the line below it (26 October 2026).  A path wider than the column
    is broken after a `/` or a `\\` instead, and only a single name wider
    than the whole column is cut.
    """
    import re
    import textwrap

    lines: list = []
    for line in textwrap.wrap(text, width, break_long_words=False,
                              break_on_hyphens=False) or [""]:
        if len(line) <= width:
            lines.append(line)
            continue
        current = ""
        for part in re.split(r"(?<=[/\\])", line):
            while len(part) > width:
                if current:
                    lines.append(current)
                    current = ""
                lines.append(part[:width])
                part = part[width:]
            if len(current) + len(part) > width:
                lines.append(current)
                current = ""
            current += part
        if current:
            lines.append(current)
    return lines


def _column(text: str, width: int) -> str:
    """`text` padded to `width`, or followed by one space if it is wider."""
    return f"{text:<{width}}" if len(text) < width else text + " "


# ---------------------------------------------------------------------------
# The plan on screen, and the one confirmation


def show_plan(console: Console, plan) -> None:
    import textwrap

    megabytes = plan.megabytes
    console.rule("The plan")
    console.write("")
    if megabytes:
        console.note(f"about {megabytes} MB, roughly {plan.minutes} minutes"
                     " on a fast connection")
    else:
        console.note("nothing to download")
    console.write("")
    width = min(console.width - 2, 78)
    indent = " " * (4 + 3 + 15)
    for index, item in enumerate(plan.items, 1):
        head = f"    {index}  {item.title:<15}"
        lines = textwrap.wrap(item.summary, max(24, width - len(indent))) or [""]
        console.write(head + lines[0])
        for line in lines[1:]:
            console.write(indent + line)
    console.write("")
    console.paragraph("Outside this directory, the install writes only:")
    for place in outside_writes(plan):
        console.paragraph(place, lead=console.bullet + " ")


def outside_writes(plan) -> list:
    """Everything the plan will write outside the install directory.

    The promise is the reason the desktop shortcut is on the plan at all.
    Writing a file to somebody's desktop under a sentence saying nothing
    outside this directory is written would make the sentence false, and
    that sentence is most of why anybody trusts the screen above it.  It
    was false anyway until 26 October 2026, when a Mac user listed what it
    left out: the state directory, which every install writes, the login
    agent, and the PATH links TeX's own installer makes.  So it is a list
    now, built from the same choices the steps read.
    """
    platform = plan.survey.platform
    places = [f"its settings and log, in {_tilde(state_home())}"]
    tex = plan.choice("tex")
    if tex == "tinytex":
        if platform == "macos":
            places.append("TeX, in ~/Library/TinyTeX")
        elif platform == "windows":
            places.append("TeX, in its own folder in your home directory, "
                          "added to your PATH")
        else:
            # The rule TinyTeX's own script uses for where its links go.
            bindir = ("~/.local/bin" if (Path.home() / ".local" / "bin").is_dir()
                      else "~/bin")
            places.append(f"TeX, in ~/.TinyTeX, with links to its programs "
                          f"in {bindir}")
    elif tex == "miktex":
        places.append("MiKTeX, which winget installs and adds to your PATH")
    if plan.choice("agent") == "claude" and not plan.survey.claude:
        places.append("the Claude CLI, where its own installer puts it")
    if plan.choice("service") == "yes":
        if platform == "macos":
            places.append("a login agent, " + _tilde(
                service_mod.plist_path(Path.home(), instance_name())))
        elif platform == "windows":
            places.append("a logon task, or a shortcut in your Startup folder")
        else:
            places.append("a login service, " + _tilde(service_mod.unit_path(
                Path.home(), instance_name(),
                os.environ.get("XDG_CONFIG_HOME", ""))))
    if plan.choice("shortcut") == "yes":
        places.append("a shortcut on your desktop")
    return places


def _tilde(path: Path) -> str:
    """A path under the home directory written the short way."""
    try:
        return "~/" + Path(path).relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def confirm(console: Console, plan, interactive: bool) -> bool:
    show_plan(console, plan)
    if not interactive:
        console.write("")
        console.note("Proceeding without asking.")
        return True
    while True:
        console.write("")
        reply = console.ask(
            "  Press return to go ahead, a number to change it, or q to stop. > ",
            "",
        ).strip().lower()
        if reply in ("", "y", "yes"):
            return True
        if reply in ("q", "quit", "n", "no"):
            return False
        if reply.isdigit() and 1 <= int(reply) <= len(plan.items):
            change(console, plan, plan.items[int(reply) - 1])
            show_plan(console, plan)
            continue
        console.note("  Not one of the choices.")


def change(console: Console, plan, item) -> None:
    console.write("")
    console.note(console.bold(item.title))
    if item.fixed:
        console.write("")
        console.paragraph(item.fixed, lead="  ")
        console.paragraph("There is nothing to decide here.", lead="  ")
        return
    if item.explain:
        console.write("")
        console.paragraph(" ".join(item.explain.split()), lead="  ")
    console.write("")
    for line in item.prompt().splitlines():
        console.note("  " + line)
    console.write("")
    reply = console.ask(f"  Choose [{item.default_index()}]: ",
                        str(item.default_index())).strip()
    if reply.isdigit() and 1 <= int(reply) <= len(item.options):
        item.choice = item.options[int(reply) - 1].value


# ---------------------------------------------------------------------------
# Doing it


def execute(console: Console, plan, root: Path, platform: str,
            instance: str) -> int:
    total = len(plan.items)
    result = plan.survey
    notes: list = []
    console.rule("")

    def counter(n: int) -> str:
        return f"[{n}/{total}]"

    # 1 -- Python -----------------------------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(1)} Python"))
    uv = result.uv
    if not uv and not result.has_ensurepip:
        uv = steps.ensure_uv(console, root, platform, result.uv)
        if not uv:
            console.note("could not install uv; trying this Python's own venv")
    venv = steps.make_venv(console, root, platform, sys.executable, uv)
    if not venv.ok:
        console.failed(venv, _venv_advice(platform))
        return 1
    deps = steps.install_dependencies(console, root, platform, uv)
    if not deps.ok:
        console.failed(deps, "The Python dependencies did not install, so NextTex "
                             "cannot start.")
        return 1
    iroh = steps.install_iroh(console, root, platform, uv)
    if not iroh.ok:
        notes.append("no iroh build for this platform, so a project cannot be "
                     "shared with another person; everything else works")
    resvg = steps.install_resvg(console, root, platform, uv)
    if not resvg.ok:
        notes.append("no resvg build for this platform, so an SVG figure goes "
                     "into a Word download as SVG unless rsvg-convert or "
                     "Inkscape is installed")

    # 2 -- TeX --------------------------------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(2)} TeX"))
    tex_choice = plan.choice("tex")
    if tex_choice == "present":
        console.skipped("already here", result.tex_dir)
    elif tex_choice == "none":
        console.skipped("skipped", "NextTex will start but cannot typeset")
        notes.append("no TeX, so builds will fail until one is installed. "
                     "Run this installer again once there is.")
    else:
        tex = steps.install_tex(console, root, platform, tex_choice)
        if not tex.ok:
            console.failed(tex, "TeX did not install. Everything else is fine; "
                                "run the installer again to retry just this.")
            notes.append("TeX did not install, so builds will fail")
        else:
            _record_tex(tex_choice)
            if platform == "macos" and tex_choice == "tinytex":
                _say_how_to_put_tex_on_path(console)

    # Whatever happened above, TeX's own directory goes on PATH before
    # anything asks what is installed.  This used to run only where TinyTeX
    # had just been installed, which is the one case where it was least
    # needed: a machine that already had TeX skipped it, `shutil.which`
    # then found no tlmgr, and the install said "no tlmgr, so latexmk,
    # biber, synctex, chktex and texcount are still missing" with tlmgr and
    # latexmk both present in a directory it had just printed on screen.
    # It exited successfully, which is the worst version of that.
    _add_tex_to_path()

    # Asked again, not read off the survey.  The survey ran before TinyTeX
    # existed, so on a fresh machine it said there was no tlmgr and no way
    # to add anything with it, which was true then and false now.  Trusting
    # that stale answer left every new install without latexmk, biber,
    # synctex, chktex or texcount: a NextTex that starts, opens a project,
    # and fails on its first full build.
    missing = _missing_tex_extras(result.tex_dir)
    tlmgr = tex_tool("tlmgr", result.tex_dir)
    if missing and tlmgr:
        extras = steps.install_tex_extras(console, root, missing, tlmgr)
        if not extras.ok:
            notes.append("tlmgr could not add " + ", ".join(missing)
                         + _tlmgr_said(extras)
                         + "; NextTex says which are missing at startup")
    elif missing:
        notes.append("no tlmgr, so " + ", ".join(missing) + " are still "
                     "missing; a project that uses them will not build")

    # 3 -- the writing agent -------------------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(3)} Writing agent"))
    agent = plan.choice("agent")
    if agent == "claude" and result.claude:
        console.skipped("the Claude CLI is already here",
                        "you sign in from the browser, not here")
    elif agent == "claude":
        installed = steps.install_claude_cli(console, platform)
        if not installed.ok:
            console.failed(installed,
                           "The Claude CLI did not install. Nothing else is "
                           "affected: choose OpenAI or no agent on the first "
                           "screen, or add Claude later from the settings sheet.")
            notes.append("the Claude CLI did not install; you can add it later "
                         "from Settings -> Change without reinstalling")
            agent = "none"
    elif agent in ("codex", "agy", "dsh"):
        console.skipped("nothing to install", "TexBang probes the CLI you already installed")
    else:
        console.skipped("none", "everything except the agent works exactly the same")

    # 4 -- the interface -----------------------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(4)} Interface"))
    fetched = steps.fetch_interface(console, root, platform)
    if not fetched.ok:
        if result.node_ok:
            console.note("building it here instead")
            built = steps.build_interface(console, root)
            if not built.ok:
                console.failed(built, "Could not download or build the interface.")
                return 1
        elif result.interface_present:
            console.note("keeping the interface already built")
            notes.append("could not download the interface for this commit; the "
                         "one already here is being used")
        else:
            console.failed(fetched,
                           "Could not download the interface, and there is no "
                           "Node here to build one. Check your connection, or "
                           "install Node 22.13 or newer from https://nodejs.org and run "
                           "this again.")
            return 1

    # 5 -- how it listens ----------------------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(5)} Listening"))
    bind = plan.choice("bind")
    cert = key = ""
    if bind != "localhost":
        made = steps.generate_certificate(console, root, instance)
        if made.ok:
            cert = str(state_home() / "cert.pem")
            key = str(state_home() / "key.pem")
        else:
            console.note("the certificate step did not finish; falling back to "
                         "localhost only")
            bind = "localhost"
    wrote = steps.write_config(console, root, platform, bind=bind, cert=cert,
                               key=key, provider=agent, instance=instance)
    if not wrote.ok:
        console.failed(wrote, "The configuration could not be written.")
        return 1
    for line in wrote.output:
        console.note("  " + line)

    # 6 -- starting at login --------------------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(6)} At login"))
    if plan.choice("service") == "yes":
        install_service(console, root, platform, instance, result, notes)
    else:
        console.skipped("not set up", _start_yourself(root, platform))

    # 7 -- a shortcut on the desktop -----------------------------------------
    console.write("")
    console.note(console.bold(f"{counter(7)} Desktop"))
    if plan.choice("shortcut") == "yes":
        install_shortcut(console, root, platform, instance, notes)
    else:
        console.skipped("not made", "open NextTex from the address below")

    ready(console, root, platform, instance, notes, agent,
          started=plan.choice("service") == "yes")
    return 0


def install_shortcut(console: Console, root: Path, platform: str,
                     instance: str, notes: list) -> None:
    """Put something double-clickable where the person will find it.

    It is never worth failing an install over.  Somebody whose desktop is
    read-only, or who has no desktop at all, has a working NextTex either
    way, and the address is printed a few lines below regardless.  So every
    outcome here is a note at worst.
    """
    from . import desktop

    if platform == "windows":
        # Through `Console.run`, like every other child process, and in
        # PowerShell because a .lnk is a COM object and because only
        # GetFolderPath knows where the desktop is once OneDrive has moved
        # it.
        made = console.run("Making the desktop shortcut",
                           desktop.shortcut_argv(root, instance), cwd=root)
        if not made.ok:
            notes.append("the desktop shortcut could not be made; nothing "
                         "else is affected and the address below still works")
        return

    try:
        where = desktop.write(root, platform, Path.home(),
                              steps.venv_python(root, platform), instance)
    except OSError as error:
        console.skipped("not made", str(error))
        notes.append("the desktop shortcut could not be made; nothing else "
                     "is affected and the address below still works")
        return
    if where is None:
        console.skipped("no desktop here", "nothing to put a shortcut on")
    else:
        console.done(str(where))


def install_service(console: Console, root: Path, platform: str, instance: str,
                    result, notes: list) -> None:
    home = Path.home()
    state = state_home()
    if platform == "windows":
        registered = console.run("Registering the login task",
                                 service_mod.register_task_argv(root, instance),
                                 cwd=root)
        if not registered.ok:
            notes.append("could not arrange a login start; start it yourself "
                         "with: " + _start_yourself(root, platform))
        return
    if result.service == "launchd":
        path = service_mod.plist_path(home, instance)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(service_mod.launchd_plist(root, home, state, instance,
                                                  tools=_tool_dirs(result)),
                        encoding="utf-8")
        console.note(f"  launch agent written to {path}")
        # A second install replaces the agent, and launchd only reads the
        # plist on load, so the old one is unloaded first.  Only when it is
        # loaded: unloading an agent that is not prints an I/O error and
        # "try running as root", which a first install used to show.
        if service_mod.launchd_loaded(service_mod.plist_label(instance)):
            console.run("Unloading the old agent", ["launchctl", "unload", str(path)])
        loaded = console.run("Starting NextTex", ["launchctl", "load", str(path)])
        if not loaded.ok:
            notes.append(f"could not load the launch agent; try: launchctl load {path}")
        return
    if result.service == "systemd":
        path = service_mod.unit_path(home, instance,
                                     os.environ.get("XDG_CONFIG_HOME", ""))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(service_mod.systemd_unit(root, home, state, instance,
                                                 tools=_tool_dirs(result)),
                        encoding="utf-8")
        console.note(f"  unit written to {path}")
        console.run("Reloading systemd", ["systemctl", "--user", "daemon-reload"])
        name = service_mod.unit_name(instance)
        started = console.run("Starting NextTex",
                              ["systemctl", "--user", "enable", "--now", name])
        if not started.ok:
            notes.append(f"could not start the unit; try: systemctl --user start {name}")
            return
        linger = console.run("Keeping it running after you log out",
                             ["loginctl", "enable-linger", os.environ.get("USER", "")])
        if not linger.ok:
            notes.append("run 'sudo loginctl enable-linger "
                         f"{os.environ.get('USER', '')}' to keep it running "
                         "after you log out")
        return
    console.skipped("no service manager here", _start_yourself(root, platform))


def ready(console: Console, root: Path, platform: str, instance: str,
          notes: list, agent: str, started: bool = False) -> None:
    console.rule("Ready")
    env = dict(os.environ)
    env["NEXTTEX_INSTANCE"] = instance
    python = steps.venv_python(root, platform)
    url = console.run("Working out the address",
                      [str(python), str(root / "server" / "run.py"), "--print-url"],
                      cwd=root, env=env)
    console.write("")
    for line in url.output:
        console.note(line.strip())
    console.write("")
    # Printing an address is not the same as there being something at it.
    # This step used to end here, so an install whose server had died on
    # startup still printed a link and the word Ready, and the first thing
    # the person saw was their browser saying the site could not be reached.
    # Nothing in the install had been checked against the one fact that
    # matters.
    if started:
        port = _port_of(url.output)
        if port and not _answers(port):
            # The instance's own directory, not the default one: a named
            # instance's log is in nexttex-NAME, and the note sent people to
            # the other install's file.
            notes.append(
                "NextTex was started but nothing is answering on port "
                f"{port} yet. The link above will not open until it is. "
                f"Look in {state_home() / 'server.err.log'}, and you can "
                "always start it yourself with " + _start_yourself(root, platform)
            )
    console.paragraph("That link contains your access token. Anyone with it "
                      "can read and edit your projects, so treat it like a "
                      "password.")
    if agent == "none":
        console.write("")
        console.paragraph("No agent installed. You can add one later from "
                          "Settings -> Change, without reinstalling.")
    if notes:
        console.write("")
        console.note(console.bold("Not everything was perfect:"))
        for note in notes:
            console.paragraph(note, lead="  ")
    if console.log is not None:
        console.write("")
        console.note(f"Log of everything above: {console.log}")
    console.write("")


# ---------------------------------------------------------------------------
# Small things


#: The tools the server runs that the survey looks for on PATH, and so
#: the ones whose directories the service has to be given.
SERVICE_TOOLS = ("git", "pdftotext", "pandoc", "tailscale", "claude")


def _tool_dirs(result) -> list:
    """The directories the survey found the server's tools in.

    What the survey reports as found has to be what the server finds, and
    a service started at login does not have the shell's PATH the survey
    ran under; `service.service_path` says why that mattered.
    """
    dirs: list = []
    for finding in result.findings:
        if finding.key in SERVICE_TOOLS and finding.kind == PRESENT and finding.where:
            directory = str(Path(finding.where).parent)
            if directory not in dirs:
                dirs.append(directory)
    return dirs


def _venv_advice(platform: str) -> str:
    if platform == "windows":
        return "Could not create the virtual environment."
    return ("Could not create the virtual environment. On Debian or Ubuntu:\n"
            "      sudo apt install python3-venv\n"
            "    then run this again.")


def _start_yourself(root: Path, platform: str) -> str:
    if platform == "windows":
        return r".venv\Scripts\python.exe server\run.py"
    return ".venv/bin/python server/run.py"




def _port_of(lines: list) -> int:
    """The port out of whatever `run.py --print-url` printed, or 0."""
    import re

    for line in lines:
        found = re.search(r"https?://[^\s/]+:(\d+)", line)
        if found:
            return int(found.group(1))
    return 0


def _answers(port: int, timeout: float = 20.0) -> bool:
    """Whether anything accepts a connection on the loopback port.

    Generous, because a first start has an interpreter to load and a
    configuration to read, and impatient afterwards, because a server that
    is going to answer at all answers quickly once it is up.
    """
    import socket
    import time

    deadline = time.monotonic() + timeout
    while True:
        with socket.socket() as probe:
            probe.settimeout(1.0)
            try:
                probe.connect(("127.0.0.1", port))
                return True
            except OSError:
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def _tlmgr_said(result) -> str:
    """tlmgr's own reason for a failure, as a clause for the closing note.

    `last_lines` already leaves out the repository line tlmgr ends nearly
    every run with, and the rules around its warnings.
    """
    said = result.last_lines(1)
    return f' (it said "{said[0]}")' if said else ""


def _missing_tex_extras(tex_dir=None) -> list:
    """Which of the five a project needs are still missing, asked now.

    A project that uses biber or chktex must not fail on its first build,
    and the answer changes the moment TinyTeX finishes installing.

    `tex_dir` is consulted as well as PATH, through the same `tex_tool` the
    survey uses.  A bare `shutil.which` here reported `latexmk` missing on
    a machine that had it, because TinyTeX's bin directory is not on PATH
    by default.
    """
    return [name for name in TEX_EXTRAS if not tex_tool(name, tex_dir)]


def _add_tex_to_path() -> None:
    """TeX's directories onto this process's PATH, the chosen one first.

    Built in one go. Prepending each hint in turn put the last one found
    first, the inversion `ensure_tex_on_path` was cured of on 23 September
    2026, and on a machine with two TeXs that decided which one the extras
    below were installed into.
    """
    from ..tools import TEX_HINTS, named_tex_dir, recorded_tex_dir

    current = os.environ.get("PATH", "").split(os.pathsep)
    ahead: list[str] = []
    for hint in [named_tex_dir(), recorded_tex_dir(), *TEX_HINTS]:
        if hint is not None and hint.is_dir() and str(hint) not in ahead:
            ahead.append(str(hint))
    rest = [entry for entry in current if entry not in ahead]
    os.environ["PATH"] = os.pathsep.join([*ahead, *rest])


def _say_how_to_put_tex_on_path(console: Console) -> None:
    """The one line a Mac writer adds to have TeX in their own terminal.

    TinyTeX is installed there with `--no-path`, for the reason
    `steps.tinytex_unix_argv` gives, so NextTex finds it and a terminal
    does not.  The line is printed whole, never wrapped, to be copied.
    """
    from ..tools import distribution_dir

    directory = distribution_dir("tinytex")
    if directory is None:
        return
    console.paragraph("NextTex finds this TeX by itself. To use it in a "
                      "terminal as well, add this line to ~/.zshrc:")
    console.note(f'  export PATH="{_tilde(directory).replace("~", "$HOME", 1)}:$PATH"')


def _record_tex(choice: str) -> None:
    """Write down which TeX this install was told to use.

    The server's search reads it ahead of the fixed list, so a machine that
    already had a TinyTeX and was given MiKTeX on request builds with the
    MiKTeX, engine and package tree both. Nothing is recorded when the
    distribution's directory cannot be found, and then the list decides as
    it always has.
    """
    from ..config import Settings
    from ..tools import distribution_dir

    directory = distribution_dir(choice)
    if directory is None:
        return
    settings = Settings.load()
    if settings.tex != str(directory):
        settings.tex = str(directory)
        settings.save()


def _tidy_stray_state(console: Console, platform: str) -> None:
    """Remove the empty directory the old Windows installer left behind.

    It made `%LOCALAPPDATA%\\nexttex` and never used it -- config actually
    lands in `~\\.local\\share\\nexttex`, which is what `state_home()` says on
    every platform.  Only removed when it is empty, so a machine that
    somehow does keep something there loses nothing.
    """
    if platform != "windows":
        return
    stray = os.environ.get("LOCALAPPDATA")
    if not stray:
        return
    path = Path(stray) / "nexttex"
    if path.is_dir() and not any(path.iterdir()):
        try:
            path.rmdir()
        except OSError:
            pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n  Stopped. Nothing else was installed.")
        sys.exit(130)
