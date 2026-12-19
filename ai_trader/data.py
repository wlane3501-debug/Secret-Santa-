"""Market data: CSV loading and a regime-switching synthetic market for testing.

All frames use a DatetimeIndex and lower-case columns: open, high, low, close, volume.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

REQUIRED = ["open", "high", "low", "close", "volume"]


def load_csv(path: str) -> pd.DataFrame:
    """Load intraday OHLCV bars. Needs a timestamp column (or index) plus OHLCV."""
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    ts_col = next((c for c in ("timestamp", "datetime", "date", "time", "t") if c in df.columns), None)
    if ts_col is None:
        raise ValueError(f"{path}: no timestamp column found")
    df.index = pd.to_datetime(df.pop(ts_col))
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"{path}: missing columns {missing}")
    return validate(df[REQUIRED].sort_index())


def validate(df: pd.DataFrame) -> pd.DataFrame:
    df = df[~df.index.duplicated(keep="first")].dropna()
    if (df[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("non-positive prices in data")
    return df.astype(float)


def synthetic_market(
    days: int = 60,
    bars_per_day: int = 78,
    start_price: float = 100.0,
    seed: int | None = 0,
    start: str = "2026-01-05",
    trend_strength: float = 1.0,
    drift_bias: float = 0.0,
    vol_mult: float = 1.0,
) -> pd.DataFrame:
    """A regime-switching intraday market.

    Each day is drawn from one of five regimes (trend up, trend down,
    mean-reverting range, high-volatility chop, pure noise) with Markov persistence. It is a
    test harness, not a model of any real asset: profits here prove the plumbing
    works, never that a strategy makes money on real markets.

    trend_strength scales the intraday drift: 1.0 is a weak, realistic edge;
    0 is a market with no trend at all; 4+ is an unrealistically easy market.
    drift_bias adds a constant per-bar drift (a bull or bear backdrop) and
    vol_mult scales all volatility (a crash is a falling, wilder market).
    """
    rng = np.random.default_rng(seed)
    regimes = ["trend_up", "trend_down", "range", "volatile", "noise"]
    trans = np.array(
        [
            [0.40, 0.08, 0.17, 0.10, 0.25],
            [0.08, 0.40, 0.17, 0.10, 0.25],
            [0.15, 0.15, 0.35, 0.10, 0.25],
            [0.15, 0.15, 0.20, 0.25, 0.25],
            [0.15, 0.15, 0.20, 0.10, 0.40],
        ]
    )
    sessions = pd.bdate_range(start, periods=days)
    u = np.linspace(-1, 1, bars_per_day)
    vol_curve = 0.6 + 0.9 * u**2  # U-shaped intraday activity

    price = start_price
    state = rng.integers(0, len(regimes))
    rows, index = [], []
    for day in sessions:
        state = rng.choice(len(regimes), p=trans[state])
        regime = regimes[state]
        base_sigma = (0.0012 if regime != "volatile" else 0.0026) * vol_mult
        # Signal-to-noise per bar ~0.07 in trends: weak, like real markets.
        drift = trend_strength * {"trend_up": 0.00008, "trend_down": -0.00008}.get(regime, 0.0)
        anchor = price * np.exp(rng.normal(0, 0.004))  # overnight gap
        price = anchor
        for b in range(bars_per_day):
            sigma = base_sigma * vol_curve[b]
            shock = rng.standard_t(5) * sigma / np.sqrt(5 / 3)
            pull = -0.03 * np.log(price / anchor) if regime == "range" else 0.0
            ret = drift + drift_bias + pull + shock
            open_ = price
            close = price * np.exp(ret)
            wick = abs(rng.normal(0, sigma * 0.6))
            high = max(open_, close) * (1 + wick)
            low = min(open_, close) * (1 - abs(rng.normal(0, sigma * 0.6)))
            volume = rng.lognormal(np.log(50_000 * vol_curve[b] * (1 + 40 * abs(ret))), 0.3)
            ts = day + pd.Timedelta(hours=9, minutes=30) + pd.Timedelta(minutes=5 * b)
            rows.append((open_, high, low, close, volume))
            index.append(ts)
            price = close
    return pd.DataFrame(rows, index=pd.DatetimeIndex(index), columns=REQUIRED)
