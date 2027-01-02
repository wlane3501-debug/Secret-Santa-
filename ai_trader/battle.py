"""The Five-Year Battle: the Academy's top methods, tested head to head on five years of real prices.

The three best stock methods on the Master Scorer's board (or the ones named) are frozen as they are
today and run through every trading day of the last five years, on the desk's own watchlist, with
the Academy's simulator and costs: enter at the next bar's open, fixed stop and target, out by the
close, one trade at a time per stock.

Money is shown on a $100,000 account risking 0.5% ($500) a trade, the desk's own risk per trade, so
+1R = +$500. No compounding, so every year counts the same.

Prices come from Alpaca, one stock and one year at a time, and are cached on disk, so the PC never
holds more than one stock's five years in memory. Progress is written after every stock, so the
page can show the battle building; when it's done the page replays it month by month.
"""

from __future__ import annotations

import gc
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import academy as A

log = logging.getLogger(__name__)

BATTLE_DIR = Path.home() / ".ai_trader" / "battle"
YEARS = 5
ACCOUNT = 100_000.0
RISK = 0.005  # the desk's risk per trade: 0.5% of the account
DEFAULT_NAMES = ("Zed", "Lux", "Pia", "James")

# James: the key-level breakout from the user's video (a trading group's reel). Before the open he
# marks a key level; when price breaks through it he buys (calls on QQQ), then sells in pieces as it
# runs and keeps a last piece. Tested here on the shares: no options, no futures.
JAMES = {"id": "guest:james", "name": "James", "by": "Guest (from your video)", "grade": "–",
         "what": "Key level breakout: buy the first break above a level set before the day (sell a break "
                 "below), one trade a day, mornings only; sell a third at 1R, a third at 2R and the last at 4R or the close, "
                 "stop to break-even after the first sale",
         "recipe": {"signals": ["level_break"], "need": 1, "side": "both", "with_trend": False,
                    "min_rel_volume": 0, "start": 1, "stop_before": 30, "stop_atr": 1.5, "rr": 4.0,
                    "scale": [1.0, 2.0], "hold": 999, "once_a_day": True},
         "exam": {"trades": None, "win_rate": None, "avg_r": None, "t": None}}
GUESTS = {"James": JAMES}

# -- The Grand Battle: every classic method, and methods the AI designed ----------------------

# Timing that fits how each classic is actually traded (the rest: from 9:35, out by 3:30).
_ONCE = {"orb", "orb5", "orb15", "nr7_orb", "trend_orb", "pdh_break", "red_to_green", "pivot_break",
         "level_break", "gap_go", "gap_fade", "gap_fill", "opening_drive", "opening_reversal", "late_momentum",
         "last_half_hour", "failed_break", "vwap_reclaim"}
_TIMING = {"last_half_hour": {"stop_before": 1, "rr": 10.0, "hold": 999},
           "late_momentum": {"stop_before": 1, "rr": 10.0, "hold": 999}}


def classic_fighters() -> list[dict]:
    """Every method in the Academy's catalog, traded alone with plain exits: stop 1.5 ATR,
    target 2R, out within two hours or by the close."""
    out = []
    for key, (name, what, _fn, family) in A.CATALOG.items():
        rec = {"signals": [key], "need": 1, "side": "both", "start": 1, "stop_before": 6,
               "stop_atr": 1.5, "rr": 2.0, "hold": 24, **_TIMING.get(key, {})}
        if key in _ONCE:
            rec["once_a_day"] = True
        out.append({"id": f"classic:{key}", "name": name, "group": "Classic", "by": f"Classic ({family})",
                    "what": what, "recipe": rec, "grade": "–"})
    return out


