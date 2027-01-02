"""The Swing Round: the same battle, with trades held for days or weeks instead of minutes.

The Grand Battle showed that most day-trading methods have a small real edge that trading costs
eat: a stop set from 5-minute moves is so tight that the spread and slippage are a fifth of the
risk on every trade. Held for days, a trade's stop comes from daily moves (about 10 times bigger),
so the same costs shrink to a few hundredths of the risk. This round tests whether the edges
survive that way.

Daily bars are built from the battle's saved 5-minute prices (regular session only). Decisions are
made on a day's close and filled at the next day's open; stops and targets are checked on each
day's high and low (the stop first when both are touched). Costs are the Academy's stock costs
on both sides. Money is the battle's: $100,000 risking $500 a trade, no compounding.
"""

from __future__ import annotations

import gc
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import academy as A
from . import battle as B

log = logging.getLogger(__name__)

SWING_DIR = B.BATTLE_DIR / "swing"


def daily(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby(df.index.normalize())
    d = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                      "close": g["close"].last(), "volume": g["volume"].sum()})
    return d[d["volume"] > 0]


def features(d: pd.DataFrame) -> pd.DataFrame:
    f = d.copy()
    c, h, l = f["close"], f["high"], f["low"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    f["atr"] = tr.rolling(14, min_periods=10).mean()
    for n in (5, 10, 20, 50, 100, 200):
        f[f"sma{n}"] = c.rolling(n, min_periods=n).mean()
    for n in (10, 20, 55, 252):
        f[f"hi{n}"] = h.rolling(n, min_periods=n).max().shift(1)
        f[f"lo{n}"] = l.rolling(n, min_periods=n).min().shift(1)
    delta = c.diff()
    for n, name in ((2, "rsi2"), (14, "rsi14")):
        up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
        dn = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
        f[name] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    rng = h - l
    f["nr7"] = rng <= rng.rolling(7, min_periods=7).min()
    f["ret5"], f["ret63"], f["ret126"] = c.pct_change(5), c.pct_change(63), c.pct_change(126)
    f["gap_atr"] = (f["open"] - c.shift()) / f["atr"].shift()
    f["rel_vol"] = f["volume"] / f["volume"].rolling(20, min_periods=10).mean().shift(1)
    f["down3"] = (c < c.shift()) & (c.shift() < c.shift(2)) & (c.shift(2) < c.shift(3))
    e20 = c.ewm(span=20, adjust=False).mean()
    f["kc_up"], f["kc_dn"] = e20 + 2 * f["atr"], e20 - 2 * f["atr"]
    return f


def _x(a, b):  # a crosses above b on this day
    return (a > b) & (a.shift() <= b.shift())


# Each method: (name, group, what, signal(f) -> +1/-1/0 Series, exit settings)
#   stop: stop distance in daily ATRs; rr: target in R (None: no target);
#   hold: most days held; exit: "sma5" / "lo10" / "sma50" / "sma200": also leave when the close
#   crosses back through that line (the mirror for shorts).
def _methods():
    M = []

    def add(name, group, what, sig, stop=2.0, rr=None, hold=20, exit=None):
        M.append({"name": name, "group": group, "what": what, "sig": sig,
                  "exit": {"stop": stop, "rr": rr, "hold": hold, "line": exit}})

    both = lambda up, dn: np.where(up, 1, np.where(dn, -1, 0))
    add("Turtle 20-day breakout", "Classic", "Buy a new 20-day high (sell a 20-day low); out on a 10-day low, stop 2 ATR",
        lambda f: both(f["close"] > f["hi20"], f["close"] < f["lo20"]), stop=2.0, hold=60, exit="lo10")
    add("Turtle 55-day breakout", "Classic", "Buy a new 55-day high (sell a 55-day low); out on a 20-day low, stop 2 ATR",
        lambda f: both(f["close"] > f["hi55"], f["close"] < f["lo55"]), stop=2.0, hold=90, exit="lo20")
    add("Golden cross", "Classic", "Buy when the 50-day average crosses above the 200-day; out when it crosses back",
        lambda f: np.where(_x(f["sma50"], f["sma200"]), 1, 0), stop=4.0, hold=250, exit="sma200")
    add("200-day trend filter", "Classic", "Hold while the close is above the 200-day average (Faber's timing rule)",
        lambda f: np.where(_x(f["close"], f["sma200"]), 1, 0), stop=4.0, hold=250, exit="sma200")
    add("Connors RSI(2) pullback", "Classic", "Above the 200-day average, buy RSI(2) under 10; out on a close above the 5-day",
        lambda f: np.where((f["close"] > f["sma200"]) & (f["rsi2"] < 10), 1, 0), stop=3.0, hold=10, exit="sma5")
    add("Three down days", "Classic", "Above the 200-day average, buy after three lower closes; out above the 5-day",
        lambda f: np.where((f["close"] > f["sma200"]) & f["down3"], 1, 0), stop=3.0, hold=10, exit="sma5")
    add("52-week high breakout", "Classic", "Buy a close at a new 52-week high (George and Hwang); out below the 50-day",
        lambda f: np.where(_x(f["close"], f["hi252"]), 1, 0), stop=3.0, hold=120, exit="sma50")
    add("Daily NR7 breakout", "Classic", "After the narrowest day in seven, follow the next close outside its range",
        lambda f: both(f["nr7"].shift() & (f["close"] > f["high"].shift()), f["nr7"].shift() & (f["close"] < f["low"].shift())),
        stop=1.5, rr=3.0, hold=10)
    add("Keltner swing breakout", "Classic", "Follow a close outside the 20-day EMA +/- 2 ATR; out on the 10-day",
        lambda f: both(_x(f["close"], f["kc_up"]), _x(-f["close"], -f["kc_dn"])), stop=2.0, hold=40, exit="lo10")
    add("20-day pullback in an uptrend", "Classic", "Above the 200-day, buy a touch of the 20-day average; target 2R",
        lambda f: np.where((f["close"] > f["sma200"]) & (f["low"] <= f["sma20"]) & (f["close"] > f["sma20"]), 1, 0),
        stop=2.0, rr=2.0, hold=20)
    add("MACD-style 10/50 cross", "Classic", "Follow the 10-day average crossing the 50-day",
        lambda f: both(_x(f["sma10"], f["sma50"]), _x(-f["sma10"], -f["sma50"])), stop=3.0, hold=60, exit="sma50")
    add("Weekly loser bounce", "Classic", "Short-term reversal: buy a stock down 8%+ in a week, above its 200-day; hold 5 days",
        lambda f: np.where((f["ret5"] < -0.08) & (f["close"] > f["sma200"]), 1, 0), stop=3.0, hold=5)
    # AI-designed, written before any swing results were seen
    add("Momentum leader breakout", "AI", "Only stocks up 20%+ in six months: buy a new 20-day high, ride it with the 10-day low",
        lambda f: np.where((f["ret126"] > 0.20) & _x(f["close"], f["hi20"]), 1, 0), stop=2.5, hold=90, exit="lo10")
    add("Earnings-style gap drift", "AI", "Gap up over 1.5 ATR on twice the volume, held by the close: hold up to 20 days",
        lambda f: np.where((f["gap_atr"] > 1.5) & (f["rel_vol"] > 2) & (f["close"] > f["open"]), 1, 0), stop=2.0, hold=20, exit="lo10")
    add("Trend pullback, tight risk", "AI", "Uptrend (50 over 200): buy RSI(2) under 5; target 3R, or out on the bounce over the 5-day",
        lambda f: np.where((f["sma50"] > f["sma200"]) & (f["rsi2"] < 5), 1, 0), stop=2.0, rr=3.0, hold=15, exit="sma5")
    add("Quiet-then-go trend", "AI", "NR7 inside an uptrend, then a break above the quiet day's high: hold with the 10-day low",
        lambda f: np.where(f["nr7"].shift() & (f["close"] > f["high"].shift()) & (f["close"] > f["sma50"]), 1, 0),
        stop=1.5, hold=40, exit="lo10")
    add("Dual-momentum timing", "AI", "Hold while both the 3- and 6-month returns are positive and above the 100-day",
        lambda f: np.where(_x(f["close"], f["sma100"]) & (f["ret63"] > 0) & (f["ret126"] > 0), 1, 0), stop=4.0, hold=250, exit="sma100")
    add("Breakdown short in a downtrend", "AI", "Below the 200-day: sell a new 20-day low, cover on a 10-day high",
        lambda f: np.where((f["close"] < f["sma200"]) & (f["close"] < f["lo20"]), -1, 0), stop=2.0, hold=40, exit="lo10")
    return M


METHODS = _methods()


def simulate(f: pd.DataFrame, m: dict, cost_bps: float) -> tuple[list[float], list[str], list[float]]:
    """One method on one stock: (R after costs, entry days, R before costs) per trade."""
    sig = pd.Series(np.asarray(m["sig"](f)), index=f.index).fillna(0).astype(int).to_numpy()
    o, h, l, c, atr = (f[k].to_numpy(float) for k in ("open", "high", "low", "close", "atr"))
    ex = m["exit"]
    kind = ex["line"]
    if kind and kind.startswith("lo"):  # channel exit: longs leave on a new N-day low, shorts on a new high
        exit_long, exit_short = f[kind].to_numpy(float), f[kind.replace("lo", "hi")].to_numpy(float)
    elif kind:
        exit_long = exit_short = f[kind].to_numpy(float)
    n, rs, days, gross = len(f), [], [], []
    i = 0
    while i < n - 1:
        d = sig[i]
        if d == 0 or not np.isfinite(atr[i]) or atr[i] <= 0:
            i += 1
            continue
        e = o[i + 1]
        dist = ex["stop"] * atr[i]
        stop = e - d * dist
        tgt = e + d * dist * ex["rr"] if ex["rr"] else None
        x, j = None, i + 1
        last = min(n - 1, i + ex["hold"])
        while j <= last:
            if (d > 0 and l[j] <= stop) or (d < 0 and h[j] >= stop):
                x = min(stop, o[j]) if d > 0 else max(stop, o[j])  # a gap through the stop fills at the open
                if j == i + 1:
                    x = stop if (d > 0 and o[j] > stop) or (d < 0 and o[j] < stop) else o[j]
                break
            if tgt is not None and ((d > 0 and h[j] >= tgt) or (d < 0 and l[j] <= tgt)):
                x = max(tgt, o[j]) if d > 0 else min(tgt, o[j])
                break
            if kind and j > i + 1:
                if kind == "sma5":  # pullback methods: take the bounce back over the 5-day average
                    out = (c[j] > exit_long[j]) if d > 0 else (c[j] < exit_short[j])
                elif kind.startswith("lo"):
                    out = (c[j] < exit_long[j]) if d > 0 else (c[j] > exit_short[j])
                else:  # trend methods: leave when the close crosses back through the average
                    out = (c[j] < exit_long[j]) if d > 0 else (c[j] > exit_short[j])
                if out:  # decided on the close, filled at the next open (or this close on the last day)
                    if j + 1 < n:
                        j += 1
                        x = o[j]
                    else:
                        x = c[j]
                    break
            j += 1
        if x is None:
            j = last
            x = c[j]
        g = d * (x - e) / dist
        cost = 2 * cost_bps / 1e4 * e / dist
        rs.append(g - cost)
        gross.append(g)
        days.append(str(pd.Timestamp(f.index[i]).date()))
        i = j + 1  # one trade at a time per stock
    return rs, days, gross


def run_swing(symbols: list[str], broker=None, folder: Path | None = None, years: int = B.YEARS,
              now: datetime | None = None, methods: list[dict] | None = None) -> dict:
    folder = folder or SWING_DIR
    bars_folder = B.BATTLE_DIR if folder == SWING_DIR else folder  # the battle's saved prices
    methods = methods or METHODS
    now = now or datetime.now(timezone.utc)
    start = now.replace(year=now.year - years)
    yrs = list(range(start.year, now.year + 1))
    months = [f"{y}-{m:02d}" for y in yrs for m in range(1, 13)
              if start.strftime("%Y-%m") <= f"{y}-{m:02d}" <= now.strftime("%Y-%m")]
    fighters = [{"id": f"swing:{i}", "name": m["name"], "group": m["group"], "by": f"{m['group']} swing method",
                 "what": m["what"], "grade": "–"} for i, m in enumerate(methods)]
    rep = {"status": "running", "round": "swing", "started": datetime.now().isoformat(timespec="seconds"),
           "from": str(start.date()), "to": str(now.date()), "symbols": symbols, "done": [], "skipped": [],
           "step": "starting", "account": B.ACCOUNT, "risk_per_trade": B.RISK, "fighters": fighters}
    B._write(rep, folder)
    if broker is None:
        from .live import AlpacaBroker

        broker = AlpacaBroker(feed="sip")
    trades = {f["id"]: [] for f in fighters}
    gross = {f["id"]: 0.0 for f in fighters}
    spy_month: dict[str, float] = {}
    cost = A.COST_BPS["stocks"]
    t0 = time.time()
    try:
        for k, sym in enumerate(symbols):
            rep["step"] = f"{sym}: loading five years of prices ({k + 1} of {len(symbols)})"
            B._write(rep, folder)
            raw = B.history(broker, sym, yrs, bars_folder, start, now)
            if raw is None or len(raw) < 500:
                rep["skipped"].append(sym)
                continue
            f = features(daily(raw))
            del raw
            if sym == "SPY":
                spy_month = f["close"].groupby(f.index.strftime("%Y-%m")).last().to_dict()
            rep["step"] = f"{sym}: {len(methods)} swing methods trade {len(f):,} days"
            for fi, m in zip(fighters, methods):
                r, d, g = simulate(f, m, cost)
                trades[fi["id"]].extend((day, v, sym) for day, v in zip(d, r))
                gross[fi["id"]] += float(sum(g))
            del f
            gc.collect()
            rep["done"].append(sym)
            spy = None
            if spy_month:
                base = next((spy_month[mo] for mo in months if mo in spy_month), None)
                spy = [round((spy_month[mo] / base - 1) * B.ACCOUNT, 2) if base and mo in spy_month else None for mo in months]
            rep["board"] = B.standings(fighters, trades, months, spy, gross)
            B._write(rep, folder)
    except Exception as e:
        log.exception("swing round failed")
        rep.update(status="error", error=f"{type(e).__name__}: {e}")
        B._write(rep, folder)
        return rep
    rep.update(status="done", step="done", finished=datetime.now().isoformat(timespec="seconds"),
               minutes=round((time.time() - t0) / 60, 1))
    B._write(rep, folder)
    return rep


def main() -> dict:
    from .__main__ import parse_symbols

    wl = Path.cwd() / "watchlist.txt"
    symbols = parse_symbols("", str(wl)) if wl.exists() else ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META"]
    symbols = ["SPY", "QQQ"] + [s for s in symbols if s not in ("SPY", "QQQ")]
    return run_swing(symbols)
