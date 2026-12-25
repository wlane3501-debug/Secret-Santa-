"""Why does the stock desk lose? A breakdown of its trades on months of real prices.

Replays the live stock desk's exact settings over the overnight lab's cached real bars and
breaks the trades down: why each one closed, buys vs short sells, time of day, how long it was
held, market mood, and - for losers - how far each went in our favour before turning.
Then tries alternative exits on the very same entries, so we can see what the stop and target
placement costs. Run it with:  python -m ai_trader diagnose
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import nightly
from .backtest import run_backtest
from .features import compute_features

OUT = nightly.LAB_DIR / "diagnosis.json"


def _stats(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"trades": 0}
    r = df["r_multiple"]
    wins, losses = df.loc[df.net_pnl > 0, "net_pnl"].sum(), -df.loc[df.net_pnl <= 0, "net_pnl"].sum()
    return {"trades": int(len(df)), "win_rate": round(100 * float((df.net_pnl > 0).mean()), 1),
            "avg_r": round(float(r.mean()), 3), "pnl": round(float(df.net_pnl.sum()), 2),
            "profit_factor": round(float(wins / losses), 2) if losses > 0 else None}


def _group(df: pd.DataFrame, key) -> dict:
    return {str(k): _stats(g) for k, g in df.groupby(key)}


def excursions(trades: pd.DataFrame, feats: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """For each trade: the best (MFE) and worst (MAE) move while it was open, in R."""
    rows = []
    for t in trades.itertuples():
        f = feats.get(t.symbol)
        if f is None or t.r_multiple == 0:
            rows.append((np.nan, np.nan, np.nan))
            continue
        seg = f.loc[t.entry_time:t.exit_time]
        risk_per_share = abs(t.net_pnl / t.r_multiple) / abs(t.qty) if t.qty else np.nan
        if seg.empty or not risk_per_share or not np.isfinite(risk_per_share):
            rows.append((np.nan, np.nan, np.nan))
            continue
        if t.direction > 0:
            mfe = (seg["high"].max() - t.entry_price) / risk_per_share
            mae = (t.entry_price - seg["low"].min()) / risk_per_share
        else:
            mfe = (t.entry_price - seg["low"].min()) / risk_per_share
            mae = (seg["high"].max() - t.entry_price) / risk_per_share
        rows.append((mfe, mae, risk_per_share))
    out = trades.copy()
    out[["mfe_r", "mae_r", "risk_ps"]] = rows
    return out


def what_if(trades: pd.DataFrame, feats: dict[str, pd.DataFrame], stop_mult: float, target_r: float,
            breakeven_r: float | None = None, cost_bps: float = 3.0) -> dict:
    """Same entries, different exits: stop at stop_mult x the original stop, target at target_r
    (in new R), optional move to breakeven, out by the close. Costs included."""
    res = []
    for t in trades.itertuples():
        f = feats.get(t.symbol)
        if f is None or not np.isfinite(t.risk_ps) or t.risk_ps <= 0:
            continue
        day = f.loc[t.entry_time:]
        day = day[day.index.normalize() == pd.Timestamp(t.entry_time).normalize()]
        if day.empty:
            continue
        d, e = t.direction, t.entry_price
        risk = t.risk_ps * stop_mult
        stop, target, be = e - d * risk, e + d * target_r * risk, False
        exit_px = None
        for row in day.iloc[1:].itertuples():
            hi, lo = row.high, row.low
            hit_stop = lo <= stop if d > 0 else hi >= stop
            hit_tgt = hi >= target if d > 0 else lo <= target
            if hit_stop:  # assume the worse case when both are touched in one bar
                exit_px = stop
                break
            if hit_tgt:
                exit_px = target
                break
            if breakeven_r is not None and not be and ((hi - e) * d if d > 0 else (e - lo)) >= breakeven_r * risk:
                stop, be = e, True
        if exit_px is None:
            exit_px = float(day["close"].iloc[-1])
        r = (d * (exit_px - e) - 2 * cost_bps / 1e4 * e) / risk
        res.append(r)
    r = np.array(res)
    if not len(r):
        return {"trades": 0}
    return {"trades": int(len(r)), "win_rate": round(100 * float((r > 0).mean()), 1), "avg_r": round(float(r.mean()), 3),
            "t": round(float(r.mean() / (r.std(ddof=1) / np.sqrt(len(r)))), 2) if len(r) > 2 else None}


def live_journal() -> dict:
    """What the real paper trades say (the desk's saved journal)."""
    rows = []
    for p in sorted((Path.home() / ".ai_trader" / "journal").glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    exits = [r for r in rows if str(r.get("event", "")).endswith("EXIT") and not str(r.get("event")).startswith("SHADOW")]
    if not exits:
        return {"trades": 0}
    df = pd.DataFrame(exits)
    df["net_pnl"] = df["net_pnl"].astype(float)
    df["r_multiple"] = df.get("r", 0).astype(float)
    out = {"all": _stats(df), "by_reason": _group(df, "reason")}
    entries = pd.DataFrame([r for r in rows if r.get("event") == "ENTRY"])
    if not entries.empty:
        out["entries_by_side"] = entries["qty"].astype(float).gt(0).map({True: "buy", False: "short"}).value_counts().to_dict()
    return out


def run(data: dict | None = None) -> dict:
    if data is None:  # the overnight lab's cache of real 5-minute bars
        data = pd.read_pickle(nightly.LAB_DIR / "bars_stocks.pkl")
    cfg = nightly.market_config("stocks")
    res = run_backtest(data, cfg)
    tr = res.trades
    tr = tr[~tr["shadow"]] if "shadow" in tr else tr
    feats = {s: compute_features(df, cfg.strategy.opening_range_bars) for s, df in data.items()}
    tr = excursions(tr, feats)
    et = pd.to_datetime(tr["entry_time"])
    et = et.dt.tz_convert("America/New_York") if et.dt.tz is not None else et
    mins = (pd.to_datetime(tr["exit_time"]) - pd.to_datetime(tr["entry_time"])).dt.total_seconds() / 60
    bucket = pd.cut(et.dt.hour * 60 + et.dt.minute, [0, 660, 720, 810, 900, 1440],
                    labels=["10:00-11:00", "11:00-12:00", "12:00-1:30", "1:30-3:00", "after 3:00"])
    held = pd.cut(mins, [0, 15, 30, 60, 120, 1e9], labels=["<15 min", "15-30 min", "30-60 min", "1-2 h", ">2 h"])
    losers = tr[tr.net_pnl <= 0]
    report = {
        "when": datetime.now().isoformat(timespec="seconds"),
        "days": int(pd.to_datetime(tr["entry_time"]).dt.normalize().nunique()) if len(tr) else 0,
        "symbols": len(data),
        "overall": _stats(tr),
        "by_exit": _group(tr, "exit_reason"),
        "by_side": _group(tr, tr["direction"].map({1: "buy", -1: "short"})),
        "by_time": _group(tr, bucket),
        "by_hold": _group(tr, held),
        "by_symbol": dict(sorted(_group(tr, "symbol").items(), key=lambda kv: kv[1].get("pnl", 0))),
        "losers": {
            "count": int(len(losers)),
            "went_half_r_our_way_first_pct": round(100 * float((losers.mfe_r >= 0.5).mean()), 1),
            "went_1r_our_way_first_pct": round(100 * float((losers.mfe_r >= 1.0).mean()), 1),
            "median_best_r": round(float(losers.mfe_r.median()), 2),
        },
        "winners": {"median_worst_r": round(float(tr[tr.net_pnl > 0].mae_r.median()), 2)},
        "what_if": {},
        "rejections": res.rejections,
        "live": live_journal(),
    }
    grid = {"as is (approx.)": (1.0, cfg.strategy.target_atr / cfg.strategy.stop_atr, cfg.strategy.breakeven_at_r)}
    for sm in (1.0, 1.5, 2.0):
        for tg in (0.75, 1.0, 1.5, 2.0):
            grid[f"stop x{sm}, target {tg}R"] = (sm, tg, None)
            grid[f"stop x{sm}, target {tg}R, breakeven at 0.5R"] = (sm, tg, 0.5)
    for name, (sm, tg, be) in grid.items():
        report["what_if"][name] = what_if(tr, feats, sm, tg, be)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return report


# ---- what did the winning entries have in common? ------------------------------------------

FACTORS = {
    "with VWAP (ATRs)": lambda r, d: d * r["vwap_dev"],
    "with the day's move (z)": lambda r, d: d * r["day_z"],
    "RSI in our direction": lambda r, d: r["rsi"] if d > 0 else 100 - r["rsi"],
    "trend strength (ADX)": lambda r, d: r["adx"],
    "volatility vs normal": lambda r, d: r["vol_ratio"],
    "volume vs normal": lambda r, d: r["rel_volume"],
    "band position (ours)": lambda r, d: r["bb_pos"] if d > 0 else 1 - r["bb_pos"],
    "momentum (ours)": lambda r, d: d * r["roc"],
    "order flow (ours)": lambda r, d: d * r["flow"],
    "above long trend (ours)": lambda r, d: d * (r["close"] / r["ema_trend"] - 1) * 100,
    "fast vs slow average (ours)": lambda r, d: d * (r["ema_fast"] / r["ema_slow"] - 1) * 100,
    "minutes after 9:30": lambda r, d: 5 * (r["bar_of_day"] + 1),
}


def entry_table(trades: pd.DataFrame, feats: dict[str, pd.DataFrame], journal: list[dict]) -> pd.DataFrame:
    why = {(j["symbol"], j["time"]): j.get("why", "") for j in journal if j.get("event", "").endswith("ENTRY")}
    rows = []
    for t in trades.itertuples():
        f = feats[t.symbol]
        i = f.index.get_loc(t.entry_time) - 1
        if i < 0:
            continue
        r, d = f.iloc[i], t.direction
        row = {k: fn(r, d) for k, fn in FACTORS.items()}
        w = why.get((t.symbol, str(t.entry_time)), "")
        row["regime"] = w.split(" consensus")[0] if " consensus" in w else "?"
        try:
            row["conviction"] = float(w.split("conviction ")[1].split()[0].rstrip(","))
        except (IndexError, ValueError):
            row["conviction"] = float("nan")
        row.update(side="buy" if d > 0 else "short", r=t.r_multiple, win=t.net_pnl > 0, day=pd.Timestamp(t.entry_time).normalize())
        rows.append(row)
    return pd.DataFrame(rows)


def entry_factors(data: dict, changes: dict | None = None) -> dict:
    """Quintiles of each factor at the moment of entry, win rate and average R in each half."""
    from .tuning import CALM_EXITS
    cfg = nightly.apply(nightly.market_config("stocks"), changes if changes is not None else CALM_EXITS)
    res = run_backtest(data, cfg)
    feats = {s: compute_features(df, cfg.strategy.opening_range_bars) for s, df in data.items()}
    tab = entry_table(res.trades, feats, res.journal)
    days = sorted(tab.day.unique())
    tab["half"] = (tab.day >= days[len(days) // 2]).map({False: "h1", True: "h2"})
    out = {}
    for k in [*FACTORS, "conviction"]:
        tab["q"] = pd.qcut(tab[k].rank(method="first"), 5, labels=["lowest", "low", "mid", "high", "highest"])
        g = tab.groupby(["q", "half"], observed=True).agg(n=("r", "size"), win=("win", "mean"), avg_r=("r", "mean"),
                                                          lo=(k, "min"), hi=(k, "max"))
        out[k] = {f"{q} [{g.loc[q].lo.min():.2f}..{g.loc[q].hi.max():.2f}]":
                  {h: f"{100 * g.loc[(q, h)].win:.0f}% won, {g.loc[(q, h)].avg_r:+.2f}R ({int(g.loc[(q, h)].n)})"
                   for h in ("h1", "h2") if (q, h) in g.index}
                  for q in g.index.get_level_values(0).unique()}
    for k in ("regime", "side"):
        g = tab.groupby([k, "half"]).agg(n=("r", "size"), win=("win", "mean"), avg_r=("r", "mean"))
        out[k] = {f"{a} {h}": f"{100 * x.win:.0f}% won, {x.avg_r:+.2f}R ({int(x.n)})" for (a, h), x in g.iterrows()}
    (nightly.LAB_DIR / "entry_factors.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out
