"""Account performance by stock: top earners and top losers for the latest trading day,
the last 7 days and the last 30 days, plus the cumulative profit curve behind them.

Profit is realized profit from closed trades, after costs. With Alpaca it comes from the
account's own fills (so it survives restarts of the desk); in the demo it comes from the
desk's trade book. Positions the desk doesn't manage (another bot's, or ones you placed
by hand) are left out.
"""

from __future__ import annotations

from collections import defaultdict

import pandas as pd

PERIODS = (("day", "Latest trading day", None), ("week", "Last 7 days", 7), ("month", "Last 30 days", 30))
TOP_N = 5


def closes_from_fills(fills: list[dict], start: dict[str, float] | None = None) -> list[dict]:
    """Turn broker fills into closed-trade profits, matched first-in first-out.

    fills: [{"symbol", "qty" (signed: + buy, - sell), "price", "time"}] in time order.
    start: what was already held before the first fill (its buying price is unknown). Fills that
    only unwind it are skipped, so they can't be mistaken for new trades.
    Returns [{"symbol", "time", "pnl", "side"}], one row per closing fill.
    """
    lots: dict[str, list[list[float]]] = defaultdict(list)  # symbol -> [[signed qty, price], ...]
    before = {k: v for k, v in (start or {}).items() if abs(v) > 1e-6}
    out = []
    for f in fills:
        s, q, p = f["symbol"], float(f["qty"]), float(f["price"])
        if s in before:
            r = before[s]
            after = r + q
            if (r > 0) == (after > 0) and abs(after) > 1e-6:
                before[s] = after  # still unwinding (or adding to) the old holding
                continue
            before.pop(s)
            q = after if abs(after) > 1e-6 else 0.0  # only the part past flat is a new trade
            if not q:
                continue
        book, pnl, closed = lots[s], 0.0, False
        while q and book and (book[0][0] > 0) != (q > 0):
            m = min(abs(q), abs(book[0][0]))
            sign = 1 if book[0][0] > 0 else -1
            pnl += m * (p - book[0][1]) * sign
            book[0][0] -= m * sign
            q += m * sign
            closed = True
            if abs(book[0][0]) < 1e-9:
                book.pop(0)
        if abs(q) > 1e-9:
            book.append([q, p])
        if closed:
            out.append({"symbol": s, "time": pd.Timestamp(f["time"]), "pnl": pnl,
                        "side": "long" if f["qty"] < 0 else "short"})
    return out


def _money(x: float) -> str:
    return ("+" if x >= 0 else "−") + f"${abs(x):,.2f}"


def _bucket(t: pd.Timestamp) -> str:
    if t.tzinfo is not None:
        t = t.tz_convert("America/New_York")
    m = t.hour * 60 + t.minute
    return "the first hour (to 11:30)" if m < 690 else "midday (11:30 to 2)" if m < 840 else "the last two hours"


def weekly_review(rows: list[dict], crypto: bool = False) -> dict | None:
    """The week's payoff: best day, one thing that worked, one thing to sharpen. Facts only."""
    if len(rows) < 3:
        return None
    by_day: dict = defaultdict(float)
    for c in rows:
        by_day[c["time"].date()] += c["pnl"]
    best_day = max(by_day, key=by_day.get)
    groups: list[tuple[str, dict]] = []
    def add(kind: str, key_fn):
        g: dict = defaultdict(lambda: [0.0, 0, 0])
        for c in rows:
            k = key_fn(c)
            g[k][0] += c["pnl"]; g[k][1] += 1; g[k][2] += c["pnl"] > 0
        if len(g) > 1:
            for k, (pnl, n, w) in g.items():
                groups.append((kind, {"name": k, "pnl": pnl, "trades": n, "wins": w}))
    add("symbol", lambda c: c["symbol"])
    add("side", lambda c: "Buying (long)" if c["side"] == "long" else "Short selling")
    if not crypto:
        add("time", lambda c: _bucket(c["time"]))
    usable = [(k, g) for k, g in groups if g["trades"] >= 2]
    if not usable:
        return None
    k_good, good = max(usable, key=lambda x: x[1]["pnl"])
    k_bad, bad = min(usable, key=lambda x: x[1]["pnl"])
    def say(kind, g, well):
        stat = f"{_money(g['pnl'])} over {g['trades']} trades, {g['wins']} won"
        if kind == "symbol":
            return f"{g['name']}: {stat}." + ("" if well else f" Its losses cost the most this week.")
        if kind == "side":
            return f"{g['name']}: {stat}."
        return f"Trades closed in {g['name']}: {stat}."
    return {
        "best_day": {"date": str(best_day), "label": f"{best_day:%a %b} {best_day.day}", "pnl": round(by_day[best_day], 2)},
        "well": say(k_good, good, True) if good["pnl"] > 0 else None,
        "sharpen": say(k_bad, bad, False) if bad["pnl"] < 0 else None,
    }


