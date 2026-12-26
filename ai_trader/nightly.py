"""Overnight lab: test strategy changes on months of real prices while the market is quiet.

Run it from Task Scheduler at night and on weekends (``python -m ai_trader lab``). Each run:

1. Brings a local cache of real 5-minute bars up to date (stocks from the watchlist, and the
   crypto pairs), keeping the last ``days`` calendar days. Only new bars are downloaded.
2. Backtests the current settings and a list of one-at-a-time changes, on the older half and
   the newer half of that history separately, each half starting from a fresh desk.
3. Writes a report the app shows on the Lab tab: ``~/.ai_trader/lab/latest.json``, plus a dated
   copy for history.

A change is only called an improvement when it beats the current settings in BOTH halves:
something that only helps one stretch of time is usually luck. Nothing is changed on the live
desks automatically; adopting a winner is your decision.
"""

from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .backtest import run_backtest
from .config import TraderConfig, commission_free_costs, crypto_config, stock_config

log = logging.getLogger(__name__)

LAB_DIR = Path.home() / ".ai_trader" / "lab"
MARGIN = 0.25  # percentage points a change must win by, in each half, to count

# One change at a time from the current settings: (key, what it means, {setting: value}).
VARIANTS: list[tuple[str, str, dict]] = [
    ("baseline", "Current settings", {}),
    ("stops_tighter", "Tighter stops (1.0x the 30-min swing)", {"strategy.stop_swing": 1.0}),
    ("stops_wider", "Wider stops (2.0x the 30-min swing)", {"strategy.stop_swing": 2.0}),
    ("entry_easier", "Easier entries (team score 0.30)", {"strategy.entry_threshold": 0.30}),
    ("entry_stricter", "Stricter entries (team score 0.45)", {"strategy.entry_threshold": 0.45}),
    ("agree_less", "Less agreement needed (50%)", {"strategy.min_agreement": 0.50}),
    ("agree_more", "More agreement needed (70%)", {"strategy.min_agreement": 0.70}),
    ("target_closer", "Closer profit target (1.67x the risk)", {"strategy.target_atr": 2.5}),
    ("target_further", "Further profit target (2.67x the risk)", {"strategy.target_atr": 4.0}),
    ("trail_tighter", "Tighter trailing stop", {"strategy.trail_atr": 1.5}),
    ("trail_looser", "Looser trailing stop", {"strategy.trail_atr": 3.0}),
    ("breakeven_early", "Stop to breakeven at +0.5R", {"strategy.breakeven_at_r": 0.5}),
    ("breakeven_late", "Stop to breakeven at +1.5R", {"strategy.breakeven_at_r": 1.5}),
    ("exit_quicker", "Exit sooner when the team turns (0.20)", {"strategy.exit_threshold": 0.20}),
    ("exit_slower", "Exit later when the team turns (0.45)", {"strategy.exit_threshold": 0.45}),
    ("trend_filter", "Don't trade against the day's trend", {"strategy.trend_block": 1.0}),
    ("no_flip", "No flipping sides after a loss", {"strategy.no_flip_after_loss": True}),
    ("start_earlier", "First trade 30 min earlier", {"strategy.no_entry_first_bars": 5}),
    ("start_later", "First trade 30 min later", {"strategy.no_entry_first_bars": 17}),
    ("stop_new_earlier", "No new trades in the last 2 hours", {"strategy.no_entry_last_bars": 24}),
    ("stop_new_later", "New trades allowed until 30 min before the end", {"strategy.no_entry_last_bars": 6}),
    ("fewer_positions", "At most 3 held at once", {"risk.max_open_positions": 3}),
    ("fewer_trades", "At most 3 trades per stock per day", {"risk.max_trades_per_day": 3}),
]


