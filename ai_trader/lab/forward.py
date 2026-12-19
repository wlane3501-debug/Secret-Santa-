"""The forward Proving Ground: every method trades the NEXT 90 days, one paper account per amount.

Unlike the simulated tournament, nobody knows these markets in advance, so this is
the honest test. Each (amount, method) pair gets its own paper desk that keeps
learning day after day. At day 30 and day 60 the bottom half of the methods is
eliminated per amount; whoever is ahead at day 90 is the champion.

* With Alpaca keys (the `--alpaca` app mode) it trades real market data, saves
  its progress to disk, and catches up on any days the app was closed.
* In the demo it trades the simulated market, fast-forwarded, in memory.
Everything here is paper: no orders are ever sent.
"""

from __future__ import annotations

import logging
import math
import pickle
import threading
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from ..features import compute_features
from ..orchestrator import Desk
from .methods import AMOUNTS, BY_ID, METHODS, build

log = logging.getLogger(__name__)
CHECKPOINTS = (30, 60)


class ForwardTournament:
    def __init__(self, source: str, symbols: list[str], start: date, days: int = 90,
                 amounts: list[float] | None = None, path: Path | None = None):
        self.source = source
        self.symbols = list(symbols)
        self.start = start
        self.days = days
        self.end = start + timedelta(days=days)
        self.amounts = amounts or AMOUNTS
        self.path = path
        self.lock = threading.RLock()
        self.desks: dict[str, Desk] = {}
        self.alive: dict[str, bool] = {}
        self.curves: dict[str, list[tuple[str, float]]] = {}
        self.eliminated: dict[str, str] = {}
        self.events: list[dict] = []
        self.processed: list[str] = []
        self.history: dict[str, pd.DataFrame] = {}
        self.bh_entry: dict[str, float] = {}
        self.bh_curve: list[tuple[str, float]] = []
        self.checkpoints_done: list[int] = []
        for a in self.amounts:
            for m in METHODS:
                if m.baseline:
                    continue
                k = self.key(a, m.id)
                cfg, analysts = build(m, a)
                self.desks[k] = Desk(cfg, analysts=analysts)
                self.alive[k] = True
                self.curves[k] = []

    @staticmethod
    def key(amount: float, method: str) -> str:
        return f"{int(amount)}|{method}"

    # -- persistence ---------------------------------------------------------
    @classmethod
    def load_or_new(cls, path: Path, **kw) -> "ForwardTournament":
        if path.exists():
            try:
                with path.open("rb") as f:
                    ft = pickle.load(f)
                ft.lock = threading.RLock()
                ft.path = path
                return ft
            except Exception as e:  # a corrupt or incompatible save: start over rather than crash
                log.warning("could not load %s (%s); starting a new forward tournament", path, e)
        return cls(path=path, **kw)

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock, self.lock = self.lock, None
        try:
            for d in self.desks.values():
                d.journal = d.journal[-100:]
                d.equity_curve = d.equity_curve[-2:]
                d.bar_log = {}
            tmp = self.path.with_suffix(".tmp")
            with tmp.open("wb") as f:
                pickle.dump(self, f)
            tmp.replace(self.path)
        finally:
            self.lock = lock

    # -- the daily step --------------------------------------------------------
    @property
    def finished(self) -> bool:
        return bool(self.processed) and date.fromisoformat(self.processed[-1]) >= self.end

    def day_number(self, day: date) -> int:
        return (day - self.start).days + 1

    def process_day(self, day: date, bars: dict[str, pd.DataFrame]) -> None:
        """Feed one completed session (5-minute bars) to every surviving desk."""
        with self.lock:
            if str(day) in self.processed or day > self.end or day < self.start:
                return
            feats = {}
            for s, df in bars.items():
                today = df[df.index.normalize() == pd.Timestamp(day)]
                if today.empty:
                    continue
                hist = pd.concat([self.history.get(s, today.iloc[:0]), today])
                hist = hist[~hist.index.duplicated(keep="last")]
                f = compute_features(hist, 6)
                feats[s] = f[f.index.normalize() == pd.Timestamp(day)].to_dict("index")
                sessions = hist.index.normalize().unique()
                self.history[s] = hist[hist.index.normalize() >= sessions[max(0, len(sessions) - 5)]]
                if s not in self.bh_entry:
                    self.bh_entry[s] = float(today["open"].iloc[0])
            if not feats:
                return
            timeline = sorted(set().union(*(r.keys() for r in feats.values())))
            for k, desk in self.desks.items():
                if not self.alive[k]:
                    continue
                for ts in timeline:
                    for s, rows in feats.items():
                        r = rows.get(ts)
                        if r is not None:
                            desk.on_bar(s, pd.Series(r, name=ts))
                desk.mark_equity(timeline[-1])
                self.curves[k].append((str(day), round(desk.portfolio.equity(), 4)))
            last = {s: float(self.history[s]["close"].iloc[-1]) for s in feats}
            growth = sum(last[s] / self.bh_entry[s] for s in last) / len(last)
            self.bh_curve.append((str(day), round(growth, 6)))
            self.processed.append(str(day))
            n = self.day_number(day)
            for cp in CHECKPOINTS:
                if n >= cp and cp not in self.checkpoints_done:
                    self._eliminate(cp, day)
                    self.checkpoints_done.append(cp)
            if day >= self.end or self.day_number(day) >= self.days:
                self.events.append({"day": str(day), "text": "Day 90 reached: the forward tournament is complete."})
            self.save()

    def _eliminate(self, checkpoint: int, day: date) -> None:
        for a in self.amounts:
            keys = [k for k in self.desks if k.startswith(f"{int(a)}|") and self.alive[k]]
            keys.sort(key=lambda k: -self.desks[k].portfolio.equity())
            keep = max(2, math.ceil(len(keys) / 2))
            for k in keys[keep:]:
                self.alive[k] = False
                self.eliminated[k] = f"day {checkpoint}"
            out = [BY_ID[k.split("|")[1]].name for k in keys[keep:]]
            if out:
                self.events.append({"day": str(day), "text": f"${int(a)} account, day {checkpoint} cut: "
                                    + ", ".join(out) + " eliminated."})

    # -- read model ----------------------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            last_day = date.fromisoformat(self.processed[-1]) if self.processed else None
            out = {"source": self.source, "symbols": self.symbols, "start": str(self.start), "end": str(self.end),
                   "days": self.days, "day": self.day_number(last_day) if last_day else 0,
                   "sessions": len(self.processed), "finished": self.finished,
                   "events": self.events[-12:][::-1], "amounts": {}}
            bh = self.bh_curve[-1][1] if self.bh_curve else 1.0
            for a in self.amounts:
                rows = []
                for m in METHODS:
                    if m.baseline:
                        continue
                    k = self.key(a, m.id)
                    d = self.desks[k]
                    eq = d.portfolio.equity()
                    pf = d.portfolio
                    rows.append({"method": m.id, "name": m.name, "hero": m.hero, "equity": round(eq, 2),
                                 "ret": round(100 * (eq / a - 1), 3), "trades": len(pf.trades),
                                 "wins": sum(1 for t in pf.trades if t.net_pnl > 0),
                                 "alive": self.alive[k], "out": self.eliminated.get(k),
                                 "curve": [v for _, v in self.curves[k]]})
                rows.sort(key=lambda r: (not r["alive"], -r["equity"]))
                out["amounts"][str(int(a))] = {
                    "rows": rows, "leader": rows[0]["method"] if rows else None,
                    "buy_hold": round(a * bh, 2), "buy_hold_curve": [round(a * v, 2) for _, v in self.bh_curve]}
            return out
