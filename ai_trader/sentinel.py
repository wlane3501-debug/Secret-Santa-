"""Sentinel: the desk's own incident watcher. It records what went wrong, and why, every time.

What it watches, inside the desk program:
* every error the code logs (with the full traceback and the file and line it came from),
* any thread that dies from an uncaught error (desk loop, Kalshi bot, forward test, research...),
* the desk loop's heartbeat (a frozen loop is an incident even with no error),
* the background threads it is told about (one that stops is an incident),
* free disk space and the error rate,
* restarts done by the keep-alive watcher (its log says why, with the desk's last output),
* a desk that went down WITHOUT warning (PC shutdown, sleep, power cut, a force-kill): found at
  the next start because the "still running" marker was never cleared.

Each incident gets a plain-words explanation from rules. If an Anthropic key is set and
zero-cost mode is off, the low-cost Claude model can add a short diagnosis (at most a few per day).
Incidents go to ~/.ai_trader/incidents.jsonl and to the app (Activity -> System watch).

Limit: nothing running on the PC can see the PC itself switch off; that shows up at the next start.
"""

from __future__ import annotations

import collections
import json
import logging
import re
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

DIR = Path.home() / ".ai_trader"
log = logging.getLogger(__name__)

RULES = [  # (words to look for, plain-words cause, what happens next)
    (("exit code 4294967295", "exit code -1", "exit code 15", "terminated"),
     "the desk was stopped from outside (by hand, or by another program)", "the keep-alive watcher started it again"),
    (("401", "403", "unauthorized", "forbidden", "apca_api", "invalid api key", "authentication"),
     "the broker or a data service refused the keys", "check the keys in alpaca-keys.cmd; the desk retries"),
    (("429", "rate limit", "too many requests"),
     "a service said we asked too often (rate limit)", "it backs off and retries by itself"),
    (("timeout", "timed out", "connectionerror", "connection reset", "connection aborted", "max retries",
      "name resolution", "getaddrinfo", "network is unreachable", "remotedisconnected", "ssl"),
     "the internet connection or a market data service dropped", "it retries automatically; nothing to do unless it repeats for hours"),
    (("500", "502", "503", "504", "bad gateway", "service unavailable"),
     "a market data or broker service had an outage on their side", "it retries automatically"),
    (("memoryerror", "out of memory", "cannot allocate"),
     "the PC ran out of memory", "close other heavy programs; the keep-alive watcher restarts the desk"),
    (("no space left", "disk full", "errno 28"),
     "the disk is full", "free some disk space"),
    (("permissionerror", "access is denied", "being used by another process"),
     "a file was locked by another program (often antivirus or a second copy of the desk)", "it retries; make sure only one copy of each desk runs"),
    (("jsondecodeerror", "expecting value", "unpicklingerror", "eoferror"),
     "a saved file or a service's reply was cut off or corrupt", "the file is rebuilt or the call retried"),
    (("keyerror", "indexerror", "typeerror", "attributeerror", "valueerror", "zerodivisionerror", "nameerror"),
     "a bug in the desk's code met data it didn't expect", "the step was skipped and the desk carried on; the file and line are recorded for a fix"),
]


def explain(text: str) -> dict:
    low = (text or "").lower()
    for words, cause, next_ in RULES:
        # Status codes (429, 503, ...) count only as whole numbers: exit code 4294967295 is not a 429.
        if any(re.search(rf"(?<!\d){w}(?!\d)", low) if w.isdigit() else w in low for w in words):
            return {"cause": cause, "next": next_}
    return {"cause": "an unexpected error", "next": "recorded with its traceback so it can be fixed"}


def where(tb: str) -> str | None:
    """The deepest line of OUR code in a traceback, e.g. 'ai_trader/live.py:212 in step'."""
    best = None
    for line in (tb or "").splitlines():
        line = line.strip()
        if line.startswith('File "') and "ai_trader" in line:
            try:
                path = line.split('"')[1].replace("\\", "/")
                path = path[path.rindex("ai_trader"):]
                num = line.split(", line ")[1].split(",")[0]
                func = line.rsplit(" in ", 1)[1]
                best = f"{path}:{num} in {func}"
            except (IndexError, ValueError):
                pass
    return best


