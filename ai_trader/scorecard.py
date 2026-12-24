"""Watchlist scorecard and key price levels.

Scores every symbol the desk trades on five factors (1-10 each, 50 in all), from its own price
history, so you can see which ones are worth the desk's attention:

1. Room to profit  - a normal day's range compared with what a round trip costs.
2. Easy in and out - how much trades, compared with the rest of your list.
3. Both directions - whether its trend days go both ways (the desk can short stocks; crypto is buy-only).
4. Steady          - whether its daily movement is dependable or comes in bursts.
5. Follow-through  - how often a day closes near its high or low: what a day trader needs.

Key levels are prices where it keeps turning: highs and lows of the last 30 days that cluster
together, with how many days touched each one.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

COST_ROUND_TRIP = {"stocks": 0.0006, "crypto": 0.006}
FACTORS = [("room", "Room to profit"), ("liquidity", "Easy in and out"), ("direction", "Both directions"),
           ("steady", "Steady"), ("follow", "Follow-through")]
WEAK = {
    "room": "its normal day barely moves compared with trading costs",
    "liquidity": "it trades thinly next to the rest of your list, so fills cost more",
    "direction": "its trend days mostly go one way, so half the setups don't pay",
    "steady": "its movement comes in bursts: quiet weeks, then sudden ones",
    "follow": "its days rarely close near their high or low, so moves fade before they pay",
}
STRONG = {
    "room": "a big daily range next to costs",
    "liquidity": "heavy trading, so fills are fair",
    "direction": "trend days both up and down",
    "steady": "dependable daily movement",
    "follow": "moves that tend to keep going into the close",
}


def daily_bars(df: pd.DataFrame, crypto: bool = False) -> pd.DataFrame:
    idx = df.index
    if crypto:
        day = (idx.tz_convert("UTC") if idx.tz is not None else idx).normalize()
    else:
        day = (idx.tz_convert("America/New_York") if idx.tz is not None else idx).normalize()
    g = df.groupby(day.tz_localize(None) if getattr(day, "tz", None) is not None else day)
    d = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                      "close": g["close"].last(), "volume": g["volume"].sum()})
    d["dollars"] = (df["close"] * df["volume"]).groupby(g.ngroup().to_numpy()).sum().to_numpy()
    return d[d["high"] > d["low"]]


def key_levels(daily: pd.DataFrame, lookback: int = 30, top: int = 5) -> list[dict]:
    """Prices where the last `lookback` days kept turning, most-touched first."""
    d = daily.tail(lookback)
    if len(d) < 5:
        return []
    last = float(d["close"].iloc[-1])
    tol = 0.25 * float((d["high"] - d["low"]).median())
    pts = sorted([(float(p), "top") for p in d["high"]] + [(float(p), "bottom") for p in d["low"]])
    clusters: list[list[tuple[float, str]]] = []
    for p in pts:
        if clusters and p[0] - clusters[-1][0][0] <= 2 * tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    hi, lo = d["high"].to_numpy(), d["low"].to_numpy()
    out = []
    for c in clusters:
        price = float(np.mean([p for p, _ in c]))
        # A touch is a day that turned there: its high or its low came within reach of the level.
        touches = int(((np.abs(hi - price) <= tol) | (np.abs(lo - price) <= tol)).sum())
        kinds = {k for _, k in c}
        if touches < 2:
            continue
        kind = "turning point" if len(kinds) == 2 else ("ceiling" if price > last else "floor")
        if kind == "turning point":
            kind += " (now a ceiling)" if price > last else " (now a floor)"
        out.append({"price": round(price, 4 if price < 10 else 2), "kind": kind, "touches": touches,
                    "away_pct": round(100 * (price / last - 1), 2)})
    out.sort(key=lambda r: (-r["touches"], abs(r["away_pct"])))
    return out[:top]


def _scale(x: float, lo: float, hi: float) -> int:
    """Map x onto 1..10, logarithmically between lo (1) and hi (10)."""
    if not math.isfinite(x) or x <= 0:
        return 1
    t = (math.log(x) - math.log(lo)) / (math.log(hi) - math.log(lo))
    return int(round(1 + 9 * min(1.0, max(0.0, t))))


def raw_factors(daily: pd.DataFrame, market: str) -> dict:
    d = daily.tail(60)
    rng = (d["high"] - d["low"]) / d["close"]
    body = d["close"] - d["open"]
    trend = body.abs() > 0.5 * (d["high"] - d["low"])
    ups, downs = int((trend & (body > 0)).sum()), int((trend & (body < 0)).sum())
    pos = (d["close"] - d["low"]) / (d["high"] - d["low"])
    return {
        "range_pct": float(rng.median() * 100),
        "room_ratio": float(rng.median() / COST_ROUND_TRIP[market]),
        "dollars": float(d["dollars"].median()),
        "up_days": ups, "down_days": downs,
        "cv": float(rng.std() / rng.mean()) if rng.mean() > 0 else 9.0,
        "follow": float(((pos > 0.8) | (pos < 0.2)).mean()),
        "days": len(d),
    }


def score(data: dict[str, pd.DataFrame], market: str = "stocks") -> list[dict]:
    crypto = market == "crypto"
    rows = []
    for sym, df in data.items():
        if len(df) < 200:
            continue
        daily = daily_bars(df, crypto)
        if len(daily) < 10:
            continue
        rows.append({"symbol": sym, "raw": raw_factors(daily, market), "levels": key_levels(daily),
                     "last": (lambda x: round(x, 4 if x < 10 else 2))(float(daily["close"].iloc[-1]))})
    if not rows:
        return []
    dollars = np.array([r["raw"]["dollars"] for r in rows])
    for r in rows:
        f = r["raw"]
        s = {"room": _scale(f["room_ratio"], 2, 60)}
        # Activity is ranked within your list: the data feed sees only part of all trading.
        s["liquidity"] = 1 + int(round(9 * (dollars < f["dollars"]).sum() / max(1, len(rows) - 1)))
        n = f["up_days"] + f["down_days"]
        if crypto:  # buy-only: up-trend days are the ones that pay
            s["direction"] = int(round(1 + 9 * (f["up_days"] / n if n else 0)))
        else:
            s["direction"] = int(round(1 + 9 * (1 - abs(f["up_days"] - f["down_days"]) / n))) if n else 1
        s["steady"] = int(round(10 - 9 * min(1.0, max(0.0, (f["cv"] - 0.25) / 0.75))))
        s["follow"] = int(round(1 + 9 * min(1.0, max(0.0, (f["follow"] - 0.25) / 0.40))))
        total = sum(s.values())
        weak = min(s, key=s.get)
        strong = max(s, key=s.get)
        r.update(scores=s, total=total,
                 verdict="Strong fit" if total >= 36 else "Worth trading" if total >= 27 else "Weak fit: consider dropping it",
                 weakness=WEAK[weak], edge=STRONG[strong],
                 floor=next((lv for lv in sorted(r["levels"], key=lambda x: -x["price"]) if lv["price"] < r["last"]), None),
                 ceiling=next((lv for lv in sorted(r["levels"], key=lambda x: x["price"]) if lv["price"] > r["last"]), None))
        r["raw"] = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in f.items()}
    rows.sort(key=lambda r: -r["total"])
    return rows


def levels_by_day(daily: pd.DataFrame, lookback: int = 30, min_touches: int = 3) -> pd.DataFrame:
    """For each day, the nearest key level above and below its open, using earlier days only."""
    out = []
    for i in range(len(daily)):
        if i < 10:
            out.append((np.nan, np.nan))
            continue
        lv = [x for x in key_levels(daily.iloc[max(0, i - lookback):i], lookback, top=20) if x["touches"] >= min_touches]
        o = float(daily["open"].iloc[i])
        up = min((x["price"] for x in lv if x["price"] > o), default=np.nan)
        dn = max((x["price"] for x in lv if x["price"] < o), default=np.nan)
        out.append((up, dn))
    return pd.DataFrame(out, index=daily.index, columns=["lvl_up", "lvl_dn"])