# Methods the AI designed for this battle, written down before seeing any five-year results.
# Each leans on an effect with published evidence or a well-reasoned market habit, and on filters
# that cut the trades the plain versions lose on. None is promised to make money: the battle decides.
AI_METHODS = [
    ("Stocks-in-play ORB", "5-minute opening range break, only on heavy volume, held to the close with a tight stop "
     "(after Zarattini, Barbon and Aziz, 2023)",
     {"signals": ["orb5"], "min_rel_volume": 2.0, "stop_atr": 1.0, "rr": 10.0, "hold": 999, "start": 1,
      "stop_before": 2, "once_a_day": True}),
    ("Last-half-hour momentum", "At 3:20, follow the first half hour's direction into the close (Gao et al., 2018)",
     {"signals": ["last_half_hour"], "stop_atr": 2.0, "rr": 10.0, "hold": 999, "start": 1, "stop_before": 1,
      "once_a_day": True}),
    ("Trend-day VWAP pullback", "After 10:30, on a day already moving strongly, buy the dip to the 9 EMA above VWAP "
     "(sell the mirror); sell a half at 1.5R",
     {"signals": ["vwap_pullback"], "with_trend": True, "stop_atr": 1.0, "rr": 3.0, "scale": [1.5], "hold": 999,
      "start": 12, "stop_before": 6}),
    ("Failed-breakout fade", "A break of yesterday's high that fails within 15 minutes is faded, back into the range",
     {"signals": ["failed_break"], "stop_atr": 1.0, "rr": 2.0, "hold": 24, "start": 3, "stop_before": 6, "once_a_day": True}),
    ("Small-gap fill", "A small opening gap (not news-sized) drifts back to yesterday's close",
     {"signals": ["gap_fill"], "stop_atr": 1.5, "rr": 1.5, "hold": 36, "start": 1, "stop_before": 6, "once_a_day": True}),
    ("NR7 trend breakout", "After a quiet day, trade the opening range break only with today's move",
     {"signals": ["nr7_orb"], "with_trend": True, "stop_atr": 1.5, "rr": 3.0, "scale": [1.0], "hold": 999,
      "start": 6, "stop_before": 6, "once_a_day": True}),
    ("Confirmed level break", "Yesterday's high or low broken on 1.5x volume with the day's move; sell in thirds",
     {"signals": ["pdh_break"], "with_trend": True, "min_rel_volume": 1.5, "stop_atr": 1.5, "rr": 4.0,
      "scale": [1.0, 2.0], "hold": 999, "start": 1, "stop_before": 12, "once_a_day": True}),
    ("Dip in a strong day", "RSI(2) flush against a day that is already strongly up (or the mirror): a quick snap back",
     {"signals": ["rsi2"], "with_trend": True, "stop_atr": 1.5, "rr": 1.5, "hold": 12, "start": 12, "stop_before": 6}),
    ("Power hour trend", "Two hours before the close, join a trend day on rising volume and hold to the bell",
     {"signals": ["late_momentum"], "min_rel_volume": 1.2, "stop_atr": 1.5, "rr": 10.0, "hold": 999, "start": 1,
      "stop_before": 1, "once_a_day": True}),
    ("Opening reversal", "At 10:30, fade a big first half hour that has already lost VWAP",
     {"signals": ["opening_reversal"], "stop_atr": 1.0, "rr": 2.5, "hold": 999, "start": 12, "stop_before": 6,
      "once_a_day": True}),
    ("Squeeze with the trend", "After a quiet stretch, follow the first big bar or Keltner break, only with the day",
     {"signals": ["squeeze", "keltner"], "need": 1, "with_trend": True, "stop_atr": 1.5, "rr": 3.0, "scale": [1.0],
      "hold": 48, "start": 6, "stop_before": 6}),
    ("Pivot magnet", "A poke through R1/S1 that closes back inside is faded toward the pivot",
     {"signals": ["pivot_fade"], "stop_atr": 1.0, "rr": 1.5, "hold": 24, "start": 6, "stop_before": 6}),
    ("Red-to-green on volume", "Through yesterday's close on 1.5x volume with the day's move; sell in halves",
     {"signals": ["red_to_green"], "with_trend": True, "min_rel_volume": 1.5, "stop_atr": 1.5, "rr": 3.0,
      "scale": [1.5], "hold": 999, "start": 1, "stop_before": 6, "once_a_day": True}),
]


def ai_fighters() -> list[dict]:
    out = []
    for i, (name, what, rec) in enumerate(AI_METHODS, 1):
        out.append({"id": f"ai:{i}", "name": name, "group": "AI", "by": "Designed by the AI", "what": what,
                    "recipe": {"need": 1, "side": "both", **rec}, "grade": "–"})
    return out


def grand_lineup(board: list[dict]) -> list[dict]:
    """Every classic, every AI method, the Academy's top three and James."""
    academy = [dict(f, group="Academy") for f in pick_fighters(board, ("Zed", "Lux", "Pia"), n=3)]
    return classic_fighters() + ai_fighters() + academy + [dict(JAMES, group="Guest")]


