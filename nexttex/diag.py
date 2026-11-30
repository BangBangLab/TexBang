"""The install's own record of how it is doing, kept while it runs.

The journal holds warnings and tracebacks and nothing else, which answers
"what broke" and never "what was slow", "what was the browser seeing" or
"was it getting worse". This is the rest: one JSON object per line in
`diagnostics.log` in the state directory, rotated at five megabytes and
kept to five files, so a week of use is there for a review and a year of it
cannot fill the disk.

What it holds, by `kind`:

- `start` and `stopped`: each server's life, the stop with the reason
  `lifeline` was given, so an update restart and a crash read differently.
- `log`: every warning and worse any logger raised, with its traceback.
- `exception`: what nothing caught, on the loop, a thread, or the process.
- `lag`: a second in which the event loop was held for more than a quarter
  of one, with the requests that were in flight, and for a hold of more
  than `HELD_NOTE` seconds the loop thread's stack as it was during it.
- `sample`: each minute, memory, file descriptors, threads, child
  processes, CPU and load, and whatever gauges the app registered.
- `routes`: each five minutes, per route template, the count, the failures
  and the 50th and 95th percentile and the longest time.
- `request`: a single request that failed with a 5xx or was slow.
- `build`, `turn`, `socket`, `sync-slow`, `client`: a finished build, a
  finished agent turn, an editing socket's end, a slow editing message,
  and what the browser reported.

Nothing is written until `install` is called, which `server/run.py` does
and the tests do only where they mean to, so importing the app writes
nothing. Every string passes through `report.redact` first, the same pass
a bug report gets, so the token and the home directory never land here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import report

FILE = "diagnostics.log"
MAX_BYTES = 5 * 1024 * 1024
#: Rotated files kept beside the live one: five in all.
BACKUPS = 4

#: How often the loop is asked to wake, and how late it may be before that
#: is worth a line.
LAG_EVERY = 1.0
LAG_NOTE = 0.25
#: A hold longer than this has the loop thread's stack taken while it
#: lasts, by a thread of its own, looking this often; at most this many of
#: the innermost frames are kept.
HELD_NOTE = 2.0
HELD_CHECK = 0.25
#: While a hold lasts, the stack is taken again this often, and the last
#: one taken goes in the line as `held_last`.
HELD_AGAIN = 10.0
HELD_FRAMES = 25
#: A busy server, as opposed to one long stall. 4.53.0 on 18 November 2026
#: and 4.54.3 on 28 November each held 83 to 95 per cent of a core for
#: over thirty hours, idle, and the loop woke 300 to 400 ms late every
#: second with nothing in flight; no hold reached `HELD_NOTE`, so in
#: 64 hours not one stack was taken and the log cannot say what ran.
#: The sampler waking late this many times in a row, or the process using
#: more than `HOT_CPU` per cent of a core in `HOT_SAMPLES` samples in a
#: row, which a thread spinning off the loop shows and the lag does not,
#: starts a profile: every thread's stack every `HOT_TICK` for `HOT_SPAN`,
#: and each thread's CPU over the same span. At most one per `HOT_EVERY`.
HOT_AFTER = 30
HOT_CPU = 60.0
HOT_SAMPLES = 3
HOT_SPAN = 10.0
HOT_TICK = 0.02
HOT_EVERY = 1800.0
#: Frames kept a stack, and stacks kept a thread, in the line.
HOT_FRAMES = 14
HOT_TOP = 5
SAMPLE_EVERY = 60.0
ROUTES_EVERY = 300.0

#: A request slower than this gets its own line.
SLOW_REQUEST = 2.0
#: Routes that wait on a build, a model, the network or a large copy, and
#: are slow by design; they get a line only past this.
SLOW_BY_DESIGN = 60.0
LONG_ROUTES = (
    "/compile", "/agent/ask", "/scripts/run", "/library/", "/tex/install",
    "/claude/install", "/claude/login", "/api/update", "/history/export",
    "/download", "/submit", "/context/distill", "/bib/fix", "/equation",
    "/git/", "/upload", "/collab/", "/api/host", "/previews", "/duplicate",
    "/relocate", "/api/projects/create", "/open", "/export",
)
#: Answers a route gives by design, which are not failures: the PDF route
#: answers 503 while a build is rewriting the file, and the page keeps the
#: one it has. The first review counted it as a server error.
EXPECTED = {("GET", "/api/projects/{project_id}/pdf", 503)}
#: An editing message that held the loop for this long.
SLOW_MESSAGE = 0.25
#: Durations kept per route per window; past this every other one is kept,
#: which keeps the percentiles honest and the memory bounded.
KEEP_PER_ROUTE = 4000

_logger = logging.getLogger("nexttex.diag")
_logger.propagate = False
_logger.setLevel(logging.INFO)

_secrets: list[str] = []
_home = ""
_hooks: dict[str, Any] = {}
_copy: logging.Handler | None = None
_file: logging.Handler | None = None

#: Name to callable, read at each sample: `server/main.py` registers the
#: open sessions, the event-stream watchers and the like.
gauges: dict[str, Callable[[], Any]] = {}

#: Requests being answered now, id to (scope, started), so a lag line can
#: say what was running when the loop stalled.
inflight: dict[int, tuple[dict, float]] = {}

_routes: dict[str, dict] = {}
_routes_since = time.monotonic()


def active() -> bool:
    return _file is not None


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return report.redact(value, _secrets, _home)
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, float):
        return round(value, 3)
    if value is None or isinstance(value, (bool, int)):
        return value
    return _clean(str(value))


def event(kind: str, **fields: Any) -> None:
    """One line, or nothing when the log is not installed. Never raises: a
    record of trouble that causes trouble is worse than none."""
    if _file is None:
        return
    try:
        record = {"at": datetime.now().isoformat(timespec="milliseconds"),
                  "kind": kind, **_clean(fields)}
        _logger.info(json.dumps(record, ensure_ascii=False))
    except Exception:
        pass


def trace_of(error: BaseException | None) -> str:
    if error is None:
        return ""
    return "".join(traceback.format_exception(type(error), error, error.__traceback__))[-6000:]


class _Copy(logging.Handler):
    """Every warning and worse, from any logger, into the file as well."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("nexttex.diag"):
            return
        trace = ""
        if record.exc_info and record.exc_info[1] is not None:
            trace = trace_of(record.exc_info[1])
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        event("log", level=record.levelname, logger=record.name,
              message=message[:4000], trace=trace)