class _Tail(logging.Handler):
    """Keeps the last lines of the desk's log, and turns errors into incidents."""

    def __init__(self, sentinel: "Sentinel"):
        super().__init__(level=logging.INFO)
        self.s = sentinel

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == __name__:
            return
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        self.s.lines.append(f"{time.strftime('%H:%M:%S', time.localtime(record.created))} {record.levelname[0]} "
                            f"{record.name}: {msg}"[:400])
        if record.name == "asyncio" and "_call_connection_lost" in msg:
            return  # Windows noise when a phone or browser tab drops its connection: not a desk problem
        if record.levelno >= logging.ERROR:
            tb = "".join(traceback.format_exception(*record.exc_info)) if record.exc_info else ""
            self.s.record("error", f"{record.name}: {msg}", tb=tb, source=record.name)


class Sentinel:
    def __init__(self, name: str = "desk", folder: Path = DIR, ai=None, max_ai_per_day: int = 5):
        self.name = name
        self.folder = folder
        self.path = folder / f"incidents-{name}.jsonl"
        self.marker = folder / f"running-{name}.json"
        self.lines: collections.deque[str] = collections.deque(maxlen=200)
        self.incidents: list[dict] = []
        self.lock = threading.RLock()
        self.threads: dict[str, threading.Thread] = {}
        self.heartbeat = None  # a function returning the desk loop's last tick time
        self.ai = ai  # a function (incident) -> short diagnosis, or None for rules only
        self.max_ai = max_ai_per_day
        self._ai_used: list[float] = []
        self.started = time.time()
        self.checks: dict[str, dict] = {}
        self.mem_cap: float | None = None  # MB; over it, healthy() says restart (set by the desk)
        self.pc_low_mb = 700.0
        self.pc_low = False
        self.mem_mb: float | None = None
        self._stop = threading.Event()
        self._load()

    # -- start / stop --------------------------------------------------------------------------
    def start(self) -> "Sentinel":
        self.folder.mkdir(parents=True, exist_ok=True)
        self._check_last_run()
        self._read_keepalive()
        self._write_marker()
        root = logging.getLogger()
        if not any(isinstance(h, _Tail) for h in root.handlers):
            root.addHandler(_Tail(self))
        if root.level > logging.INFO or root.level == logging.NOTSET:
            # keep INFO lines for context without printing more to the window
            for h in root.handlers:
                if not isinstance(h, _Tail) and h.level == logging.NOTSET:
                    h.setLevel(root.level or logging.WARNING)
            root.setLevel(logging.INFO)
        old_thread_hook = threading.excepthook

        def thread_hook(args):
            if args.exc_type is not SystemExit:
                tb = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
                self.record("thread crashed", f"thread '{getattr(args.thread, 'name', '?')}' died: "
                            f"{args.exc_type.__name__}: {args.exc_value}", tb=tb, source="thread")
            old_thread_hook(args)

        threading.excepthook = thread_hook
        old_hook = sys.excepthook

        def hook(t, v, tb):
            self.record("program crashed", f"{t.__name__}: {v}", tb="".join(traceback.format_exception(t, v, tb)),
                        source="main")
            self.shutdown(clean=False)
            old_hook(t, v, tb)

        sys.excepthook = hook
        threading.Thread(target=self._watch, daemon=True, name="sentinel").start()
        return self

    def shutdown(self, clean: bool = True) -> None:
        self._stop.set()
        if clean:
            try:
                self.marker.unlink()
            except OSError:
                pass

    def watch_thread(self, name: str, thread: threading.Thread) -> None:
        self.threads[name] = thread

    # -- recording -----------------------------------------------------------------------------
    def record(self, kind: str, message: str, tb: str = "", source: str = "", extra: dict | None = None) -> dict:
        now = time.time()
        text = f"{message}\n{tb}"
        sig = (kind, where(tb) or message[:120])
        with self.lock:
            for inc in reversed(self.incidents[-30:]):  # the same problem again within 10 min: count it
                if inc.get("sig") == list(sig) and now - inc["last"] < 600:
                    inc["count"] += 1
                    inc["last"] = now
                    self._save(inc, update=True)
                    return inc
            inc = {"time": now, "last": now, "count": 1, "desk": self.name, "kind": kind, "source": source,
                   "message": message[:600], "where": where(tb), "sig": list(sig), **explain(text),
                   "traceback": tb[-4000:], "last_lines": list(self.lines)[-25:], **(extra or {})}
            self.incidents.append(inc)
            self.incidents = self.incidents[-300:]
            self._save(inc)
        if self.ai and self._ai_ok(now):
            threading.Thread(target=self._diagnose, args=(inc,), daemon=True, name="sentinel-ai").start()
        return inc

    def _ai_ok(self, now: float) -> bool:
        self._ai_used = [t for t in self._ai_used if now - t < 86400]
        if len(self._ai_used) >= self.max_ai:
            return False
        self._ai_used.append(now)
        return True

    def _diagnose(self, inc: dict) -> None:
        try:
            inc["ai"] = str(self.ai(inc))[:800]
            self._save(inc, update=True)
        except Exception as e:
            inc["ai_error"] = f"{type(e).__name__}: {e}"[:200]

    def _save(self, inc: dict, update: bool = False) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if update:  # rewrite the file (small: capped at 300 incidents)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(i, default=str) + "\n" for i in self.incidents), encoding="utf-8")
                tmp.replace(self.path)
            else:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(inc, default=str) + "\n")
        except OSError:
            pass

    def _load(self) -> None:
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines()[-300:]:
                try:
                    self.incidents.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            pass

    # -- the last run, and the keep-alive watcher's notes ---------------------------------------
    def _write_marker(self) -> None:
        try:
            self.marker.write_text(json.dumps({"started": self.started, "beat": time.time()}))
        except OSError:
            pass

    def _check_last_run(self) -> None:
        try:
            last = json.loads(self.marker.read_text())
        except (OSError, ValueError):
            return
        beat = last.get("beat") or last.get("started")
        self.record("went down without warning",
                    "The desk stopped without shutting down cleanly. Last sign of life: "
                    + time.strftime("%a %d %b %H:%M", time.localtime(beat)) + ".",
                    source="startup", extra={"cause": "the PC shut down, restarted, slept or lost power, "
                                             "or the desk window was closed or force-stopped",
                                             "next": "it is running again now; the keep-alive watcher restarts it after crashes, "
                                             "and Windows sleep settings decide whether it keeps running overnight"})

    def _read_keepalive(self, path: Path | None = None) -> None:
        path = path or self.folder / "keepalive.log"
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        seen = {i.get("keepalive_line") for i in self.incidents}
        lines = text.splitlines()
        for i, line in enumerate(lines[-400:]):
            if "desk went down after" in line and line not in seen:
                body = [line] + [l.strip() for l in lines[-400:][i + 1:i + 16] if l.startswith("    ")]
                self.record("restarted by keep-alive", line.split("  ", 1)[-1], tb="\n".join(body[1:]),
                            source="keepalive", extra={"keepalive_line": line})

    # -- the watch loop --------------------------------------------------------------------------
    def _watch(self, every: float = 30.0) -> None:
        while not self._stop.wait(every):
            try:
                self.check_once()
            except Exception as e:  # the watcher itself must never take the desk down
                log.debug("sentinel check failed: %s", e)

    def check_once(self, now: float | None = None) -> dict:
        now = now or time.time()
        self._write_marker()
        checks = {}
        if self.heartbeat:
            quiet = now - self.heartbeat()
            checks["desk loop"] = {"ok": quiet < 900, "detail": f"last tick {quiet:.0f} s ago"}
            if quiet >= 900:
                self.record("frozen", f"The desk loop has not ticked for {quiet / 60:.0f} minutes.", source="heartbeat",
                            extra={"cause": "the trading loop is stuck (a hung network call or a deadlock)",
                                   "next": "the keep-alive watcher restarts the desk after 3 failed checks"})
        for name, t in list(self.threads.items()):
            alive = t.is_alive()
            checks[name] = {"ok": alive, "detail": "running" if alive else "stopped"}
            if not alive and self.checks.get(name, {}).get("ok", True):
                self.record("thread stopped", f"Background job '{name}' is no longer running.", source="threads")
        try:
            free = shutil.disk_usage(self.folder).free / 1e9
            checks["disk"] = {"ok": free > 2, "detail": f"{free:.1f} GB free"}
            if free <= 2 and self.checks.get("disk", {}).get("ok", True):
                self.record("low disk", f"Only {free:.1f} GB of disk space left.", source="disk")
        except OSError:
            pass
        from .memory import pc_free_mb, process_mb

        mine, free = process_mb(), pc_free_mb()
        if mine is not None:
            over = bool(self.mem_cap and mine > self.mem_cap)
            checks["memory (this desk)"] = {"ok": not over, "detail": f"{mine:.0f} MB" + (f" of {self.mem_cap:.0f} MB cap" if self.mem_cap else "")}
            if over and self.checks.get("memory (this desk)", {}).get("ok", True):
                self.record("too much memory", f"This desk is using {mine:.0f} MB, over its {self.mem_cap:.0f} MB cap.",
                            source="memory", extra={"cause": "the desk's memory slowly grew over a long run",
                                                    "next": "the keep-alive watcher restarts it fresh within a few minutes; trades resume from Alpaca"})
        if free is not None:
            self.pc_low = free < self.pc_low_mb
            checks["PC memory free"] = {"ok": not self.pc_low, "detail": f"{free / 1024:.1f} GB"}
            if self.pc_low and self.checks.get("PC memory free", {}).get("ok", True):
                self.record("PC low on memory", f"The PC has only {free:.0f} MB of memory free.", source="memory",
                            extra={"cause": "other programs (often a game or many browser tabs) are using most of the PC's 8 GB",
                                   "next": "the desk pauses its optional background work (tests, research) until memory frees up; "
                                           "closing the game or browser tabs helps"})
        recent = [i for i in self.incidents if now - i.get("last", 0) < 3600]
        n = sum(i.get("count", 1) for i in recent)
        checks["errors last hour"] = {"ok": n < 20, "detail": str(n)}
        self.checks = checks
        return checks

    def state(self) -> dict:
        with self.lock:
            inc = [{k: v for k, v in i.items() if k not in ("sig", "keepalive_line")} for i in self.incidents[-40:]][::-1]
        ok = all(c["ok"] for c in self.checks.values()) if self.checks else True
        return {"desk": self.name, "ok": ok, "up_since": self.started, "checks": self.checks, "incidents": inc,
                "ai": bool(self.ai), "note": "Every crash, freeze, error and restart is recorded here with its cause."}


def claude_diagnoser():
    """A short plain-words diagnosis from the low-cost Claude model, or None without a key."""
    from .housing_analyst import MODEL, _client

    client = _client()
    if client is None:
        return None

    def ask(inc: dict) -> str:
        r = client.messages.create(
            model=MODEL, max_tokens=600, output_config={"effort": "low"},
            system="You diagnose incidents in a paper-trading desk for a non-programmer. In 2-3 short sentences: "
                   "what most likely happened, whether money or open trades are at risk, and what (if anything) they "
                   "should do. Plain words, no code.",
            messages=[{"role": "user", "content": json.dumps({k: inc.get(k) for k in (
                "kind", "message", "where", "cause", "traceback", "last_lines")}, default=str)[:12000]}])
        if r.stop_reason != "end_turn":
            raise RuntimeError(r.stop_reason)
        return next(b.text for b in reversed(r.content) if b.type == "text").strip()

    return ask
