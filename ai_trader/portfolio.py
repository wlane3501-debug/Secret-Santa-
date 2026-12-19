"""Portfolio accounting: cash, positions, realized trades, cost tracking.

Two books are kept:
* live   - real capital; affects cash, equity and costs.
* shadow - paper trades the desk takes while the Performance Monitor has pulled
  it off live risk. They are simulated identically (same fills, same costs) so
  the desk can keep measuring its edge without paying for it.

Slippage is baked into fill prices (so it is inside gross P&L); commissions are
booked separately as Trade.costs.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass
class Position:
    symbol: str
    qty: float  # signed (fractional allowed)
    entry_price: float
    stop: float
    target: float
    initial_risk: float  # per share, at entry
    entry_time: pd.Timestamp
    entry_commission: float
    best_price: float  # most favourable price seen, for trailing stops
    agents: dict[str, float] = field(default_factory=dict)
    shadow: bool = False

    @property
    def direction(self) -> int:
        return 1 if self.qty > 0 else -1


@dataclass
class Trade:
    symbol: str
    direction: int
    qty: float
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_price: float
    exit_price: float
    gross_pnl: float  # after slippage, before commission
    costs: float  # commissions, both sides
    exit_reason: str
    r_multiple: float  # net P&L (after ALL costs) / dollars risked at entry
    agents: dict[str, float] = field(default_factory=dict)
    shadow: bool = False

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.costs


class Portfolio:
    def __init__(self, cash: float):
        self.cash = cash
        self.positions: dict[str, Position] = {}  # live
        self.shadow_positions: dict[str, Position] = {}
        self.trades: list[Trade] = []  # live
        self.shadow_trades: list[Trade] = []
        self.marks: dict[str, float] = {}
        self.total_commission = 0.0
        self.total_slippage = 0.0
        self.llm_spend = 0.0

    def get(self, symbol: str) -> Position | None:
        return self.positions.get(symbol) or self.shadow_positions.get(symbol)

    def all_positions(self) -> dict[str, Position]:
        return {**self.shadow_positions, **self.positions}

    def equity(self) -> float:
        return self.cash + sum(p.qty * self.marks.get(s, p.entry_price) for s, p in self.positions.items())

    def gross_exposure(self) -> float:
        return sum(abs(p.qty) * self.marks.get(s, p.entry_price) for s, p in self.positions.items())

    def open(self, pos: Position, fill_price: float, commission: float, slippage_cost: float) -> None:
        self.marks[pos.symbol] = fill_price
        if pos.shadow:
            self.shadow_positions[pos.symbol] = pos
            return
        self.cash -= pos.qty * fill_price + commission
        self.total_commission += commission
        self.total_slippage += slippage_cost
        self.positions[pos.symbol] = pos

    def close(self, symbol: str, fill_price: float, commission: float, slippage_cost: float,
              when: pd.Timestamp, reason: str) -> Trade:
        shadow = symbol in self.shadow_positions
        p = (self.shadow_positions if shadow else self.positions).pop(symbol)
        if not shadow:
            self.cash += p.qty * fill_price - commission
            self.total_commission += commission
            self.total_slippage += slippage_cost
        gross = p.qty * (fill_price - p.entry_price)
        costs = p.entry_commission + commission
        risked = p.initial_risk * abs(p.qty)
        t = Trade(
            symbol=symbol, direction=p.direction, qty=abs(p.qty),
            entry_time=p.entry_time, exit_time=when,
            entry_price=p.entry_price, exit_price=fill_price,
            gross_pnl=gross, costs=costs, exit_reason=reason,
            r_multiple=(gross - costs) / risked if risked else 0.0,
            agents=p.agents, shadow=shadow,
        )
        (self.shadow_trades if shadow else self.trades).append(t)
        return t