def market_config(market: str) -> TraderConfig:
    """The live desks' settings, for testing: no Performance Monitor (both desks run without
    it) and no kill switch, so a bad stretch can't stop the test early and hide the rest."""
    if market == "crypto":
        cfg = crypto_config()
    else:
        cfg = stock_config()
        cfg.costs = commission_free_costs()
    cfg.monitor.enabled = False
    cfg.risk.max_drawdown = 1.0
    cfg.research.enabled = False
    return cfg


def apply(cfg: TraderConfig, changes: dict) -> TraderConfig:
    for key, value in changes.items():
        section, name = key.split(".")
        obj = getattr(cfg, section)
        if not hasattr(obj, name):
            raise AttributeError(key)
        setattr(obj, name, value)
    return cfg


def halves(data: dict[str, pd.DataFrame]) -> tuple[dict, dict, str, str, str]:
    days = sorted(set().union(*(df.index.normalize().unique() for df in data.values())))
    mid = days[len(days) // 2]
    first = {s: df[df.index < mid] for s, df in data.items()}
    second = {s: df[df.index >= mid] for s, df in data.items()}
    keep = lambda d: {s: df for s, df in d.items() if len(df) > 100}
    return keep(first), keep(second), str(days[0].date()), str(mid.date()), str(days[-1].date())


def _test(market: str, key: str, changes: dict, first: dict, second: dict) -> dict:
    """One variant on both halves (runs in a worker process)."""
    out = {"key": key}
    for name, part in (("h1", first), ("h2", second)):
        r = run_backtest(part, apply(market_config(market), changes))
        m = r.metrics
        out[name] = {"return_pct": m["total_return_pct"], "trades": m["trades"], "win_rate": m.get("win_rate_pct"),
                     "max_dd_pct": m["max_drawdown_pct"], "profit_factor": m.get("profit_factor"),
                     "sharpe": m["sharpe"]}
    return out


def verdict(v: dict, base: dict) -> str:
    d1 = v["h1"]["return_pct"] - base["h1"]["return_pct"]
    d2 = v["h2"]["return_pct"] - base["h2"]["return_pct"]
    if d1 >= MARGIN and d2 >= MARGIN:
        return "better"
    if d1 <= -MARGIN and d2 <= -MARGIN:
        return "worse"
    return "mixed"


# ---- data cache ------------------------------------------------------------------------
def cached_bars(market: str, symbols: list[str], days: int, broker=None) -> dict[str, pd.DataFrame]:
    """Real 5-minute bars for the last `days` calendar days, kept in a local cache."""
    from .live import AlpacaBroker

    path = LAB_DIR / f"bars_{market}.pkl"
    cache: dict[str, pd.DataFrame] = {}
    if path.exists():
        try:
            cache = pd.read_pickle(path)
        except Exception:  # a damaged cache is just downloaded again
            cache = {}
    broker = broker or AlpacaBroker(crypto=(market == "crypto"))
    now = datetime.now(timezone.utc)
    oldest = now - timedelta(days=days)
    have = [cache[s] for s in symbols if s in cache and len(cache[s])]
    if have and len(have) == len(symbols):
        # Only what's new since the cache's last bar (with a day of overlap for late corrections).
        last = min(df.index[-1] for df in have)
        tz = "UTC" if market == "crypto" else "America/New_York"
        start = (pd.Timestamp(last).tz_localize(tz).tz_convert("UTC") - pd.Timedelta(days=1)).to_pydatetime()
    else:
        start = oldest
    fresh = broker.bars(symbols, start=start, end=now)
    cut = pd.Timestamp(oldest).tz_convert(None)
    out = {}
    for s in symbols:
        parts = [df for df in (cache.get(s), fresh.get(s)) if df is not None and len(df)]
        if not parts:
            continue
        df = pd.concat(parts)
        df = df[~df.index.duplicated(keep="last")].sort_index()
        out[s] = df[df.index >= cut]
    LAB_DIR.mkdir(parents=True, exist_ok=True)
    pd.to_pickle(out, path)
    return out


# ---- the run -----------------------------------------------------------------------------
def _write(report: dict) -> None:
    LAB_DIR.mkdir(parents=True, exist_ok=True)
    tmp = LAB_DIR / "latest.json.tmp"
    tmp.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, LAB_DIR / "latest.json")


