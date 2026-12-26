"""Stock quality check: buy strong stocks, not falling knives.

Keeps each stock's daily closes (from the bars it has already seen, no peeking) and, before a
new trade, rates the stock against the rest of the watchlist:
* 20-day return and its rank among the watchlist (relative strength);
* where it sits against its own 20-day average;
* its drop from the 20-day high.

Buying is skipped when the stock is crashing (down more than `crash` over 20 days, or more
than `drawdown` below its 20-day high) or sits in the weakest part of the watchlist
(rank below `min_rank`). Short sales mirror it: no shorting the strongest stocks.
With too little history (under 20 days) it does nothing.
"""

from __future__ import annotations

from collections import deque


class QualityRater:
    def __init__(self, days: int = 20, crash: float = -0.08, drawdown: float = 0.12, min_rank: float = 0.34,
                 shorts: bool = True):
        self.days, self.crash, self.drawdown, self.min_rank, self.shorts = days, crash, drawdown, min_rank, shorts
        self.closes: dict[str, deque] = {}
        self.today: dict[str, tuple] = {}  # symbol -> (date, last close)

    def observe(self, symbol: str, row) -> None:
        d = row.name.date()
        last = self.today.get(symbol)
        if last and last[0] != d:  # the previous day ended: keep its close
            self.closes.setdefault(symbol, deque(maxlen=self.days + 1)).append(last[1])
        self.today[symbol] = (d, float(row.close))

    def stats(self, symbol: str) -> dict | None:
        c = self.closes.get(symbol)
        if not c or len(c) < self.days + 1:
            return None
        now = self.today[symbol][1]
        hist = list(c)[-self.days:]
        return {"ret20": now / c[0] - 1, "vs_avg": now / (sum(hist) / len(hist)) - 1,
                "off_high": 1 - now / max(hist + [now])}

    def ratings(self) -> dict[str, dict]:
        rows = {s: st for s in self.closes if (st := self.stats(s))}
        order = sorted(rows, key=lambda s: rows[s]["ret20"])
        n = len(order)
        for i, s in enumerate(order):
            rows[s]["rank"] = (i + 0.5) / n if n else 0.5
            rows[s]["grade"] = "A" if rows[s]["rank"] >= 0.67 else "B" if rows[s]["rank"] >= 0.34 else "C"
        return rows

    def gate(self, proposal, row):
        r = self.ratings()
        st = r.get(proposal.symbol)
        if not st or len(r) < 5:
            return None
        pct = lambda x: f"{x:+.0%}"
        if proposal.direction > 0:
            if st["ret20"] <= self.crash:
                return {"block": True, "why": f"quality: crashing, {pct(st['ret20'])} in 20 days"}
            if st["off_high"] >= self.drawdown:
                return {"block": True, "why": f"quality: {st['off_high']:.0%} below its 20-day high"}
            if st["rank"] < self.min_rank:
                return {"block": True, "why": f"quality: among the weakest on the watchlist ({pct(st['ret20'])} in 20 days)"}
        elif self.shorts and st["rank"] > 1 - self.min_rank and st["vs_avg"] > 0:
            return {"block": True, "why": f"quality: won't short one of the strongest stocks ({pct(st['ret20'])})"}
        return None
