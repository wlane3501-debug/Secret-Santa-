"""Background processes the app can start: the other desk (stocks <-> crypto) and the Academy.

Each one runs as its own program, so a slow Academy run never slows the desk down, and the other
desk keeps running if this one is closed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost: never via a proxy


def _spawn(cmd: list[str], log: Path | None = None, window: bool = False) -> subprocess.Popen:
    kw: dict = {"cwd": os.getcwd(), "env": os.environ.copy()}
    if log is not None:
        log.parent.mkdir(parents=True, exist_ok=True)
        kw["stdout"] = open(log, "a", encoding="utf-8")
        kw["stderr"] = subprocess.STDOUT
    if sys.platform == "win32":
        if window:  # its own minimized console window, like starting it from the .bat file
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 7  # SW_SHOWMINNOACTIVE
            kw["startupinfo"] = si
            kw["creationflags"] = subprocess.CREATE_NEW_CONSOLE
        else:
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


class Peer:
    """The other desk: stocks if this is the crypto desk, crypto if this is the stock desk."""

    def __init__(self, market: str, port: int | None, cmd: list[str] | None):
        self.market = market  # this desk's market
        self.port = port
        self.cmd = cmd
        self._checked, self._up = 0.0, False
        self.proc: subprocess.Popen | None = None

    @property
    def other(self) -> str:
        return "crypto" if self.market == "stocks" else "stocks"

    def up(self) -> bool:
        if self.port is None:
            return False
        if time.time() - self._checked > 3:
            self._checked = time.time()
            try:
                with _opener.open(f"http://127.0.0.1:{self.port}/manifest.webmanifest", timeout=1.5) as r:
                    self._up = r.status == 200
            except OSError:
                self._up = False
        return self._up

    def result(self, token: str) -> dict | None:
        """The other desk's own result (its /api/result), cached for 15 seconds."""
        if self.port is None or not self.up():
            return None
        cached = getattr(self, "_result", None)
        if cached and time.time() - cached[0] < 15:
            return cached[1]
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/result",
                                         headers={"Authorization": f"Bearer {token}"})
            with _opener.open(req, timeout=2) as r:
                data = json.loads(r.read().decode("utf-8"))
        except (OSError, ValueError):
            data = None
        self._result = (time.time(), data)
        return data

    def state(self) -> dict:
        return {"market": self.market, "other": self.other, "port": self.port, "up": self.up(),
                "can_start": bool(self.cmd), "starting": self.proc is not None and self.proc.poll() is None and not self._up}

    def start(self) -> dict:
        if not self.cmd:
            raise RuntimeError("Switching needs the real-market desks (started with --alpaca)")
        if self.up():
            return self.state()
        if self.proc is None or self.proc.poll() is not None:
            self.proc = _spawn(self.cmd, window=True)
        self._checked = 0.0
        return self.state()


class Academy:
    def __init__(self):
        self.proc: subprocess.Popen | None = None

    def running(self) -> bool:
        from ..academy import latest

        if self.proc is not None and self.proc.poll() is None:
            return True
        rep = latest()  # maybe started by the overnight task
        if rep.get("status") == "running" and rep.get("started"):
            try:
                age = time.time() - time.mktime(time.strptime(rep["started"], "%Y-%m-%dT%H:%M:%S"))
                return age < 3 * 3600
            except ValueError:
                return False
        return False

    def start(self) -> None:
        if self.running():
            raise RuntimeError("The Academy is already in session")
        from ..academy import ACADEMY_DIR

        self.proc = _spawn([sys.executable, "-m", "ai_trader", "academy"], log=ACADEMY_DIR / "academy.log")


class Battle:
    """The Five-Year Battle, run as its own program (it downloads years of prices)."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None

    def running(self) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            return True
        from ..battle import latest
        from ..swing_battle import SWING_DIR

        reps = [latest(), latest(SWING_DIR)]
        rep = next((r for r in reps if r.get("status") == "running"), reps[0])
        if rep.get("status") == "running" and rep.get("started"):
            try:
                age = time.time() - time.mktime(time.strptime(rep["started"], "%Y-%m-%dT%H:%M:%S"))
                return age < 4 * 3600 and self.proc is None  # started by someone else, still fresh
            except ValueError:
                return False
        return False

    def start(self, names: list[str], round_: str = "day") -> None:
        if self.running():
            raise RuntimeError("A battle is already running")
        from ..battle import BATTLE_DIR

        self.proc = _spawn([sys.executable, "-m", "ai_trader", "battle", "--round", round_]
                           + (["--names", ",".join(names)] if names and round_ == "day" else []),
                           log=BATTLE_DIR / "battle.log")