def summarize(closes: list[dict], now: pd.Timestamp, crypto: bool = False) -> dict:
    """Top earners/losers per period and a cumulative profit curve over the last 30 days."""
    closes = sorted(closes, key=lambda c: c["time"])
    now = pd.Timestamp(now)
    days = sorted({c["time"].normalize() for c in closes if c["time"] <= now})
    last_day = days[-1] if days else None
    periods = {}
    for key, label, n in PERIODS:
        if n is None:
            start = last_day
            label = label + (f" ({last_day:%a %b} {last_day.day})" if last_day is not None else "")
        else:
            start = now.normalize() - pd.Timedelta(days=n - 1)
        rows = [c for c in closes if start is not None and c["time"] >= start and c["time"] <= now]
        per: dict[str, dict] = {}
        for c in rows:
            d = per.setdefault(c["symbol"], {"symbol": c["symbol"], "pnl": 0.0, "trades": 0, "wins": 0})
            d["pnl"] += c["pnl"]; d["trades"] += 1; d["wins"] += c["pnl"] > 0
        ranked = sorted(per.values(), key=lambda d: d["pnl"], reverse=True)
        for d in ranked:
            d["pnl"] = round(d["pnl"], 2)
        wins = sum(c["pnl"] > 0 for c in rows)
        periods[key] = {
            "label": label,
            "from": None if start is None else str(start.date()),
            "total": round(sum(c["pnl"] for c in rows), 2),
            "trades": len(rows),
            "win_rate": round(100 * wins / len(rows), 1) if rows else None,
            "earners": [d for d in ranked if d["pnl"] > 0][:TOP_N],
            "losers": sorted([d for d in ranked if d["pnl"] < 0], key=lambda d: d["pnl"])[:TOP_N],
            "by_symbol": ranked,
        }
    month_start = now.normalize() - pd.Timedelta(days=29)
    run, curve = 0.0, []
    for c in closes:
        if month_start <= c["time"] <= now:
            run += c["pnl"]
            curve.append([str(c["time"]), round(run, 2)])
    week_start = now.normalize() - pd.Timedelta(days=6)
    review = weekly_review([c for c in closes if week_start <= c["time"] <= now], crypto)
    return {"periods": periods, "curve": curve, "review": review, "hours": hour_grid(closes, now, crypto),
            "as_of": str(now)}


def hour_grid(closes: list[dict], now: pd.Timestamp, crypto: bool = False, days: int = 10) -> dict:
    """Wins and losses by hour of day: a cell per (trading day, hour) for the last `days` days with
    trades, plus totals per hour over 30 days, to see which hours make or lose money."""
    hours = list(range(24)) if crypto else list(range(9, 16))
    recent = sorted({c["time"].normalize() for c in closes if c["time"] <= now})[-days:]
    cells = []
    for d in recent:
        row = []
        for h in hours:
            cs = [c for c in closes if c["time"].normalize() == d and c["time"].hour == h]
            row.append({"n": len(cs), "pnl": round(sum(c["pnl"] for c in cs), 2), "won": sum(c["pnl"] > 0 for c in cs)})
        cells.append({"day": str(d.date()), "cells": row})
    start = now.normalize() - pd.Timedelta(days=29)
    by_hour = []
    for h in hours:
        cs = [c for c in closes if start <= c["time"] <= now and c["time"].hour == h]
        by_hour.append({"hour": h, "trades": len(cs), "won": sum(c["pnl"] > 0 for c in cs),
                        "pnl": round(sum(c["pnl"] for c in cs), 2)})
    return {"hours": hours, "days": cells, "by_hour": by_hour}


def demo_closes(trades) -> list[dict]:
    """Closed trades from the desk's own book (demo mode). Paper (shadow) trades don't count."""
    return [{"symbol": t.symbol, "time": pd.Timestamp(t.exit_time), "pnl": t.net_pnl,
             "side": "long" if t.direction > 0 else "short"} for t in trades if not t.shadow]
