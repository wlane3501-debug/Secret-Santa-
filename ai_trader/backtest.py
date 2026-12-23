"""Event-driven backtesting, performance metrics, and walk-forward validation."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import TraderConfig
from .features import compute_features
from .orchestrator import Desk


@dataclass
class Result:
    metrics: dict
    equity: pd.Series
    trades: pd.DataFrame
    journal: list[dict]
    agent_skill: dict
    rejections: dict = field(default_factory=dict)


def run_backtest(data: dict[str, pd.DataFrame], cfg: TraderConfig | None = None, desk: Desk | None = None) -> Result:
    cfg = cfg or TraderConfig()
    desk = desk or Desk(cfg)
    feats = {s: compute_features(df, cfg.strategy.opening_range_bars, crypto=cfg.crypto) for s, df in data.items()}
    timeline = sorted(set().union(*(f.index for f in feats.values())))
    rows = {s: f.to_dict("index") for s, f in feats.items()}
    for ts in timeline:
        for s in feats:
            r = rows[s].get(ts)
            if r is not None:
                desk.on_bar(s, pd.Series(r, name=ts))
        desk.mark_equity(ts)

    eq = pd.Series(dict(desk.equity_curve), name="equity")
    trades = pd.DataFrame([{**t.__dict__, "net_pnl": t.net_pnl} for t in desk.portfolio.trades])
    m = compute_metrics(eq, trades, desk, data)
    return Result(m, eq, trades, desk.journal, desk.strategist.skill_report(), dict(desk.risk.rejections))


def compute_metrics(eq: pd.Series, trades: pd.DataFrame, desk: Desk, data: dict[str, pd.DataFrame]) -> dict:
    start = desk.cfg.risk.starting_equity
    pf = desk.portfolio
    end = float(eq.iloc[-1]) if len(eq) else start
    net_after_llm = end - start - pf.llm_spend
    daily = eq.groupby(eq.index.normalize()).last()
    daily_ret = daily.pct_change().dropna()
    if len(daily):
        daily_ret = pd.concat([pd.Series([daily.iloc[0] / start - 1], index=[daily.index[0]]), daily_ret])
    sd = daily_ret.std()
    downside = daily_ret[daily_ret < 0].std()
    peak = eq.cummax()
    max_dd = float((1 - eq / peak).max()) if len(eq) else 0.0

    friction = pf.total_commission + pf.total_slippage + pf.llm_spend
    m = {
        "start_equity": start,
        "end_equity": round(end, 2),
        "net_profit": round(net_after_llm, 2),
        "total_return_pct": round(100 * net_after_llm / start, 3),
        "trading_days": int(len(daily)),
        "sharpe": round(float(daily_ret.mean() / sd * math.sqrt(252)), 2) if sd and sd > 0 else 0.0,
        "sortino": round(float(daily_ret.mean() / downside * math.sqrt(252)), 2) if downside and downside > 0 else 0.0,
        "max_drawdown_pct": round(100 * max_dd, 3),
        "commissions": round(pf.total_commission, 2),
        "slippage": round(pf.total_slippage, 2),
        "llm_spend": round(pf.llm_spend, 4),
        "total_costs": round(friction, 2),
        # "Return on money spent": net profit per $1 paid in all frictions.
        "profit_per_dollar_of_costs": round(net_after_llm / friction, 2) if friction > 0 else 0.0,
        "kill_switch": desk.risk.kill_reason or "not triggered",
        "llm_calls": desk.reviewer.calls,
        "llm_vetoes": desk.reviewer.vetoes,
        "shadow_trades": len(pf.shadow_trades),
        "shadow_net_pnl": round(sum(t.net_pnl for t in pf.shadow_trades), 2),
        "monitor_switches": len(desk.monitor.switches),
        "desk_live_at_end": desk.monitor.live,
    }
    if len(trades):
        wins = trades[trades.net_pnl > 0]
        losses = trades[trades.net_pnl <= 0]
        gross_loss = -losses.net_pnl.sum()
        m.update({
            "trades": int(len(trades)),
            "win_rate_pct": round(100 * len(wins) / len(trades), 1),
            "profit_factor": round(float(wins.net_pnl.sum() / gross_loss), 2) if gross_loss > 0 else float("inf"),
            "avg_win": round(float(wins.net_pnl.mean()), 2) if len(wins) else 0.0,
            "avg_loss": round(float(losses.net_pnl.mean()), 2) if len(losses) else 0.0,
            "expectancy_per_trade": round(float(trades.net_pnl.mean()), 2),
            "avg_r_multiple": round(float(trades.r_multiple.mean()), 3),
            "exit_reasons": trades.exit_reason.value_counts().to_dict(),
        })
    else:
        m["trades"] = 0
    # Benchmark: equal-weight buy & hold over the same period, no costs.
    bh = [df["close"].iloc[-1] / df["open"].iloc[0] - 1 for df in data.values() if len(df)]
    m["buy_and_hold_return_pct"] = round(100 * float(np.mean(bh)), 3) if bh else 0.0
    return m


def walk_forward(data: dict[str, pd.DataFrame], cfg: TraderConfig | None = None, folds: int = 4) -> pd.DataFrame:
    """Run independent backtests on consecutive slices of time.

    The desk has no fitted parameters, so this is a consistency test: a real
    edge should show up in most slices, not just one lucky stretch. Each fold
    starts with a fresh desk (no learned weights carried over).
    """
    cfg = cfg or TraderConfig()
    days = sorted(set().union(*(df.index.normalize().unique() for df in data.values())))
    chunks = np.array_split(np.array(days), folds)
    out = []
    for i, chunk in enumerate(chunks):
        if len(chunk) == 0:
            continue
        lo, hi = chunk[0], chunk[-1] + pd.Timedelta(days=1)
        part = {s: df[(df.index >= lo) & (df.index < hi)] for s, df in data.items()}
        part = {s: df for s, df in part.items() if len(df)}
        r = run_backtest(part, cfg)
        mm = r.metrics
        out.append({
            "fold": i + 1, "from": str(lo.date()), "to": str(chunk[-1].date()),
            "return_pct": mm["total_return_pct"], "sharpe": mm["sharpe"],
            "max_dd_pct": mm["max_drawdown_pct"], "trades": mm["trades"],
            "profit_factor": mm.get("profit_factor", 0.0),
            "profit_per_dollar_of_costs": mm["profit_per_dollar_of_costs"],
            "shadow_trades": mm["shadow_trades"], "shadow_pnl": mm["shadow_net_pnl"],
            "buy_and_hold_pct": mm["buy_and_hold_return_pct"],
        })
    return pd.DataFrame(out)
