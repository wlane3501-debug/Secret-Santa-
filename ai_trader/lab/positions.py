"""2 positions vs 5, side by side on the same real market days.

Two paper copies of the stock desk get exactly the same completed sessions (real Alpaca bars):
one may hold 2 positions at once, the other 5 (each smaller). No orders are ever sent; the live
desk keeps its own setting. It starts a few weeks back so there are results on day one, then adds
every new trading day. The save survives restarts.
"""

from __future__ import annotations

import copy
import logging
import pickle
import threading
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from ..config import TraderConfig, stock_config
from ..features import compute_features
from ..orchestrator import Desk

log = logging.getLogger(__name__)
COUNTS = (2, 5)
EQUITY = 100_000.0


def sized(cfg: TraderConfig, n: int) -> TraderConfig:
    from ..__main__ import set_max_positions

    c = copy.deepcopy(cfg)
    c.risk.max_position_pct = stock_config().risk.max_position_pct  # start from the stock default, then size
    set_max_positions(c, n)
    return c


class PositionTest:
    def __init__(self, cfg: TraderConfig, symbols: list[str], start: date, path: Path | None = None):
        self.symbols = list(symbols)
        self.start = start
        self.path = path
        self.lock = threading.RLock()
        self.desks: dict[str, Desk] = {}
        self.sizes: dict[str, float] = {}
        for n in COUNTS:
            c = sized(cfg, n)
            c.risk.starting_equity = EQUITY
            self.desks[str(n)] = Desk(c)
            self.sizes[str(n)] = c.risk.max_position_pct
        self.curves: dict[str, list[tuple[str, float]]] = {k: [] for k in self.desks}
        self.processed: list[str] = []
        self.history: dict[str, pd.DataFrame] = {}

    @classmethod
    def load_or_new(cls, path: Path, cfg: TraderConfig, symbols: list[str], start: date) -> "PositionTest":
        if path.exists():
            try:
                with path.open("rb") as f:
                    pt = pickle.load(f)
                pt.lock, pt.path = threading.RLock(), path
                return pt
            except Exception as e:
                log.warning("could not load %s (%s); starting the 2-vs-5 test again", path, e)
        return cls(cfg, symbols, start, path)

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

    def process_day(self, day: date, bars: dict[str, pd.DataFrame]) -> None:
        """Feed one completed session to both desks (the same bars, in the same order)."""
        with self.lock:
            if str(day) in self.processed or day < self.start:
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
            if not feats:
                return
            timeline = sorted(set().union(*(r.keys() for r in feats.values())))
            for k, desk in self.desks.items():
                for ts in timeline:
                    for s, rows in feats.items():
                        r = rows.get(ts)
                        if r is not None:
                            desk.on_bar(s, pd.Series(r, name=ts))
                desk.mark_equity(timeline[-1])
                self.curves[k].append((str(day), round(desk.portfolio.equity(), 2)))
            self.processed.append(str(day))
            self.save()

    def snapshot(self) -> dict:
        with self.lock:
            rows = []
            for k, d in self.desks.items():
                pf = d.portfolio
                eq, base = pf.equity(), EQUITY
                wins = sum(1 for t in pf.trades if t.net_pnl > 0)
                curve = [v for _, v in self.curves[k]]
                peak, dd = EQUITY, 0.0
                for v in curve:
                    peak = max(peak, v)
                    dd = max(dd, (peak - v) / peak)
                rows.append({"positions": int(k), "size_pct": round(100 * self.sizes[k], 1), "equity": round(eq, 2),
                             "ret": round(100 * (eq / base - 1), 2), "trades": len(pf.trades),
                             "win_rate": round(100 * wins / len(pf.trades), 1) if pf.trades else None,
                             "max_drop": round(100 * dd, 2), "curve": curve})
            days = len(self.processed)
            lead = max(rows, key=lambda r: r["equity"]) if days else None
            return {"status": "running", "start": str(self.start), "days": days,
                    "last_day": self.processed[-1] if self.processed else None,
                    "rows": rows, "leader": lead["positions"] if lead else None,
                    "note": "Too early to call: give it at least 20 trading days." if days < 20 else
                            f"{lead['positions']} positions is ahead after {days} trading days."}


def default_start(today: date | None = None, weeks: int = 4) -> date:
    return (today or date.today()) - timedelta(weeks=weeks)