def install(state: Path, secrets=(), home: str | None = None) -> Path:
    """Start writing. Returns the file. Calling it again moves the file.

    Call it after the root logger's own stderr handler is in place: this
    adds a handler there too, and `logging.basicConfig` does nothing to a
    root logger that has one, so the journal would lose every warning."""
    global _secrets, _home, _copy, _file
    uninstall()
    state.mkdir(parents=True, exist_ok=True)
    path = state / FILE
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(handler)
    _file = handler
    _secrets = [s for s in secrets if isinstance(s, str) and s]
    _home = home if home is not None else str(Path.home())

    _copy = _Copy(level=logging.WARNING)
    logging.getLogger().addHandler(_copy)
    # uvicorn's own loggers do not propagate to the root, and its
    # "Exception in ASGI application" is the traceback most worth having.
    logging.getLogger("uvicorn").addHandler(_copy)

    _hooks["sys"] = sys.excepthook
    _hooks["thread"] = threading.excepthook
    _hooks["unraisable"] = sys.unraisablehook

    def on_process(kind, error, tb):
        event("exception", where="process", error=f"{kind.__name__}: {error}",
              trace="".join(traceback.format_exception(kind, error, tb))[-6000:])
        _hooks["sys"](kind, error, tb)

    def on_thread(args):
        if args.exc_type is not SystemExit:
            event("exception", where=f"thread {getattr(args.thread, 'name', '?')}",
                  error=f"{args.exc_type.__name__}: {args.exc_value}",
                  trace=trace_of(args.exc_value))
        _hooks["thread"](args)

    def on_unraisable(args):
        event("exception", where="unraisable", error=f"{args.exc_type.__name__}: {args.exc_value}",
              message=str(args.err_msg or ""), trace=trace_of(args.exc_value))
        _hooks["unraisable"](args)

    sys.excepthook = on_process
    threading.excepthook = on_thread
    sys.unraisablehook = on_unraisable
    return path


