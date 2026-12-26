"""Correlation shield: don't make the same bet twice.

With up to 15 positions open, the desk could end up holding several stocks (or coins) that all
move together, which is really one big bet. Before a new entry, this compares the last few days of
bar-to-bar returns of the new symbol with every symbol already held. If they move together
(correlation of 0.80 or more) in the same direction, the new entry is skipped ("correlated");
with `shrink` it is taken at half size instead. A hedge (opposite direction) is allowed.

It only looks at data up to the current bar (no peeking) and never blocks when there is too
little history to measure.
"""

from __future__ import annotations

from collections import deque

import numpy as np


class CorrelationShield:
    def __init__(self, desk, lookback: int = 390, min_overlap: int = 120, limit: float = 0.80,
                 mode: str = "block"):
        self.desk, self.lookback, self.min_overlap, self.limit, self.mode = desk, lookback, min_overlap, limit, mode
        self.bars: dict[str, deque] = {}

    def observe(self, symbol: str, row) -> None:
        self.bars.setdefault(symbol, deque(maxlen=self.lookback)).append((row.name, float(row.close)))

    def corr(self, a: str, b: str) -> float | None:
        ba, bb = self.bars.get(a), self.bars.get(b)
        if not ba or not bb:
            return None
        da = dict(ba)
        common = [(t, da[t], c) for t, c in bb if t in da]
        if len(common) < self.min_overlap:
            return None
        x = np.array([c[1] for c in common]); y = np.array([c[2] for c in common])
        rx, ry = np.diff(np.log(x)), np.diff(np.log(y))
        if rx.std() == 0 or ry.std() == 0:
            return None
        return float(np.corrcoef(rx, ry)[0, 1])

    def gate(self, proposal, row):
        worst = None
        for sym, pos in self.desk.portfolio.all_positions().items():
            if sym == proposal.symbol:
                continue
            c = self.corr(proposal.symbol, sym)
            if c is None:
                continue
            same_bet = c * proposal.direction * pos.direction  # >0: adds to the same bet
            if same_bet >= self.limit and (worst is None or same_bet > worst[1]):
                worst = (sym, same_bet, c)
        if worst is None:
            return None
        why = f"correlated: moves with {worst[0]} (correlation {worst[2]:+.2f}), already held"
        if self.mode == "shrink":
            return {"size": 0.5, "why": why}
        return {"block": True, "why": why}
