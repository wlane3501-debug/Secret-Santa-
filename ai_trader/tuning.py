"""Test whole new setups (several changes at once) on both halves of the real price history.

The overnight lab changes one setting at a time. A rework changes several together, so this
runs named bundles side by side and prints win rate, profit factor and return for each half.
A setup only counts if it holds up in BOTH halves.   python -m ai_trader.tuning [names...]
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from . import nightly

# Exits that let winners run to the close and stop shaking out trades on noise.
CALM_EXITS = {"strategy.exit_threshold": 9.0,  # don't bail when the team wobbles (those exits won 27%)
              "strategy.stop_swing": 3.0, "strategy.stop_atr": 3.0,  # 2x room: quick stop-outs won 10%
              "strategy.target_atr": 3.0, "risk.min_reward_risk": 0.9,  # take profit at 1x the risk
              "strategy.breakeven_at_r": 9.0}  # no breakeven / trailing: it turned winners into scratches
MORNING = {"strategy.no_entry_last_bars": 48}  # new trades 10:25-12:00 only (afternoon entries lost)
PICKY = {"strategy.entry_threshold": 0.45, "strategy.min_agreement": 0.70}
WITH_TREND = {"strategy.trend_block": 1.0}
LONG_ONLY = {"risk.allow_short": False}

SETUPS: dict[str, dict] = {
    "now": {},  # the current stock settings (config.stock_config)
    "no_wobble_exit": {"strategy.exit_threshold": 9.0},
    "calm": CALM_EXITS,
    "calm_1.5R": {**CALM_EXITS, "strategy.target_atr": 4.5, "risk.min_reward_risk": 1.4},
    "calm_0.75R": {**CALM_EXITS, "strategy.target_atr": 2.25, "risk.min_reward_risk": 0.7},
    "calm_wider": {**CALM_EXITS, "strategy.stop_swing": 4.0, "strategy.stop_atr": 4.0, "strategy.target_atr": 4.0},
    "calm_morning": {**CALM_EXITS, **MORNING},
    "calm_long": {**CALM_EXITS, **LONG_ONLY},
    "calm_picky": {**CALM_EXITS, **PICKY},
    "calm_trend": {**CALM_EXITS, **WITH_TREND},
    "calm_3pos": {**CALM_EXITS, "risk.max_open_positions": 3},
    "calm_all": {**CALM_EXITS, **MORNING, **PICKY, **WITH_TREND},
    "calm_all_long": {**CALM_EXITS, **MORNING, **PICKY, **WITH_TREND, **LONG_ONLY},
    "calm_all_0.75R": {**CALM_EXITS, **MORNING, **PICKY, **WITH_TREND,
                       "strategy.target_atr": 2.25, "risk.min_reward_risk": 0.7},
    "calm_3pos_picky": {**CALM_EXITS, **PICKY, "risk.max_open_positions": 3},
    "calm_3pos_1.5R": {**CALM_EXITS, "risk.max_open_positions": 3, "strategy.target_atr": 4.5, "risk.min_reward_risk": 1.4},
    "calm_3pos_picky_1.5R": {**CALM_EXITS, **PICKY, "risk.max_open_positions": 3, "strategy.target_atr": 4.5,
                             "risk.min_reward_risk": 1.4},
    "calm_all_3pos": {**CALM_EXITS, **MORNING, **PICKY, **WITH_TREND, "risk.max_open_positions": 3},
    "calm_2pos_picky": {**CALM_EXITS, **PICKY, "risk.max_open_positions": 2},
    "calm_3pos_picky_1trade": {**CALM_EXITS, **PICKY, "risk.max_open_positions": 3, "risk.max_trades_per_day": 1},
    "calm_3pos_picky_2trade": {**CALM_EXITS, **PICKY, "risk.max_open_positions": 3, "risk.max_trades_per_day": 2},
    "picky_3pos_oldexits": {**PICKY, "risk.max_open_positions": 3},
    # Market weather (bond/credit/volatility/yen read from FRED): skip longs on risk-off days,
    # trade half size on shaky days, or both. On top of the current stock settings.
    "weather_block": {"_weather": "block"},
    "weather_shrink": {"_weather": "shrink"},
    "weather_both": {"_weather": "both"},
    # Trade odds ("time machine"): replay the stock's last ~20 days with each trade's own target and
    # stop; skip (or halve) trades whose replayed result is negative after costs.
    "odds_block": {"_odds": "block"},
    "odds_shrink": {"_odds": "shrink"},
    "odds_block_12": {"_odds": "block", "_odds_horizon": 12},
    "odds_block_48": {"_odds": "block", "_odds_horizon": 48},
    "pos5": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.25},
    "pos5_quality": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.25, "_quality": {}},
    "pos5_quality_strict": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.25,
                            "_quality": {"crash": -0.05, "drawdown": 0.08, "min_rank": 0.5}},
    "pos5_quality_longs": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.25, "_quality": {"shorts": False}},
    "pos2_quality": {"_quality": {}},
    "pos5_10": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.10},
    "pos5_15": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.15},
    "pos5_15_quality": {"risk.max_open_positions": 5, "risk.max_position_pct": 0.15, "_quality": {}},
    "pos10_10": {"risk.max_open_positions": 10, "risk.max_position_pct": 0.10},
    "pos15": {"risk.max_open_positions": 15, "risk.max_position_pct": 0.10},
    "pos15_corr": {"risk.max_open_positions": 15, "risk.max_position_pct": 0.10, "_corr": "block"},
    "pos15_corr_half": {"risk.max_open_positions": 15, "risk.max_position_pct": 0.10, "_corr": "shrink"},
    "pos15_corr70": {"risk.max_open_positions": 15, "risk.max_position_pct": 0.10, "_corr": "block", "_corr_limit": 0.70},
}


def _one(args) -> dict:
    name, changes, first, second, weather = args
    changes = dict(changes)
    mode = changes.pop("_weather", None)
    odds_mode = changes.pop("_odds", None)
    horizon = changes.pop("_odds_horizon", 24)
    corr_mode = changes.pop("_corr", None)
    quality = changes.pop("_quality", None)
    corr_limit = changes.pop("_corr_limit", 0.80)
    out = {"setup": name}
    for half, part in (("h1", first), ("h2", second)):
        cfg = nightly.apply(nightly.market_config("stocks"), changes)
        desk = None
        if mode and weather is not None:
            from .orchestrator import Desk
            from .weather import MarketWeather
            desk = Desk(cfg)
            desk.gates.append(MarketWeather(weather, block=mode in ("block", "both"),
                                            shrink=mode in ("shrink", "both")).gate)
        if odds_mode:
            from .odds import TradeOdds
            from .orchestrator import Desk
            desk = desk or Desk(cfg)
            to = TradeOdds(horizon=horizon, mode=odds_mode)
            desk.watchers.append(to.observe)
            desk.gates.append(to.gate)
        if quality is not None:
            from .orchestrator import Desk
            from .quality import QualityRater
            desk = desk or Desk(cfg)
            qr = QualityRater(**quality)
            desk.watchers.append(qr.observe)
            desk.gates.append(qr.gate)
        if corr_mode:
            from .correlation import CorrelationShield
            from .orchestrator import Desk
            desk = desk or Desk(cfg)
            sh = CorrelationShield(desk, limit=corr_limit, mode=corr_mode)
            desk.watchers.append(sh.observe)
            desk.gates.append(sh.gate)
        r = nightly.run_backtest(part, cfg, desk=desk)
        m = r.metrics
        if odds_mode:
            out[half + "_skipped"] = sum(v for k, v in r.rejections.items() if k.startswith("trade odds"))
        if quality is not None:
            out[half + "_skipped"] = r.rejections.get("quality", 0)
        if corr_mode:
            out[half + "_skipped"] = r.rejections.get("correlated", 0)
        if mode:
            out[half + "_skipped"] = sum(v for k, v in r.rejections.items() if k.startswith("market weather"))
        out[half] = {"trades": m["trades"], "win": m.get("win_rate_pct"), "pf": m.get("profit_factor"),
                     "ret": m["total_return_pct"], "dd": m["max_drawdown_pct"]}
    return out


def run(names: list[str] | None = None, data: dict | None = None, workers: int = 5) -> list[dict]:
    if data is None:
        data = pd.read_pickle(nightly.LAB_DIR / "bars_stocks.pkl")
    first, second, a, mid, b = nightly.halves(data)
    names = list(names or SETUPS)
    weather = None
    if any("_weather" in SETUPS[n] for n in names):
        from .weather import load_all, weather_table
        weather = weather_table(load_all())
        days = weather[weather.index >= pd.Timestamp(a)]
        print("market weather over the test:", days.state.value_counts().to_dict())
    todo = [(n, SETUPS[n], first, second, weather) for n in names]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        rows = list(ex.map(_one, todo))
    print(f"first half {a} to {mid}, second half {mid} to {b}")
    print(f"{'setup':16} | {'trades':>6} {'win%':>5} {'PF':>5} {'ret%':>6} | {'trades':>6} {'win%':>5} {'PF':>5} {'ret%':>6}")
    for r in rows:
        h1, h2 = r["h1"], r["h2"]
        f = lambda h: f"{h['trades']:>6} {h['win'] or 0:>5.1f} {h['pf'] or 0:>5.2f} {h['ret']:>6.2f}"
        print(f"{r['setup']:16} | {f(h1)} | {f(h2)}")
    (nightly.LAB_DIR / "tuning.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return rows


if __name__ == "__main__":
    run(sys.argv[1:] or None)