def uninstall() -> None:
    """Stop writing and put every hook back; for the tests, and for a
    second `install`."""
    global _copy, _file
    if _file is not None:
        _logger.removeHandler(_file)
        _file.close()
        _file = None
    if _copy is not None:
        logging.getLogger().removeHandler(_copy)
        logging.getLogger("uvicorn").removeHandler(_copy)
        _copy = None
    if "sys" in _hooks:
        sys.excepthook = _hooks.pop("sys")
    if "thread" in _hooks:
        threading.excepthook = _hooks.pop("thread")
    if "unraisable" in _hooks:
        sys.unraisablehook = _hooks.pop("unraisable")
    _routes.clear()
    inflight.clear()


# ---------------------------------------------------------------------------
# Requests


def _load() -> list[float]:
    # Windows has no `os.getloadavg` at all, and the AttributeError that
    # left uncaught ended `watch` at the first stall it went to record:
    # the laptop's log had no lag or sample line after its first minute.
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        return []


def _long(route: str) -> bool:
    return any(part in route for part in LONG_ROUTES)


def route_of(scope: dict) -> str:
    """The route's template, `/api/projects/{project_id}/file`, never the
    path itself, which carries ids and file names; and for what no route
    matched, the first segment."""
    route = scope.get("route")
    template = getattr(route, "path", None)
    if template:
        return template
    path = str(scope.get("path") or "")
    if path.startswith("/assets/"):
        return "/assets/*"
    return "/" + path.strip("/").split("/", 1)[0] + ("/*" if path.count("/") > 1 else "")


def request_done(method: str, route: str, status: int, seconds: float) -> None:
    """Count one answered request, and say so at once if it failed or was
    slow past what its route allows."""
    if not active():
        return
    key = f"{method} {route}"
    stats = _routes.get(key)
    if stats is None:
        stats = _routes[key] = {"times": [], "n": 0, "errors": 0, "max": 0.0, "skip": 1}
    stats["n"] += 1
    stats["max"] = max(stats["max"], seconds)
    failed = status >= 500 and (method, route, status) not in EXPECTED
    if failed:
        stats["errors"] += 1
    if len(stats["times"]) >= KEEP_PER_ROUTE:
        stats["times"] = stats["times"][::2]
        stats["skip"] *= 2
    if stats["n"] % stats["skip"] == 0:
        stats["times"].append(seconds)
    limit = SLOW_BY_DESIGN if _long(route) else SLOW_REQUEST
    if failed or seconds > limit:
        event("request", method=method, route=route, status=status,
              ms=round(seconds * 1000))


def _percentile(ordered: list[float], fraction: float) -> float:
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def flush_routes() -> None:
    """One `routes` line for the window just ended, then a fresh window."""
    global _routes_since
    now = time.monotonic()
    if _routes:
        summary = {}
        for key, stats in sorted(_routes.items()):
            ordered = sorted(stats["times"])
            summary[key] = {
                "n": stats["n"], "errors": stats["errors"],
                "p50": round(_percentile(ordered, 0.5) * 1000),
                "p95": round(_percentile(ordered, 0.95) * 1000),
                "max": round(stats["max"] * 1000),
            }
        event("routes", window_s=round(now - _routes_since), routes=summary)
    _routes.clear()
    _routes_since = now


# ---------------------------------------------------------------------------
# The process


def _proc_status() -> dict:
    found: dict = {}
    try:
        text = Path("/proc/self/status").read_text()
    except OSError:
        return found
    for line in text.splitlines():
        name, _, value = line.partition(":")
        if name in ("VmRSS", "VmHWM"):
            found[name] = int(value.split()[0]) // 1024
    return found


