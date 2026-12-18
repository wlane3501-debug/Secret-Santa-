"""Tier 1: specialist analyst agents.

Each analyst looks at the market through one lens and emits a Signal. None of
them is expected to be right on its own; the strategist learns, online, which
ones are earning their keep in the current market and weights them accordingly.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .base import Signal


def _ok(*vals: float) -> bool:
    return all(v is not None and not (isinstance(v, float) and math.isnan(v)) for v in vals)


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return float(max(lo, min(hi, x)))


class TrendAnalyst:
    """EMA stack alignment, gated by ADX trend strength."""

    name = "trend"

    def analyze(self, r: pd.Series) -> Signal:
        if not _ok(r.ema_fast, r.ema_slow, r.ema_trend, r.adx, r.atr) or r.atr <= 0:
            return Signal(self.name, 0, 0)
        spread = (r.ema_fast - r.ema_slow) / r.atr
        aligned = np.sign(r.ema_fast - r.ema_slow) == np.sign(r.close - r.ema_trend)
        if not aligned:
            return Signal(self.name, 0, 0.1, "EMA stack not aligned")
        strength = _clip((r.adx - 15) / 25, 0, 1)
        return Signal(self.name, float(np.sign(spread)), strength * _clip(abs(spread), 0, 1),
                      f"EMA spread {spread:+.2f} ATR, ADX {r.adx:.0f}")


class MeanReversionAnalyst:
    """Fades stretched moves away from VWAP when RSI confirms exhaustion."""

    name = "mean_reversion"

    def analyze(self, r: pd.Series) -> Signal:
        if not _ok(r.vwap_dev, r.rsi, r.bb_pos):
            return Signal(self.name, 0, 0)
        stretch = r.vwap_dev
        if abs(stretch) < 1.0:
            return Signal(self.name, 0, 0.1, "near VWAP")
        exhausted = (stretch > 0 and r.rsi > 65) or (stretch < 0 and r.rsi < 35)
        conf = _clip((abs(stretch) - 1.0) / 2.0, 0, 1) * (1.0 if exhausted else 0.4)
        return Signal(self.name, -float(np.sign(stretch)), conf,
                      f"{stretch:+.2f} ATR from VWAP, RSI {r.rsi:.0f}")


class BreakoutAnalyst:
    """Opening-range breakout, confirmed by relative volume."""

    name = "breakout"

    def analyze(self, r: pd.Series) -> Signal:
        if not _ok(r.or_high, r.or_low, r.rel_volume, r.atr) or r.atr <= 0:
            return Signal(self.name, 0, 0)
        if r.close > r.or_high:
            d, dist = 1.0, (r.close - r.or_high) / r.atr
        elif r.close < r.or_low:
            d, dist = -1.0, (r.or_low - r.close) / r.atr
        else:
            return Signal(self.name, 0, 0.1, "inside opening range")
        vol_conf = _clip((r.rel_volume - 0.8) / 1.2, 0, 1)
        fresh = _clip(1.0 - dist / 3.0, 0, 1)  # extended breakouts are late
        return Signal(self.name, d, vol_conf * fresh, f"OR break {d:+.0f}, rel vol {r.rel_volume:.1f}")


class MomentumAnalyst:
    """Volatility-normalized rate of change."""

    name = "momentum"

    def analyze(self, r: pd.Series) -> Signal:
        if not _ok(r.roc):
            return Signal(self.name, 0, 0)
        return Signal(self.name, float(np.sign(r.roc)), _clip(abs(r.roc) / 2.5, 0, 1),
                      f"vol-adjusted ROC {r.roc:+.2f}")


class OrderFlowAnalyst:
    """Volume-signed flow imbalance (buying vs selling pressure)."""

    name = "order_flow"

    def analyze(self, r: pd.Series) -> Signal:
        if not _ok(r.flow):
            return Signal(self.name, 0, 0)
        if abs(r.flow) < 0.2:
            return Signal(self.name, 0, 0.1, "balanced flow")
        return Signal(self.name, float(np.sign(r.flow)), _clip((abs(r.flow) - 0.2) / 0.5, 0, 1),
                      f"flow imbalance {r.flow:+.2f}")


def default_analysts() -> list:
    return [TrendAnalyst(), MeanReversionAnalyst(), BreakoutAnalyst(), MomentumAnalyst(), OrderFlowAnalyst()]


class RegimeAnalyst:
    """Classifies the market state; the strategist uses it to set priors."""

    name = "regime"

    def classify(self, r: pd.Series) -> str:
        vr = r.vol_ratio if _ok(r.vol_ratio) else 1.0
        adx = r.adx if _ok(r.adx) else 0.0
        if vr > 1.8:
            return "volatile"
        if adx >= 25:
            return "trending"
        if adx <= 18:
            return "ranging"
        return "mixed"


# How much each analyst's opinion counts in each regime, before learning.
REGIME_PRIORS: dict[str, dict[str, float]] = {
    "trending": {"trend": 1.6, "breakout": 1.3, "momentum": 1.3, "order_flow": 1.0, "mean_reversion": 0.3},
    "ranging": {"trend": 0.4, "breakout": 0.6, "momentum": 0.6, "order_flow": 1.0, "mean_reversion": 1.7},
    "volatile": {"trend": 0.7, "breakout": 0.7, "momentum": 0.7, "order_flow": 0.8, "mean_reversion": 0.7},
    "mixed": {"trend": 1.0, "breakout": 1.0, "momentum": 1.0, "order_flow": 1.0, "mean_reversion": 1.0},
}