def _write(rep: dict, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "latest.json.tmp"
    tmp.write_text(json.dumps(rep, default=str), encoding="utf-8")
    os.replace(tmp, folder / "latest.json")


def latest(folder: Path | None = None) -> dict:
    try:
        return json.loads(((folder or BATTLE_DIR) / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "never"}


def pick_fighters(board: list[dict], names=DEFAULT_NAMES, n: int = 4) -> list[dict]:
    """The named methods from the Academy's stock leaderboard (best-ranked one of each name), or the top n."""
    stocks = [e for e in board if e.get("market") == "stocks" and e.get("recipe")]
    out, seen = [], set()
    guests = [GUESTS[x] for x in names if x in GUESTS]
    names = [x for x in names if x not in GUESTS]
    n = max(0, n - len(guests))
    for want in names:
        e = next((e for e in stocks if e["name"].split("'")[0] == want and e["id"] not in seen), None)
        if e:
            out.append(e)
            seen.add(e["id"])
    for e in stocks:  # fill up from the top of the board if a name is missing
        if len(out) >= n:
            break
        if e["id"] not in seen:
            out.append(e)
            seen.add(e["id"])
    return [{"id": e["id"], "name": e["name"].split("'")[0], "by": e.get("by"), "what": e.get("what"),
             "recipe": e["recipe"], "grade": e.get("grade"),
             "exam": {k: e["exam"].get(k) for k in ("trades", "win_rate", "avg_r", "t")}} for e in out[:n]] + \
        [dict(g) for g in guests]


# -- prices ---------------------------------------------------------------------------------------

def year_bars(broker, sym: str, year: int, folder: Path, start: datetime, now: datetime) -> pd.DataFrame | None:
    """One stock's 5-minute bars for one calendar year (from `start` on), from the cache or Alpaca.
    Finished years are kept on disk; the current year is always fetched fresh."""
    path = folder / "bars" / f"{sym.replace('/', '_')}_{year}.pkl"
    done = year < now.year
    if done and path.exists():
        try:
            return pd.read_pickle(path)
        except Exception:
            pass
    a = max(datetime(year, 1, 1, tzinfo=timezone.utc), start)
    b = min(datetime(year + 1, 1, 1, tzinfo=timezone.utc), now - timedelta(minutes=30))  # free data: not the last 15 min
    if a >= b:
        return None
    df = _fetch(broker, sym, a, b)
    if df is None:
        df = pd.DataFrame(columns=["open", "high", "low", "close", "volume"], dtype=float)
    if done:
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_pickle(path)
    return df


PAUSE = 1.0  # seconds between downloads: the desks share Alpaca's ~200 requests a minute
RETRIES = 8


def _fetch(broker, sym: str, a: datetime, b: datetime, sleep=time.sleep) -> pd.DataFrame | None:
    """broker.bars for one stock, waiting and retrying when Alpaca says too many requests (429)."""
    for k in range(RETRIES):
        try:
            out = broker.bars([sym], start=a, end=b).get(sym)
            sleep(PAUSE)
            return out
        except Exception as e:
            if "429" not in str(e) or k == RETRIES - 1:
                raise
            wait = min(60, 10 * (k + 1))
            log.warning("%s: Alpaca says too many requests; waiting %d s", sym, wait)
            sleep(wait)
    return None


def history(broker, sym: str, years: list[int], folder: Path, start: datetime, now: datetime) -> pd.DataFrame | None:
    parts = [p for p in (year_bars(broker, sym, y, folder, start, now) for y in years) if p is not None and len(p)]
    if not parts:
        return None
    df = pd.concat(parts)
    return df[~df.index.duplicated(keep="last")].sort_index()


# -- scoring --------------------------------------------------------------------------------------

def summary(trades: list[tuple[str, float]], months: list[str]) -> dict:
    """trades: (YYYY-MM-DD, R). Monthly curve in dollars, per-year results, and the usual stats."""
    r = np.array([t[1] for t in trades], dtype=float)
    st = A.stats(r)
    by_month: dict[str, float] = {}
    by_year: dict[str, list[float]] = {}
    for d, x, *_ in trades:
        by_month[d[:7]] = by_month.get(d[:7], 0.0) + x
        by_year.setdefault(d[:4], []).append(x)
    per = RISK * ACCOUNT
    curve, run = [], 0.0
    for m in months:
        run += by_month.get(m, 0.0) * per
        curve.append(round(run, 2))
    peak = np.maximum.accumulate(np.r_[0.0, curve]) if curve else np.array([0.0])
    worst = float((peak[1:] - np.array(curve)).max()) if curve else 0.0
    years = {y: {"trades": len(v), "r": round(float(sum(v)), 2), "dollars": round(float(sum(v)) * per, 2),
                 "win_rate": round(100 * float(np.mean(np.array(v) > 0)), 1) if v else None}
             for y, v in sorted(by_year.items())}
    q = np.array([t[1] for t in trades if len(t) > 2 and t[2] == "QQQ"], dtype=float)
    qqq = {**A.stats(q), "dollars": round(float(q.sum()) * per, 2)} if len(q) else None
    return {**st, "qqq": qqq, "dollars": round(float(r.sum()) * per, 2), "curve": curve, "years": years,
            "worst_drop": round(worst, 2), "winning_months": sum(1 for m in months if by_month.get(m, 0) > 0),
            "losing_months": sum(1 for m in months if by_month.get(m, 0) < 0)}


MIN_TRADES = 100


class no_costs:
    """Inside this block the Academy simulates with zero trading costs."""

    def __enter__(self):
        self.saved = dict(A.COST_BPS)
        for k in A.COST_BPS:
            A.COST_BPS[k] = 0.0

    def __exit__(self, *exc):
        A.COST_BPS.update(self.saved)


def insights(rows: list[dict]) -> dict:
    """What the battle says, in numbers: how many methods have an edge before costs, how many keep
    it after, how much costs take per trade, and how much cheaper trades would have to be."""
    real = [x for x in rows if x["result"]["trades"] >= MIN_TRADES and "gross_avg_r" in x["result"]]
    if not real:
        return {}
    med = lambda v: float(np.median(v)) if len(v) else 0.0
    edge_before = [x for x in real if x["result"]["gross_avg_r"] > 0]
    edge_after = [x for x in real if x["result"]["avg_r"] > 0]
    best = max(real, key=lambda x: x["result"]["gross_avg_r"])
    bs = best["result"]
    # To turn the best raw edge profitable, costs per trade (in R) must fall below that edge:
    # the same cost in dollars spread over a wider stop or a longer, bigger move.
    need = (bs["cost_r"] / bs["gross_avg_r"]) if bs["gross_avg_r"] > 0 else None
    return {"fighters": len(real), "edge_before_costs": len(edge_before), "edge_after_costs": len(edge_after),
            "median_gross_r": round(med([x["result"]["gross_avg_r"] for x in real]), 3),
            "median_cost_r": round(med([x["result"]["cost_r"] for x in real]), 3),
            "best_gross": {"name": best["name"], "gross_avg_r": bs["gross_avg_r"], "cost_r": bs["cost_r"],
                           "up_years_gross": None},
            "cost_vs_edge": round(need, 1) if need else None}


def verdict(s: dict, n_years: int) -> str:
    """Passed: made money overall and in at least 4 of every 5 years, with an edge that chance
    rarely produces (t >= 2) over 100+ trades. Close: made money but not steadily. Failed: lost."""
    if s["trades"] < MIN_TRADES:
        return "Too few trades"
    if s["dollars"] <= 0:
        return "Failed"
    steady = s["up_years"] >= max(1, round(0.8 * n_years))
    return "Passed" if steady and s["t"] >= 2 else "Close"


def standings(fighters: list[dict], trades: dict[str, list], months: list[str], spy: list[float] | None,
              gross: dict[str, float] | None = None) -> dict:
    rows = []
    for f in fighters:
        s = summary(trades[f["id"]], months)
        if gross is not None and s["trades"]:
            g = gross.get(f["id"], 0.0)
            s["gross_avg_r"] = round(g / s["trades"], 3)  # the edge before any cost
            s["cost_r"] = round(s["gross_avg_r"] - s["avg_r"], 3)  # what costs take from every trade
            s["gross_dollars"] = round(g * RISK * ACCOUNT, 2)
        s["up_years"] = sum(1 for y in s["years"].values() if y["dollars"] > 0)
        s["verdict"] = verdict(s, len(s["years"]))
        rows.append({k: v for k, v in f.items() if k != "recipe"} | {"result": s})
    # Fighters with too few trades to judge go below everyone with a real record.
    rows.sort(key=lambda x: (x["result"]["trades"] < MIN_TRADES, -x["result"]["dollars"]))
    group_best: dict[str, str] = {}
    for x in rows:  # best of each group: Classic, AI, Academy, Guest
        group_best.setdefault(x.get("group") or "Academy", x["name"])
    years = sorted({y for x in rows for y in x["result"]["years"]})
    rounds = []
    for y in years:
        res = [(x["name"], x["result"]["years"].get(y, {}).get("dollars", 0.0)) for x in rows]
        best = max(res, key=lambda t: t[1])
        rounds.append({"year": y, "results": dict(res), "winner": best[0] if best[1] != 0 else None})
    wins = {x["name"]: sum(1 for r_ in rounds if r_["winner"] == x["name"]) for x in rows}
    return {"fighters": rows, "months": months, "rounds": rounds, "round_wins": wins, "best_of_group": group_best,
            "insights": insights(rows),
            "passed": [x["name"] for x in rows if x["result"]["verdict"] == "Passed"],
            "leader": rows[0]["name"] if rows and rows[0]["result"]["trades"] else None, "spy": spy}


def run_battle(symbols: list[str], fighters: list[dict], broker=None, folder: Path | None = None,
               years: int = YEARS, now: datetime | None = None) -> dict:
    folder = folder or BATTLE_DIR
    now = now or datetime.now(timezone.utc)
    start = now.replace(year=now.year - years)  # the last five years, to the day
    yrs = list(range(start.year, now.year + 1))
    months = [f"{y}-{m:02d}" for y in yrs for m in range(1, 13)
              if start.strftime("%Y-%m") <= f"{y}-{m:02d}" <= now.strftime("%Y-%m")]
    rep = {"status": "running", "started": datetime.now().isoformat(timespec="seconds"),
           "from": str(start.date()), "to": str(now.date()), "symbols": symbols, "done": [], "skipped": [],
           "step": "starting", "account": ACCOUNT, "risk_per_trade": RISK, "fighters": fighters}
    _write(rep, folder)
    if broker is None:
        from .live import AlpacaBroker

        broker = AlpacaBroker(feed="sip")
    trades: dict[str, list] = {f["id"]: [] for f in fighters}
    gross: dict[str, float] = {f["id"]: 0.0 for f in fighters}
    spy_month: dict[str, float] = {}
    t0 = time.time()
    try:
        for i, sym in enumerate(symbols):
            rep["step"] = f"{sym}: downloading {yrs[0]}-{yrs[-1]} ({i + 1} of {len(symbols)})"
            _write(rep, folder)
            try:
                df = history(broker, sym, yrs, folder, start, now)
            except Exception as e:
                if getattr(broker, "feed", None) == "sip" and "403" in str(e):  # no SIP history on this plan
                    broker.feed = "iex"
                    df = history(broker, sym, yrs, folder, start, now)
                else:
                    raise
            if df is None or len(df) < 500:
                rep["skipped"].append(sym)
                continue
            if sym == "SPY":
                c = df["close"]
                spy_month = c.groupby(c.index.strftime("%Y-%m")).last().to_dict()
            rep["step"] = f"{sym}: {len(fighters)} fighters trade {len(df):,} bars"
            _write(rep, folder)
            m = A.Market("stocks", {sym: df})
            for f in fighters:
                r, d = A.simulate(m, f["recipe"])
                trades[f["id"]].extend((str(pd.Timestamp(x).date()), float(v), sym) for x, v in zip(d, r))
                with no_costs():  # the same trades before costs: how big the edge itself is
                    g, _ = A.simulate(m, f["recipe"])
                gross[f["id"]] += float(g.sum())
            del m, df
            gc.collect()
            rep["done"].append(sym)
            spy = None
            if spy_month:
                base = next((spy_month[mo] for mo in months if mo in spy_month), None)
                spy = [round((spy_month[mo] / base - 1) * ACCOUNT, 2) if base and mo in spy_month else None for mo in months]
            rep["board"] = standings(fighters, trades, months, spy, gross)
            _write(rep, folder)
    except Exception as e:
        log.exception("battle failed")
        rep.update(status="error", error=f"{type(e).__name__}: {e}")
        _write(rep, folder)
        return rep
    rep.update(status="done", step="done", finished=datetime.now().isoformat(timespec="seconds"),
               minutes=round((time.time() - t0) / 60, 1))
    _write(rep, folder)
    return rep


def main(names: list[str] | None = None) -> dict:
    """The Grand Battle on the watchlist (or only the named fighters)."""
    from .__main__ import parse_symbols

    board = A.latest().get("leaderboard") or []
    fighters = pick_fighters(board, tuple(names)) if names else grand_lineup(board)
    if not fighters:
        rep = {"status": "error", "error": "The Academy has no stock methods yet: run a class session first."}
        _write(rep, BATTLE_DIR)
        return rep
    wl = Path.cwd() / "watchlist.txt"
    symbols = parse_symbols("", str(wl)) if wl.exists() else ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META"]
    # SPY first (the buy-and-hold line appears from the start), then QQQ: James's own market.
    symbols = ["SPY", "QQQ"] + [s for s in symbols if s not in ("SPY", "QQQ")]
    return run_battle(symbols, fighters)
