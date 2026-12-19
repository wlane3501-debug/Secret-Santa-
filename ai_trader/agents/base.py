"""Shared message types passed between agent tiers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import pandas as pd


@dataclass(frozen=True)
class Signal:
    """Tier-1 output: one analyst's view on one symbol at one bar."""

    agent: str
    direction: float  # -1 (short) .. +1 (long)
    confidence: float  # 0 .. 1
    rationale: str = ""

    @property
    def score(self) -> float:
        return self.direction * self.confidence


@dataclass
class TradeProposal:
    """Tier-2 output: the strategist's synthesized trade idea."""

    symbol: str
    direction: int  # +1 long, -1 short
    conviction: float  # 0 .. 1
    entry_ref: float  # reference price (last close)
    stop: float
    target: float
    regime: str
    signals: list[Signal] = field(default_factory=list)

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry_ref - self.stop)

    @property
    def reward_risk(self) -> float:
        r = self.risk_per_share
        return abs(self.target - self.entry_ref) / r if r > 0 else 0.0


@dataclass
class Order:
    """Tier-3 output: a sized, risk-approved order handed to execution."""

    symbol: str
    qty: float  # signed: + buy, - sell (fractional allowed)
    stop: float
    target: float
    reason: str
    proposal: TradeProposal | None = None


class Analyst(Protocol):
    name: str

    def analyze(self, row: pd.Series) -> Signal: ...
