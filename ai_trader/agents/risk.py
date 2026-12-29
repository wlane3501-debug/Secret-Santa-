"""Tier 3: the risk manager.

Has veto power over every proposal. It sizes positions so a stop-out costs a
fixed slice of equity, refuses trades whose expected profit doesn't clear their
costs by a wide margin, and runs the circuit breakers (daily loss limit and a
max-drawdown kill switch). Nothing reaches execution without passing here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

from ..config import CostConfig, RiskConfig, StrategyConfig
from ..portfolio import Portfolio
from .base import Order, TradeProposal


def commission(qty: float, c: CostConfig) -> float:
    return max(c.min_commission, abs(qty) * c.commission_per_share) if qty else 0.0


def round_qty(qty: float, fractional: bool) -> float:
    """Whole shares, or fractional shares floored to 1/10,000th."""
    if qty <= 0:
        return 0
    return math.floor(qty * 1e4) / 1e4 if fractional else int(qty)


@dataclass
class RiskDecision:
    approved: bool
    reason: str
    order: Order | None = None


class RiskManager:
    def __init__(self, risk: RiskConfig, strat: StrategyConfig, costs: CostConfig):
        self.cfg = risk
        self.strat = strat
        self.costs = costs
        self.peak_equity = risk.starting_equity
        self.day_start_equity = risk.starting_equity
        self.current_day: pd.Timestamp | None = None
        self.trades_today: dict[str, int] = {}
        self.lost_today: dict[str, int] = {}
        self.halted_for_day = False
        self.killed = False
        self.kill_reason = ""
        self.loss_streak = 0
        self.rejections: dict[str, int] = {}
        self.research_flags: dict[str, str] = {}  # symbol -> none | elevated | avoid (from Gemini)
        self.elevated_multiplier = 0.5
        self.settled_cash = risk.starting_equity  # cash accounts: spendable today
        self.bought_today = 0.0

    # -- state updates ----------------------------------------------------
    def on_new_day(self, day: pd.Timestamp, equity: float) -> None:
        self.current_day = day
        self.day_start_equity = equity
        self.trades_today = {}
        self.lost_today: dict[str, int] = {}  # symbol -> direction of a losing trade today
        self.halted_for_day = False
        # Positions are flat overnight and T+1 settlement has passed, so the whole
        # account is settled at the start of each session.
        self.settled_cash = equity
        self.bought_today = 0.0

    def on_mark(self, equity: float) -> None:
        self.peak_equity = max(self.peak_equity, equity)
        dd = 1 - equity / self.peak_equity
        if dd >= self.cfg.max_drawdown and not self.killed:
            self.killed = True
            self.kill_reason = f"max drawdown {dd:.1%} breached"
        if equity <= self.day_start_equity * (1 - self.cfg.daily_loss_limit):
            self.halted_for_day = True

    def on_trade_closed(self, net_pnl: float, symbol: str | None = None, direction: int = 0) -> None:
        self.loss_streak = self.loss_streak + 1 if net_pnl < 0 else 0
        if net_pnl < 0 and symbol:
            self.lost_today[symbol] = direction

    @property
    def can_trade(self) -> bool:
        return not (self.killed or self.halted_for_day)

    # -- the gate ---------------------------------------------------------
    def _reject(self, reason: str) -> RiskDecision:
        self.rejections[reason] = self.rejections.get(reason, 0) + 1
        return RiskDecision(False, reason)

    def review(self, p: TradeProposal, row: pd.Series, pf: Portfolio, size_multiplier: float = 1.0,
               pending: dict | None = None) -> RiskDecision:
        """`pending`: entry orders already approved but not yet filled (they fill at the next bar's
        open). They count toward the position limit and the exposure limit, or several stocks
        signalling on the same bar would all be approved at once."""
        c, s = self.cfg, self.strat
        waiting = [o for k, o in (pending or {}).items() if k != p.symbol]
        waiting_notional = sum(abs(o.qty) * (o.proposal.entry_ref if getattr(o, "proposal", None) else 0.0)
                               for o in waiting)
        if self.killed:
            return self._reject("kill switch active")
        if self.halted_for_day:
            return self._reject("daily loss limit hit")
        if pf.get(p.symbol) is not None:
            return self._reject("already in position")
        if p.direction < 0 and (not c.allow_short or c.cash_account):
            return self._reject("cash account: no shorting" if c.cash_account else "shorting disabled")
        bar, n = int(row.bar_of_day), int(row.bars_in_day)
        if bar < s.no_entry_first_bars or bar >= n - s.no_entry_last_bars:
            return self._reject("outside entry window")
        if s.no_flip_after_loss and self.lost_today.get(p.symbol, 0) == -p.direction:
            return self._reject("no flipping sides after a loss today")
        dz = getattr(row, "day_z", float("nan"))
        if s.trend_block and dz == dz and p.direction * dz < -s.trend_block:
            return self._reject("against the day's trend")
        if self.trades_today.get(p.symbol, 0) >= c.max_trades_per_day:
            return self._reject("max trades per day")
        if len(pf.all_positions()) + len(waiting) >= c.max_open_positions:
            return self._reject("max open positions")
        if not math.isnan(row.vol_ratio) and row.vol_ratio > c.max_vol_ratio:
            return self._reject("volatility too extreme")
        flag = self.research_flags.get(p.symbol, "none")
        if flag == "avoid":
            return self._reject("research: event risk today")
        if p.reward_risk < c.min_reward_risk:
            return self._reject("reward:risk too low")
        rps = p.risk_per_share
        if rps <= 0:
            return self._reject("invalid stop")

        equity = pf.equity()
        risk_dollars = equity * c.risk_per_trade * (0.5 + 0.5 * p.conviction) * size_multiplier
        if self.loss_streak >= c.losing_streak_for_cooldown:
            risk_dollars *= 0.5
        fr = c.fractional
        qty = risk_dollars / rps
        qty = min(qty, equity * c.max_position_pct / p.entry_ref)
        headroom = equity * c.max_gross_exposure - pf.gross_exposure() - waiting_notional
        if c.cash_account:  # only settled cash can buy; today's sale proceeds are not settled yet
            headroom = min(headroom, self.settled_cash - self.bought_today)
        qty = min(qty, max(0.0, headroom) / p.entry_ref)
        if flag == "elevated":  # applied after every cap so it always bites
            qty *= self.elevated_multiplier
        qty = round_qty(qty, fr)
        if qty <= 0:
            return self._reject("size rounds to zero")
        if fr and qty * p.entry_ref < c.min_order_notional:
            return self._reject("order below broker minimum")

        # Cost hurdle: the trade must be able to pay for itself several times over.
        slip = p.entry_ref * self.costs.slippage_bps / 1e4
        round_trip = 2 * commission(qty, self.costs) + 2 * slip * qty
        expected_at_target = abs(p.target - p.entry_ref) * qty
        if expected_at_target < c.cost_hurdle * round_trip:
            return self._reject("edge does not clear costs")

        self.trades_today[p.symbol] = self.trades_today.get(p.symbol, 0) + 1
        if p.direction > 0:
            self.bought_today += qty * p.entry_ref * (1 + self.costs.slippage_bps / 1e4)
        order = Order(p.symbol, p.direction * qty, p.stop, p.target,
                      f"{p.regime} consensus, conviction {p.conviction:.2f}", p)
        return RiskDecision(True, "approved", order)
