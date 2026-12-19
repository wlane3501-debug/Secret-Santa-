"""The methods the Proving Ground pits against each other, and the account rules for small amounts.

Every method is a complete trading recipe: which analysts the desk listens to,
how much it risks, how it sizes, and where it puts stops. They all share the
same honest account model: a commission-free broker, fractional shares, and a
cash account (under the $2,000 margin minimum): long only, settled cash only.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from ..agents.analysts import (BreakoutAnalyst, MeanReversionAnalyst, MomentumAnalyst, OrderFlowAnalyst,
                               TrendAnalyst, default_analysts)
from ..config import TraderConfig, commission_free_costs

AMOUNTS = [100, 250, 500, 750, 1000]
MARGIN_MINIMUM = 2000  # FINRA's minimum equity for a margin account


@dataclass
class Method:
    id: str
    name: str
    hero: str  # who on the team champions this style
    blurb: str
    analysts: list[str] | None = None  # None = all five
    overrides: dict = field(default_factory=dict)  # "section.field": value
    baseline: str | None = None  # "buy_hold" or "cash": not a desk


ANALYST_CLASSES = {
    "trend": TrendAnalyst, "mean_reversion": MeanReversionAnalyst, "breakout": BreakoutAnalyst,
    "momentum": MomentumAnalyst, "order_flow": OrderFlowAnalyst,
}

METHODS: list[Method] = [
    Method("team", "Full hero team", "Commander Aegis",
           "All five analysts vote; the strategist learns who to trust. 1% risk per trade."),
    Method("cautious", "Cautious team", "Bulwark",
           "Only acts on strong, broad agreement and risks half as much.",
           overrides={"risk.risk_per_trade": 0.005, "strategy.entry_threshold": 0.45, "strategy.min_agreement": 0.7}),
    Method("aggressive", "Aggressive team", "Blur",
           "Acts on weaker signals, risks 2% per trade, allows bigger positions.",
           overrides={"risk.risk_per_trade": 0.02, "risk.max_position_pct": 0.5, "strategy.entry_threshold": 0.3}),
    Method("all_in", "One big bet", "Skybreaker",
           "One position at a time using almost all the cash, 3% risk to the stop.",
           overrides={"risk.risk_per_trade": 0.03, "risk.max_position_pct": 0.95, "risk.max_open_positions": 1}),
    Method("spread", "Spread out", "Pulse",
           "Up to four small positions at once so no single trade matters much.",
           overrides={"risk.risk_per_trade": 0.0075, "risk.max_position_pct": 0.25, "risk.max_open_positions": 4}),
    Method("wide", "Wide stops, big targets", "Titan Forge",
           "Gives trades room: 2.5 ATR stop, 5 ATR target.",
           overrides={"strategy.stop_atr": 2.5, "strategy.target_atr": 5.0, "strategy.trail_atr": 3.0}),
    Method("tight", "Tight scalps", "Longshot",
           "Quick in and out: 1 ATR stop, 2 ATR target.",
           overrides={"strategy.stop_atr": 1.0, "strategy.target_atr": 2.0, "strategy.trail_atr": 1.5}),
    Method("fixed", "No learning", "Mirror Sage",
           "The full team with learning switched off: every analyst always counts the same.",
           overrides={"strategy.learning_rate": 0.0}),
    Method("arbiter", "Proven edge only", "The Arbiter",
           "Paper-trades until 30 trades show a real edge, and only then uses the money.",
           overrides={"monitor.enabled": True}),
    Method("trend", "Trend only", "Titan Forge", "Rides established trends alone.", analysts=["trend"]),
    Method("mean_reversion", "Mean reversion only", "Mirror Sage", "Fades stretched moves back to VWAP.",
           analysts=["mean_reversion"]),
    Method("breakout", "Breakouts only", "Skybreaker", "Buys breaks of the opening range on volume.",
           analysts=["breakout"]),
    Method("momentum", "Momentum only", "Blur", "Chases short-term momentum.", analysts=["momentum"]),
    Method("order_flow", "Order flow only", "Pulse", "Follows buying and selling pressure.", analysts=["order_flow"]),
    Method("buy_hold", "Buy and hold (benchmark)", "-", "Buys on day one and holds. Every method must beat this.",
           baseline="buy_hold"),
    Method("cash", "Do nothing (benchmark)", "-", "Keeps the cash. Losing to this means the method burns money.",
           baseline="cash"),
]
BY_ID = {m.id: m for m in METHODS}


def account_config(amount: float) -> TraderConfig:
    """The account a real person with `amount` dollars would actually have."""
    cfg = TraderConfig()
    cfg.costs = commission_free_costs()
    r = cfg.risk
    r.starting_equity = float(amount)
    r.fractional = True
    r.cash_account = amount < MARGIN_MINIMUM
    r.risk_per_trade = 0.01
    r.max_position_pct = 0.35
    r.max_open_positions = 3
    cfg.monitor.enabled = False  # the tournament is the judge; "arbiter" turns it back on
    return cfg


def build(method: Method, amount: float) -> tuple[TraderConfig, list]:
    cfg = copy.deepcopy(account_config(amount))
    for key, value in method.overrides.items():
        section, name = key.split(".")
        setattr(getattr(cfg, section), name, value)
    analysts = ([ANALYST_CLASSES[a]() for a in method.analysts] if method.analysts else default_analysts())
    return cfg, analysts
