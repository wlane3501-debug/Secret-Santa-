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


def standings(fighters: list[dict], trades: dict[str, list], months: list[str], spy: list[float] | None) -> dict:
    rows = []
    for f in fighters:
        s = summary(trades[f["id"]], months)
        rows.append({**f, "result": s})
    rows.sort(key=lambda x: -x["result"]["dollars"])
    years = sorted({y for x in rows for y in x["result"]["years"]})
    rounds = []
    for y in years:
        res = [(x["name"], x["result"]["years"].get(y, {}).get("dollars", 0.0)) for x in rows]
        best = max(res, key=lambda t: t[1])
        rounds.append({"year": y, "results": dict(res), "winner": best[0] if best[1] != 0 else None})
    wins = {x["name"]: sum(1 for r_ in rounds if r_["winner"] == x["name"]) for x in rows}
    return {"fighters": rows, "months": months, "rounds": rounds, "round_wins": wins,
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
            rep["step"] = f"{sym}: the three methods trade {len(df):,} bars"
            _write(rep, folder)
            m = A.Market("stocks", {sym: df})
            for f in fighters:
                r, d = A.simulate(m, f["recipe"])
                trades[f["id"]].extend((str(pd.Timestamp(x).date()), float(v), sym) for x, v in zip(d, r))
            del m, df
            gc.collect()
            rep["done"].append(sym)
            spy = None
            if spy_month:
                base = next((spy_month[mo] for mo in months if mo in spy_month), None)
                spy = [round((spy_month[mo] / base - 1) * ACCOUNT, 2) if base and mo in spy_month else None for mo in months]
            rep["board"] = standings(fighters, trades, months, spy)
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
    """Pick the fighters from the Academy's latest report and run the battle on the watchlist."""
    from .__main__ import parse_symbols

    board = A.latest().get("leaderboard") or []
    fighters = pick_fighters(board, tuple(names) if names else DEFAULT_NAMES)
    if not fighters:
        rep = {"status": "error", "error": "The Academy has no stock methods yet: run a class session first."}
        _write(rep, BATTLE_DIR)
        return rep
    wl = Path.cwd() / "watchlist.txt"
    symbols = parse_symbols("", str(wl)) if wl.exists() else ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META"]
    # SPY first (the buy-and-hold line appears from the start), then QQQ: James's own market.
    symbols = ["SPY", "QQQ"] + [s for s in symbols if s not in ("SPY", "QQQ")]
    return run_battle(symbols, fighters)
