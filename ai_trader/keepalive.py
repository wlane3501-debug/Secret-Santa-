"""Keep a desk running: restart it if the program exits or stops answering.

    python -m ai_trader.keepalive app --alpaca --port 8000 ...   (same arguments as `python -m ai_trader`)

* If the desk program exits for any reason (a crash, an out-of-memory kill), it is started again
  after a short wait: 5 s at first, doubling up to 2 minutes while it keeps failing, back to 5 s
  once it has run for half an hour.
* Every minute it asks the desk's /healthz page whether the trading loop is alive and ticking.
  Three bad answers in a row (frozen loop, hung server) and the desk is stopped and restarted.
* Every restart and its reason goes to ~/.ai_trader/keepalive.log, with the last lines the desk
  printed before it died, so a crash can be diagnosed later.
* It does not restart after a clean exit (code 0) or a bad command line (code 2): restarting
  would not help. Ctrl+C or closing the window stops both.
"""

from __future__ import annotations

import collections
import json
import re
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

LOG = Path.home() / ".ai_trader" / "keepalive.log"
GRACE = 180  # seconds after a start before health checks count (warm-up downloads bars)
CHECK_EVERY = 60
BAD_IN_A_ROW = 3


def note(text: str, log: Path = LOG) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}"
    print(f"[keep-alive] {line}", flush=True)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def port_of(args: list[str]) -> int:
    for i, a in enumerate(args):
        if a == "--port" and i + 1 < len(args):
            return int(args[i + 1])
        if a.startswith("--port="):
            return int(a.split("=", 1)[1])
    return 8000


def check(port: int, timeout: float = 10.0) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=timeout) as r:
            body = json.loads(r.read() or b"{}")
            return bool(body.get("ok")), body.get("why", "")
    except urllib.error.HTTPError as e:  # 503: the desk says it is unwell
        try:
            return False, json.loads(e.read() or b"{}").get("why", f"HTTP {e.code}")
        except Exception:
            return False, f"HTTP {e.code}"
    except Exception as e:
        return False, f"no answer ({type(e).__name__})"


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(10)


def supervise(args: list[str], *, spawn=None, checker=check, sleep=time.sleep, clock=time.time,
              max_starts: int | None = None, log: Path = LOG) -> int:
    """Run `python -m ai_trader <args>` and keep it running. Returns the last exit code."""
    port = port_of(args)
    spawn = spawn or (lambda: subprocess.Popen([sys.executable, "-u", "-m", "ai_trader", *args],
                                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               text=True, encoding="utf-8", errors="replace", bufsize=1,
                                               # the desk writes UTF-8 into the pipe (Windows would
                                               # otherwise pick an old code page and fail on symbols)
                                               env={**os.environ, "PYTHONIOENCODING": "utf-8"}))
    wait, starts, code = 5.0, 0, 0
    while max_starts is None or starts < max_starts:
        starts += 1
        began = clock()
        proc = spawn()
        tail: collections.deque[str] = collections.deque(maxlen=40)
        if getattr(proc, "stdout", None) is not None:
            def pump(p=proc, t=tail):  # echo the desk's output to this window and keep the last lines
                for line in p.stdout:
                    t.append(re.sub(r"token=[^&\s]+", "token=<hidden>", line.rstrip()))  # never log the desk token
                    print(line, end="", flush=True)
            threading.Thread(target=pump, daemon=True).start()
        note(f"desk started (pid {proc.pid}, start #{starts})", log)
        bad, reason = 0, ""
        while proc.poll() is None:
            sleep(CHECK_EVERY)
            if proc.poll() is not None or clock() - began < GRACE:
                continue
            ok, why = checker(port)
            bad = 0 if ok else bad + 1
            if bad:
                note(f"health check failed ({bad}/{BAD_IN_A_ROW}): {why}", log)
            if bad >= BAD_IN_A_ROW:
                reason = f"stopped it: {why}"
                stop(proc)
                break
        code = proc.wait()
        if not reason and code in (0, 2):
            note(f"desk exited with code {code}; not restarting", log)
            return code
        ran = clock() - began
        last = "\n    ".join(list(tail)[-15:])
        note(f"desk went down after {ran / 60:.1f} min (exit code {code}{'; ' + reason if reason else ''})"
             + (f"; last output:\n    {last}" if last else ""), log)
        if ran > 1800:
            wait = 5.0
        note(f"restarting in {wait:.0f} s", log)
        sleep(wait)
        wait = min(120.0, wait * 2)
    return code


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    try:
        sys.exit(supervise(args))
    except KeyboardInterrupt:
        note("stopped by Ctrl+C")


if __name__ == "__main__":
    main()
