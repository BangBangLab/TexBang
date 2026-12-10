"""Start NextTex, on one address or two.

uvicorn binds a single socket per server object, so "reachable at localhost
*and* over Tailscale" means two servers sharing one event loop.  They serve
the same application object, so there is one registry, one set of open
projects and one agent per project no matter which address the browser
came in on.

Loopback is served as plain HTTP: nothing leaves the machine, and a
self-signed certificate on localhost costs the user a browser warning for
no gain.  Anything reachable from another machine is served over TLS.
"""

from __future__ import annotations

# First, before anything slow is imported: the clock the start's own timing
# is read against. See `StartClock`.
import time

_RAN_AT = time.monotonic()

import argparse
import asyncio
import atexit
import signal
import logging
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nexttex import diag, lifeline
from nexttex.config import Settings, ensure_tex_on_path, missing_tools, required_missing


def _process_age() -> float | None:
    """Seconds since this process was created, or None where that cannot be
    asked: the interpreter's own start and the imports it makes before this
    file runs, which on a machine whose antivirus reads the whole virtual
    environment is most of the wait."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if not ctypes.windll.kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user),
            ):
                return None
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            # FILETIME counts 100 ns intervals from 1601; the epoch is
            # 11644473600 s later.
            return max(0.0, time.time() - (ticks / 1e7 - 11644473600))
        with open("/proc/self/stat", encoding="ascii") as stat:
            fields = stat.read().rsplit(")", 1)[1].split()
        with open("/proc/uptime", encoding="ascii") as uptime:
            up = float(uptime.read().split()[0])
        return max(0.0, up - int(fields[19]) / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError, AttributeError):
        return None


class StartClock:
    """How long each part of a start took, said once in the log.

    A logon-started server on the Windows laptop took five minutes to
    answer on 23 September 2026 where the same build from the desktop
    shortcut took twenty-five seconds, and nothing said where the time
    went: a cold disk, an antivirus reading a 400 MB virtual environment
    and a freshly installed MiKTeX were all plausible and none was
    measured. This is the measurement, one line in server.log per start.
    """

    def __init__(self, ran_at: float, age: float | None) -> None:
        self.last = ran_at
        self.before = age - (time.monotonic() - ran_at) if age is not None else None
        self.steps: list[tuple[str, float]] = []

    def mark(self, name: str) -> None:
        now = time.monotonic()
        self.steps.append((name, now - self.last))
        self.last = now

    def line(self) -> str:
        parts = []
        total = sum(seconds for _, seconds in self.steps)
        if self.before is not None:
            parts.append(f"the interpreter {self.before:.1f} s before this file ran")
            total += self.before
        parts += [f"{name} {seconds:.1f} s" for name, seconds in self.steps]
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        return f"{stamp} Answering after {total:.1f} s: " + ", ".join(parts) + "."


CLOCK = StartClock(_RAN_AT, _process_age())
CLOCK.mark("imports")


class _Server(uvicorn.Server):
    """uvicorn's server, marking the end when it is asked to stop.

    uvicorn catches SIGTERM and SIGINT, shuts down, and then raises the
    signal again, so neither `main`'s `finally` nor an exit hook runs for
    the most ordinary stop there is, a service manager's. Marked here, at
    the moment the signal arrives, or every stop and every restart of the
    unit would be reported at the next start as a server that ended
    without a word."""

    def handle_exit(self, sig, frame) -> None:
        try:
            name = signal.Signals(sig).name
        except (ValueError, TypeError):
            name = str(sig)
        lifeline.stopped(f"asked to stop ({name})")
        # And a limit on how long the stop may take; see
        # `lifeline.stop_deadline`.
        lifeline.stop_deadline(_LOOP)
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets=None) -> None:
        # The event streams end first, so the wait for open responses
        # below is a wait for nothing; `GRACE` is for anything else.
        from server import main

        main.STOPPING.set()
        await super().shutdown(sockets)


#: The loop the servers run on, for the stop deadline's list of tasks.
_LOOP: asyncio.AbstractEventLoop | None = None

#: How long a stop waits for open responses before cancelling them. Every
#: open tab holds an event stream that never finishes by itself, and
#: uvicorn's default is to wait for it for ever, so a stop with a tab open
#: lasted until systemd killed the process 90 s later.
GRACE = 3


def tailscale_address() -> str | None:
    """This machine's tailnet address, if Tailscale is up."""
    import json
    import subprocess

    try:
        out = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        ).stdout
        status = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    addresses = (status.get("Self") or {}).get("TailscaleIPs") or []
    for address in addresses:
        if ":" not in address:      # IPv4 first; it is what people type
            return address
    return addresses[0] if addresses else None