def _children() -> int | None:
    try:
        total = 0
        for task in Path("/proc/self/task").iterdir():
            total += len((task / "children").read_text().split())
        return total
    except OSError:
        return None


def resources(cpu_before: tuple[float, float] | None = None) -> dict:
    """What the process holds now. Linux reads `/proc`; elsewhere what the
    standard library can say."""
    found: dict = {}
    status = _proc_status()
    if status:
        found["rss_mb"] = status.get("VmRSS")
        found["peak_mb"] = status.get("VmHWM")
    else:
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            found["peak_mb"] = peak // (1024 * 1024 if sys.platform == "darwin" else 1024)
        except Exception:
            pass
    try:
        found["fds"] = len(os.listdir("/proc/self/fd"))
    except OSError:
        pass
    found["threads"] = threading.active_count()
    children = _children()
    if children is not None:
        found["children"] = children
    try:
        found["load"] = [round(x, 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        pass
    if cpu_before is not None:
        used, at = cpu_before
        times = os.times()
        elapsed = time.monotonic() - at
        if elapsed > 0:
            found["cpu_pct"] = round(100 * (times.user + times.system - used) / elapsed, 1)
    for name, read in list(gauges.items()):
        try:
            found[name] = read()
        except Exception as error:
            found[name] = f"unreadable: {type(error).__name__}"
    return found


def _cpu_now() -> tuple[float, float]:
    times = os.times()
    return times.user + times.system, time.monotonic()


def _in_flight(now: float) -> list[str]:
    return sorted(
        f"{scope.get('method', '')} {route_of(scope)} {round((now - started) * 1000)}ms"
        for scope, started in list(inflight.values())
    )[:10]


def _on_loop_exception(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    error = context.get("exception")
    event("exception", where="event loop", message=str(context.get("message") or ""),
          error=f"{type(error).__name__}: {error}" if error else "",
          trace=trace_of(error))
    previous = _hooks.get("loop")
    if previous is not None:
        previous(loop, context)
    else:
        loop.default_exception_handler(context)


def _stack_of(thread_id: int) -> list[str]:
    """A thread's stack as it is now, innermost last, one line a frame."""
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return []
    frames = traceback.extract_stack(frame)[-HELD_FRAMES:]
    return [f"{entry.filename}:{entry.lineno} {entry.name}" for entry in frames]


class _Watchdog(threading.Thread):
    """Takes the loop thread's stack while the loop is held.

    The sampler is a task on the loop, so it learns of a stall only once
    the stall is over, and by then whatever held the loop has returned.
    The stall of 29 October 2026 lasted 55 s with nothing in flight and
    the process at 88% CPU, and the log could say neither what ran nor
    where.  This thread reads `due`, when the sampler expects to wake, and
    once the loop is `HELD_NOTE` seconds past it takes the stack; the
    sampler's `lag` line carries it.

    And again every `HELD_AGAIN` seconds while the hold lasts, the last of
    which the line carries as `held_last` with how far into the hold it
    was taken. One stack two seconds in could not apportion the Windows
    laptop's 111 s hold of 13 November 2026, which a look for missing
    figures began and a hundred deletions may have continued.
    """

    def __init__(self, loop_thread: int) -> None:
        super().__init__(name="nexttex-loop-watchdog", daemon=True)
        self.loop_thread = loop_thread
        self.due: float | None = None
        self.held: list[str] | None = None
        self.held_last: list[str] | None = None
        self.held_last_at = 0.0
        self.taken_for: float | None = None
        self._taken_at = 0.0
        self.done = threading.Event()

    def _stack(self) -> list[str] | None:
        try:
            return _stack_of(self.loop_thread)
        except Exception:
            return None

    def run(self) -> None:
        while not self.done.wait(HELD_CHECK):
            due = self.due
            if due is None:
                continue
            now = time.monotonic()
            if self.taken_for != due:
                if now - due > HELD_NOTE:
                    self.held = self._stack()
                    self.held_last = None
                    self.taken_for, self._taken_at = due, now
            elif now - self._taken_at >= HELD_AGAIN:
                self.held_last = self._stack()
                self.held_last_at = now - due
                self._taken_at = now

    def take(self, due: float) -> list[str] | None:
        """The stack taken while the loop was held past `due`, once."""
        if self.taken_for != due or not self.held:
            return None
        held, self.held = self.held, None
        return held

    def take_last(self, due: float) -> tuple[list[str], float] | None:
        """The last stack taken during that hold, if a later one was."""
        if self.taken_for != due or not self.held_last:
            return None
        last, self.held_last = self.held_last, None
        return last, self.held_last_at


def _thread_cpu() -> dict[int, tuple[str, float]]:
    """This process's threads by native id, each with the kernel's name
    for it and the CPU seconds it has used. Linux only; empty elsewhere,
    where the profile still has its stacks."""
    found: dict[int, tuple[str, float]] = {}
    try:
        tids = os.listdir("/proc/self/task")
        tick = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, AttributeError):
        return found
    for tid in tids:
        try:
            with open(f"/proc/self/task/{tid}/stat", encoding="utf-8", errors="replace") as stat:
                raw = stat.read()
            # The name in brackets may hold spaces and brackets itself, so
            # the fields are counted from the last closing one: utime and
            # stime are the twelfth and thirteenth after it.
            name = raw[raw.find("(") + 1:raw.rfind(")")]
            fields = raw.rsplit(")", 1)[1].split()
            found[int(tid)] = (name, (int(fields[11]) + int(fields[12])) / tick)
        except (OSError, ValueError, IndexError):
            continue
    return found


def _frames(frame: Any, limit: int) -> list[str]:
    """A stack from its innermost frame, innermost last, without reading
    any source: `traceback.extract_stack` would, fifty times a second."""
    lines: list[str] = []
    while frame is not None and len(lines) < limit:
        code = frame.f_code
        lines.append(f"{code.co_filename}:{frame.f_lineno} {code.co_name}")
        frame = frame.f_back
    lines.reverse()
    return lines


def _waiting(stack: list[str]) -> bool:
    """Whether a sampled stack is a thread with nothing to do: the loop in
    its selector, a pool worker on its queue, a thread on a lock."""
    if not stack:
        return True
    innermost = stack[-1]
    return innermost.endswith((" select", " poll", " wait", " _wait_for_tstate_lock",
                               " get", " acquire", " sleep"))


def profile(loop_thread: int, span: float | None = None, every: float | None = None) -> dict:
    """What every thread ran, and what each cost, for `span` seconds.

    Sampling rather than tracing: a sampler costs the busy process nothing
    it would notice, and a stack seen in most of five hundred samples is
    the answer. The loop's stacks are kept apart from the rest, with the
    share of samples in which it was waiting in its selector, so "the loop
    was busy" and "a thread was busy and the loop waited for the GIL" read
    differently."""
    span = HOT_SPAN if span is None else span
    every = HOT_TICK if every is None else every
    own = threading.get_ident()
    named = {thread.ident: thread.name for thread in threading.enumerate()}
    native = {thread.native_id: thread.name for thread in threading.enumerate()
              if getattr(thread, "native_id", None) is not None}
    before = _thread_cpu()
    started = time.monotonic()
    seen: dict[str, dict[str, int]] = {}
    loop_idle = samples = 0
    while True:
        for ident, frame in sys._current_frames().items():
            if ident == own:
                continue
            stack = _frames(frame, HOT_FRAMES)
            name = "loop" if ident == loop_thread else named.get(ident, str(ident))
            if name == "loop" and stack and stack[-1].endswith((" select", " poll")):
                loop_idle += 1
            key = "\n".join(stack)
            counts = seen.setdefault(name, {})
            counts[key] = counts.get(key, 0) + 1
        samples += 1
        if time.monotonic() - started >= span:
            break
        time.sleep(every)
    elapsed = max(time.monotonic() - started, 1e-6)
    after = _thread_cpu()
    threads = sorted(
        ({"name": native.get(tid, name),
          "cpu_pct": round(100 * (used - before.get(tid, (name, used))[1]) / elapsed, 1)}
         for tid, (name, used) in after.items()),
        key=lambda entry: -entry["cpu_pct"],
    )[:8]
    stacks: dict[str, list[dict]] = {}
    for name, counts in seen.items():
        ranked = sorted(counts.items(), key=lambda item: -item[1])
        if name != "loop":
            # Another thread's stacks only where it was doing something:
            # a pool of idle workers is a page of `queue.get`.
            ranked = [item for item in ranked if not _waiting(item[0].split("\n"))]
        if ranked:
            stacks[name] = [{"n": n, "stack": key.split("\n")} for key, n in ranked[:HOT_TOP]]
    return {
        "span_s": round(elapsed, 1),
        "samples": samples,
        "loop_busy_pct": round(100 * (1 - loop_idle / samples), 1) if samples else None,
        "threads": threads,
        "stacks": stacks,
    }


class _Hot:
    """Starts one profile at a time, at most one per `HOT_EVERY`, on a thread
    of its own so the loop it is watching is not the one that waits."""

    def __init__(self, loop_thread: int) -> None:
        self.loop_thread = loop_thread
        self.last: float | None = None
        self.running: threading.Thread | None = None

    def maybe(self, why: str) -> None:
        now = time.monotonic()
        if self.running is not None and self.running.is_alive():
            return
        if self.last is not None and now - self.last < HOT_EVERY:
            return
        self.last = now

        def run() -> None:
            try:
                found = profile(self.loop_thread)
                event("hot", why=why, load=_load(), **found)
            except Exception as error:
                event("hot", why=why, error=f"{type(error).__name__}: {error}")

        self.running = threading.Thread(target=run, name="nexttex-hot-profile", daemon=True)
        self.running.start()


async def watch() -> None:
    """The sampler: loop lag every second, resources every minute, the
    route summary every five. Runs for the life of the server."""
    loop = asyncio.get_running_loop()
    _hooks["loop"] = loop.get_exception_handler()
    loop.set_exception_handler(_on_loop_exception)
    cpu = _cpu_now()
    last_sample = last_routes = time.monotonic()
    worst = 0.0
    watchdog = _Watchdog(threading.get_ident())
    watchdog.start()
    hot = _Hot(threading.get_ident())
    late = busy = 0
    try:
        while True:
            asked = time.monotonic()
            due = asked + LAG_EVERY
            watchdog.due = due
            await asyncio.sleep(LAG_EVERY)
            now = time.monotonic()
            watchdog.due = None
            lag = now - asked - LAG_EVERY
            worst = max(worst, lag)
            if lag > LAG_NOTE:
                # The host's load beside it: a stall with nothing in flight
                # on a machine running a hundred other things is the
                # machine's, which the first review could only infer.
                fields: dict[str, Any] = {}
                held = watchdog.take(due)
                if held:
                    fields["held_by"] = held
                last = watchdog.take_last(due)
                if last:
                    fields["held_last"], fields["held_last_s"] = last[0], round(last[1], 1)
                event("lag", ms=round(lag * 1000), inflight=_in_flight(now),
                      load=_load(), **fields)
                late += 1
                if late >= HOT_AFTER:
                    hot.maybe(f"the loop woke late {late} times in a row")
            else:
                late = 0
            if now - last_sample >= SAMPLE_EVERY:
                found = resources(cpu)
                event("sample", worst_lag_ms=round(worst * 1000), **found)
                cpu, last_sample, worst = _cpu_now(), now, 0.0
                used = found.get("cpu_pct")
                busy = busy + 1 if isinstance(used, (int, float)) and used > HOT_CPU else 0
                if busy >= HOT_SAMPLES:
                    hot.maybe(f"over {HOT_CPU:.0f}% of a core in {busy} samples in a row")
            if now - last_routes >= ROUTES_EVERY:
                flush_routes()
                last_routes = now
    finally:
        watchdog.done.set()
        watchdog.join(timeout=1.0)
        flush_routes()
        loop.set_exception_handler(_hooks.pop("loop", None))
