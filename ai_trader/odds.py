"""Trade odds: before a trade, replay the stock's own recent history with this exact target and stop.

For every recent bar where the setup looked the same (price on the same side of its 20-bar
average as now), pretend we entered at that close and walk forward up to `horizon` bars: did
price touch the target first, the stop first, or neither? If both are touched inside one bar we
count the stop (we can't know the order, so assume the worse). The result is three odds, e.g.
target 29% / stop 26% / neither 45%, and an expected result per dollar risked after costs.

The gate skips a trade whose replayed expectancy is negative. It only uses bars that already
happened (it is fed bar by bar), so backtests can't peek ahead.
"""

from __future__ import annotations

from collections import deque

import numpy as np


class TradeOdds:
    def __init__(self, lookback: int = 1600, horizon: int = 24, min_samples: int = 150,
                 cost_frac: float = 0.0006, mode: str = "block"):
        self.lookback, self.horizon, self.min_samples = lookback, horizon, min_samples
        self.cost_frac = cost_frac  # round-trip slippage + fees as a fraction of price
        self.mode = mode
        self.bars: dict[str, deque] = {}
        self.last: dict[str, dict] = {}

    def observe(self, symbol: str, row) -> None:
        self.bars.setdefault(symbol, deque(maxlen=self.lookback)).append(
            (float(row.high), float(row.low), float(row.close)))

    def odds(self, symbol: str, direction: int, entry: float, stop: float, target: float) -> dict | None:
        b = self.bars.get(symbol)
        if not b or len(b) < self.min_samples + self.horizon + 20 or entry <= 0:
            return None
        a = np.asarray(b)
        hi, lo, cl = a[:, 0], a[:, 1], a[:, 2]
        tp, sl = abs(target - entry) / entry, abs(entry - stop) / entry
        if tp <= 0 or sl <= 0:
            return None
        n = len(cl) - self.horizon  # entries with a full horizon after them
        ma = np.convolve(cl, np.ones(20) / 20, mode="full")[:len(cl)]
        side_now = np.sign(cl[-1] - ma[-1]) or 1
        starts = np.arange(20, n)
        starts = starts[np.sign(cl[starts] - ma[starts]) == side_now]
        if len(starts) < self.min_samples:
            return None
        base = cl[starts]
        up, dn = base * (1 + (tp if direction > 0 else sl)), base * (1 - (sl if direction > 0 else tp))
        outcome = np.zeros(len(starts), dtype=int)  # 0 neither, 1 target, -1 stop
        drift = np.zeros(len(starts))
        for k in range(1, self.horizon + 1):
            open_ = outcome == 0
            if not open_.any():
                break
            h, l = hi[starts + k], lo[starts + k]
            hit_up, hit_dn = h >= up, l <= dn
            win = hit_up if direction > 0 else hit_dn
            lose = hit_dn if direction > 0 else hit_up
            outcome[open_ & lose] = -1                 # stop first (or both: assume the worse)
            outcome[open_ & win & ~lose] = 1
            drift = np.where(open_, direction * (cl[starts + k] / base - 1), drift)
        pt, ps = float(np.mean(outcome == 1)), float(np.mean(outcome == -1))
        pn = 1 - pt - ps
        neither = float(np.mean(drift[outcome == 0])) if pn > 0 else 0.0
        exp = pt * tp - ps * sl + pn * neither - self.cost_frac
        return {"target": round(pt, 3), "stop": round(ps, 3), "neither": round(pn, 3), "n": int(len(starts)),
                "expect_r": round(exp / sl, 3), "tp": round(tp, 4), "sl": round(sl, 4)}

    def gate(self, proposal, row):
        o = self.odds(proposal.symbol, proposal.direction, float(proposal.entry_ref), float(proposal.stop),
                      float(proposal.target))
        if o is None:
            return None
        self.last[proposal.symbol] = o
        txt = f"target {o['target']:.0%} / stop {o['stop']:.0%} / neither {o['neither']:.0%}, {o['expect_r']:+.2f}R"
        if o["expect_r"] < 0:
            if self.mode == "block":
                return {"block": True, "why": f"trade odds: replaying {o['n']} similar moments, {txt}"}
            return {"size": 0.5, "why": f"trade odds weak: {txt}"}
        return None