def in_use(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return True
    return False


def _log_warnings_to_stderr() -> None:
    # uvicorn is kept quiet -- an access log line per keystroke is noise --
    # but that left NextTex's own warnings with nowhere to go, and the app
    # was silent through failures the writer could see on screen: a wedged
    # agent turn, a build task that died, a subscriber dropped.  Warnings
    # and worse now carry a timestamp and the name of what went wrong.
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        # With the date.  The launchers append this output to a log that
        # spans every run the install has made, and a bug report quotes the
        # end of that log; a time with no day cannot be placed against the
        # update that preceded it.
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def serve(settings: Settings) -> None:
    global _LOOP
    _LOOP = asyncio.get_running_loop()

    servers: list[uvicorn.Server] = []
    urls: list[str] = []

    bind_host = (settings.host or "127.0.0.1").strip() or "127.0.0.1"
    if settings.localhost or bind_host != "127.0.0.1":
        # `proxy_headers` is disabled in uvicorn because TexBang resolves
        # `X-Forwarded-For` explicitly in `server/deps.py` using only the
        # admin-configured `trusted_proxies` CIDRs.
        tls_kwargs: dict[str, str] = {}
        scheme = "http"
        if bind_host not in ("127.0.0.1", "localhost", "::1") and settings.certfile and Path(settings.certfile).is_file():
            tls_kwargs = {"ssl_certfile": settings.certfile, "ssl_keyfile": settings.keyfile}
            scheme = "https"
        config = uvicorn.Config(
            "server.main:app", host=bind_host, port=settings.port,
            log_level="warning", access_log=False, proxy_headers=False,
            timeout_graceful_shutdown=GRACE,
            **tls_kwargs,
        )
        servers.append(_Server(config))
        display_host = "127.0.0.1" if bind_host in ("0.0.0.0", "::") else bind_host
        urls.append(f"{scheme}://{display_host}:{settings.port}")

    remote = settings.lan_host or (tailscale_address() if settings.tailscale else "")
    if remote and remote != bind_host:
        if not (settings.certfile and Path(settings.certfile).is_file()):
            print(
                "  no certificate, so the tailnet address is not being served.\n"
                "  Run scripts/gen_cert.sh to create a TLS certificate.",
                file=sys.stderr,
            )
        else:
            config = uvicorn.Config(
                "server.main:app", host=remote, port=settings.port,
                ssl_certfile=settings.certfile, ssl_keyfile=settings.keyfile,
                log_level="warning", access_log=False, proxy_headers=False,
                timeout_graceful_shutdown=GRACE,
            )
            servers.append(_Server(config))
            urls.append(f"https://{remote}:{settings.port}")

    if not servers:
        print("Nothing to listen on. Pass --host or set localhost/tailscale in config.",
              file=sys.stderr)
        raise SystemExit(2)

    print("\nTexBang")
    for url in urls:
        print(f"  {url}/")
    from texbang.container import get_context
    ctx = get_context()
    if ctx.allow_self_register:
        print("  Self-reg   open (member accounts via email link; deployment-time immutable)")
    if not ctx.auth.has_users():
        token = ctx.auth.ensure_bootstrap_token()
        print(
            "\n  First-time setup (no administrator account exists yet):\n"
            f"    {urls[0]}/bootstrap?token={token}\n"
            "    Or run: ./texbang-cli init-admin"
        )
    print()

    async def keep_beating() -> None:
        """The heartbeat, every minute while serving; see nexttex/lifeline.py."""
        life = lifeline.current
        while life is not None and not any(server.should_exit for server in servers):
            life.beat()
            await asyncio.sleep(lifeline.EVERY)

    async def say_when_answering() -> None:
        while not all(server.started for server in servers):
            if any(server.should_exit for server in servers):
                return
            await asyncio.sleep(0.05)
        CLOCK.mark("listening")
        print(CLOCK.line())

    # One loop, both sockets.  If either fails to bind, the whole thing
    # stops: a half-started server that silently drops the address the user
    # actually types is worse than not starting.
    beating = asyncio.ensure_future(keep_beating())
    # The diagnostics sampler: loop lag, resources, the route summary.
    watching = asyncio.ensure_future(diag.watch())
    try:
        await asyncio.gather(
            *(server.serve() for server in servers), say_when_answering(),
        )
    finally:
        beating.cancel()
        watching.cancel()


def _print_version() -> None:
    """The version, the commit this install is on, and the one its
    interface was built from.  `nexttex/version.py` has the text and the
    reason there are three lines; `python -m nexttex.version` prints the
    same from a bare interpreter."""
    from nexttex.version import describe

    for line in describe():
        print(line)


def _keep_a_lifeline() -> str | None:
    """Start the heartbeat, say what the last server left, and listen for
    the ends Windows announces.

    A Windows server has been found gone in the morning twice with nothing
    anywhere to say why. What the previous one left is said first, so
    server.log places its end to within a minute; the console handler
    writes the event Windows sends a console process before ending it, a
    closed window, a logoff or a shutdown, to server.err.log while it still
    can. A process that is simply reaped sees nothing, and the next start
    says so.
    """
    from nexttex.paths import state_home
    from nexttex.version import VERSION

    state = state_home()
    said = lifeline.previous(state)
    if said:
        print(said)
    lifeline.current = lifeline.Lifeline(state, VERSION)
    lifeline.current.beat()
    atexit.register(lifeline.stopped, "exited")
    if sys.platform == "win32":
        _hear_windows()
    return said


def _keep_a_diagnostics_log(settings: Settings, previous: str | None) -> None:
    """Start `diagnostics.log`; see nexttex/diag.py. Its first line says
    what this server is and how the last one ended, the second half of
    which is what tells a crash from an update."""
    import server.main
    from nexttex import report
    from nexttex.paths import state_home
    from nexttex.version import VERSION

    secrets = [getattr(settings, key, "") for key in report.SECRET_KEYS]
    secrets += [s.get("hash", "") for s in getattr(settings, "sessions", []) or []
                if isinstance(s, dict)]
    try:
        diag.install(state_home(), secrets)
    except OSError as error:
        print(f"  note: no diagnostics log ({error})", file=sys.stderr)
        return
    diag.event("start", version=VERSION, commit=server.main.HEAD_AT_BOOT,
               pid=os.getpid(), python=sys.version.split()[0],
               previous=previous or "said goodbye")


#: What Windows calls the events a console process is told of before it
#: is ended; see SetConsoleCtrlHandler.
_CONSOLE_EVENTS = {
    0: "Ctrl-C", 1: "Ctrl-Break", 2: "the console window was closed",
    5: "the user logged off", 6: "the machine is shutting down",
}
_HANDLER = None


def _hear_windows() -> None:
    import ctypes

    global _HANDLER

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
    def handler(event: int) -> bool:
        what = _CONSOLE_EVENTS.get(event, f"console event {event}")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            print(f"{stamp} Windows said: {what}", file=sys.stderr, flush=True)
        except Exception:
            pass
        lifeline.stopped(f"Windows said: {what}")
        return False   # and let Windows go on to end the process

    _HANDLER = handler   # kept, or the callback is collected under Windows
    try:
        ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)
    except (AttributeError, OSError):
        pass