def run_lab(stocks: list[str] | None = None, crypto: list[str] | None = None, days: int = 120,
            only: str | None = None, max_minutes: float = 360, workers: int | None = None) -> dict:
    t0 = time.time()
    if stocks is None:
        from .__main__ import parse_symbols

        wl = Path.cwd() / "watchlist.txt"
        stocks = parse_symbols("", str(wl)) if wl.exists() else ["AAPL", "MSFT", "NVDA", "AMZN", "META", "SPY"]
    markets = {"stocks": stocks, "crypto": crypto or []}
    if only:
        markets = {only: markets[only]}
    markets = {k: v for k, v in markets.items() if v}
    started = datetime.now().isoformat(timespec="seconds")
    report = {"status": "running", "started": started, "finished": None, "days": days, "margin_pct": MARGIN,
              "markets": {}}
    _write(report)
    workers = workers or max(1, min(4, (os.cpu_count() or 2) - 2))
    for market, symbols in markets.items():
        sec = {"symbols": len(symbols), "status": "loading prices", "variants": []}
        report["markets"][market] = sec
        _write(report)
        try:
            data = cached_bars(market, symbols, days)
        except Exception as e:  # no keys, network down: report it, try the other market
            sec.update(status="error", error=f"could not load prices: {e}")
            _write(report)
            continue
        if not data:
            sec.update(status="error", error="no price data came back")
            _write(report)
            continue
        first, second, frm, mid, to = halves(data)
        sec.update(status="testing", symbols=len(data), **{"from": frm, "mid": mid, "to": to},
                   bars=int(sum(len(d) for d in data.values())))
        _write(report)
        results: dict[str, dict] = {}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            jobs = {}
            for key, desc, changes in VARIANTS:
                jobs[pool.submit(_test, market, key, changes, first, second)] = (key, desc)
            for fut in as_completed(jobs):
                key, desc = jobs[fut]
                try:
                    results[key] = {**fut.result(), "desc": desc}
                except Exception as e:
                    results[key] = {"key": key, "desc": desc, "error": str(e)}
                sec["done"] = len(results)
                sec["total"] = len(VARIANTS)
                if (time.time() - t0) / 60 > max_minutes:
                    for f in jobs:
                        f.cancel()
                    sec["stopped_early"] = True
                _write(report)  # progress for the app
        base = results.get("baseline")
        rows = []
        for key, desc, _ in VARIANTS:
            v = results.get(key)
            if v is None:
                continue
            if base and "error" not in base and "error" not in v and key != "baseline":
                v["verdict"] = verdict(v, base)
                v["gain_h1"] = round(v["h1"]["return_pct"] - base["h1"]["return_pct"], 2)
                v["gain_h2"] = round(v["h2"]["return_pct"] - base["h2"]["return_pct"], 2)
            rows.append(v)
        sec["variants"] = rows
        sec["status"] = "done"
        better = [v for v in rows if v.get("verdict") == "better"]
        better.sort(key=lambda v: min(v["gain_h1"], v["gain_h2"]), reverse=True)
        sec["best"] = [v["key"] for v in better]
        _write(report)
    report["status"] = "done"
    report["finished"] = datetime.now().isoformat(timespec="seconds")
    report["minutes"] = round((time.time() - t0) / 60, 1)
    _write(report)
    (LAB_DIR / f"{started[:10]}.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    try:  # the day's note for the Obsidian vault
        from .vault import write_day
        write_day()
    except Exception as e:
        log.warning("could not write the daily note: %s", e)
    return report


def latest() -> dict:
    path = LAB_DIR / "latest.json"
    if not path.exists():
        return {"status": "never"}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "never"}