def _log_to_state() -> None:
    """Point file descriptors 1 and 2 at the state directory's logs."""
    from nexttex.paths import state_home

    state = state_home()
    state.mkdir(parents=True, exist_ok=True)
    for name, fd in (("server.log", 1), ("server.err.log", 2)):
        handle = os.open(str(state / name), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.dup2(handle, fd)
        os.close(handle)
    sys.stdout = os.fdopen(1, "w", buffering=1, encoding="utf-8", errors="replace", closefd=False)
    sys.stderr = os.fdopen(2, "w", buffering=1, encoding="utf-8", errors="replace", closefd=False)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run TexBang.")
    parser.add_argument("--host", default="",
                        help="bind address (default: 127.0.0.1, or TEXBANG_HOST)")
    parser.add_argument("--port", type=int, help="override the configured port")
    parser.add_argument("--version", action="store_true",
                        help="print the version and commit this install is on, and exit")
    parser.add_argument("--report", action="store_true",
                        help="print a diagnostics report for a bug report and exit")
    parser.add_argument("--instance", default="",
                        help="which named instance this is; the same as setting NEXTTEX_INSTANCE")
    parser.add_argument("--log-to-state", action="store_true",
                        help="append stdout and stderr to server.log and server.err.log in the state directory")
    parser.add_argument("--allow-self-register", action="store_true",
                        help="allow non-admin users to self-register by email link (deployment-time only, immutable after boot; same as TEXBANG_ALLOW_SELF_REGISTER=1)")
    parser.add_argument("--ssh-port", type=int, default=0,
                        help="TCP port for the isolated Git-over-SSH server (e.g. 2222; same as TEXBANG_SSH_PORT)")
    parser.add_argument("--ssh-host", default="",
                        help="bind address for the isolated Git-over-SSH server (default: 0.0.0.0; same as TEXBANG_SSH_HOST)")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    arguments = parser.parse_args(argv)

    if arguments.instance:
        os.environ["NEXTTEX_INSTANCE"] = arguments.instance
    if arguments.allow_self_register:
        os.environ["TEXBANG_ALLOW_SELF_REGISTER"] = "1"
    if arguments.ssh_port:
        os.environ["TEXBANG_SSH_PORT"] = str(arguments.ssh_port)
    if arguments.ssh_host:
        os.environ["TEXBANG_SSH_HOST"] = arguments.ssh_host.strip()
    if arguments.log_to_state:
        _log_to_state()
        from nexttex.winproc import quiet_children

        quiet_children()

    if arguments.version:
        _print_version()
        return
    if arguments.report:
        from nexttex import report

        sys.stdout.write(report.compose(
            root=Path(__file__).resolve().parent.parent,
            source="server/run.py --report",
        ))
        return

    settings = Settings.load()
    CLOCK.mark("settings")
    env_host = os.environ.get("TEXBANG_HOST", "").strip()
    if arguments.host:
        settings.host = arguments.host.strip()
    elif env_host:
        settings.host = env_host
    if arguments.port:
        settings.port = arguments.port

    ensure_tex_on_path()
    for item in required_missing():
        print(f"  missing: {item}", file=sys.stderr)
    for item in missing_tools():
        print(f"  note: {item}")
    CLOCK.mark("finding TeX")

    bind_host = (settings.host or "127.0.0.1").strip() or "127.0.0.1"
    remote = settings.lan_host or (tailscale_address() if settings.tailscale else None)
    hosts_to_check = [
        bind_host if (settings.localhost or bind_host != "127.0.0.1") else None,
        remote if remote != bind_host else None,
    ]
    for host in filter(None, hosts_to_check):
        if in_use(host, settings.port):
            print(f"Port {settings.port} is already in use on {host}. "
                  f"Stop the other TexBang, or set a different port.",
                  file=sys.stderr)
            raise SystemExit(1)
    CLOCK.mark("the port")

    # Imported here rather than by uvicorn inside `serve`, so its cost is a
    # step of its own; uvicorn then finds it already in `sys.modules`.
    import server.main  # noqa: F401

    CLOCK.mark("the app")

    # Before the diagnostics log, whose handler on the root logger would
    # otherwise make `basicConfig` a no-op and leave the journal silent.
    _log_warnings_to_stderr()
    previous = _keep_a_lifeline()
    _keep_a_diagnostics_log(settings, previous)

    try:
        asyncio.run(serve(settings))
    except KeyboardInterrupt:
        lifeline.stopped("interrupted from the keyboard")
    finally:
        lifeline.stopped("exited")


if __name__ == "__main__":
    main()
