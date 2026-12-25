"""Causal feature engineering.

Every column at row i uses only data from rows <= i, so agents reading row i
never see the future. tests/test_no_lookahead.py enforces this.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    atr = _atr(df, n)
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / atr
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean().fillna(0)


SESSION_OPEN = pd.Timedelta(hours=9, minutes=30)
BAR = pd.Timedelta(minutes=5)
BARS_PER_DAY = 78  # 5-minute bars in a regular 9:30-16:00 US session
CRYPTO_BARS_PER_DAY = 288  # crypto: a whole UTC day of 5-minute bars


def compute_features(df: pd.DataFrame, opening_range_bars: int = 6, open_session: bool = False,
                     crypto: bool = False, session_bars: int | None = None) -> pd.DataFrame:
    """Per-bar features. `open_session=True` (live trading) means the newest session may
    still be in progress: its position in the day and its length come from the clock and
    the regular schedule, not from how many bars have arrived so far. Live, the 15:50 bar
    counts as the day's last, so the flat-by-close exit goes out while the market is open.
    `crypto=True`: the index is UTC and each day runs 00:00-24:00 with 288 bars; the market
    never closes, so the 23:55 bar is the last one and its exit goes out at midnight.
    `session_bars`: today's length in 5-minute bars when it isn't a full day (a 1 PM early
    close is 42), so the desk is flat before an early close too."""
    f = df.copy()
    session = f.index.normalize()
    f["session"] = session
    f["bar_of_day"] = f.groupby(session).cumcount()
    f["bars_in_day"] = f.groupby(session)["close"].transform("size")  # known schedule, not price data
    if crypto and len(f):
        # The schedule is the clock: a bar's place in the day doesn't depend on gaps in trading.
        f["bar_of_day"] = ((f.index - session) // BAR).astype(int)
        f["bars_in_day"] = CRYPTO_BARS_PER_DAY
    elif open_session and len(f):
        today = session == session[-1]
        by_clock = ((f.index[today] - session[today] - SESSION_OPEN) // BAR).astype(int)
        f.loc[today, "bar_of_day"] = np.maximum(by_clock, 0)
        # Live, the last bar we can act on is 15:50: the 15:55 bar only closes at 16:00, when the
        # market is shut, so end-of-day exits decided then would sit until the next morning.
        f.loc[today, "bars_in_day"] = max((session_bars or BARS_PER_DAY) - 1, int(f.loc[today, "bar_of_day"].max()) + 1)
    close = f["close"]
    f["ret1"] = close.pct_change().fillna(0)

    f["ema_fast"] = close.ewm(span=9, adjust=False).mean()
    f["ema_slow"] = close.ewm(span=21, adjust=False).mean()
    f["ema_trend"] = close.ewm(span=50, adjust=False).mean()
    f["rsi"] = _rsi(close)
    f["atr"] = _atr(f)
    f["adx"] = _adx(f)

    tp = (f["high"] + f["low"] + f["close"]) / 3
    f["vwap"] = (tp * f["volume"]).groupby(session).cumsum() / f["volume"].groupby(session).cumsum()
    f["vwap_dev"] = (close - f["vwap"]) / f["atr"]

    f["rv"] = f["ret1"].rolling(30, min_periods=10).std()
    # Typical 30-minute move in price (about two sessions of history), for sizing stops.
    f["swing30"] = (close - close.shift(6)).abs().rolling(156, min_periods=24).mean()
    # How far the stock has moved since today's open, in units of its normal move for that long.
    day_open = f.groupby(session)["open"].transform("first")
    f["day_z"] = (close / day_open - 1) / (f["rv"] * np.sqrt(f["bar_of_day"] + 1))
    f["vol_ratio"] = (f["rv"] / f["rv"].rolling(300, min_periods=30).mean()).fillna(1.0)
    f["roc"] = (close / close.shift(12) - 1) / (f["rv"] * np.sqrt(12))

    mid = close.rolling(20, min_periods=10).mean()
    sd = close.rolling(20, min_periods=10).std()
    f["bb_pos"] = ((close - mid) / (2 * sd)).clip(-2, 2)

    f["rel_volume"] = f["volume"] / f["volume"].rolling(30, min_periods=5).mean()
    signed = np.sign(f["ret1"]) * f["volume"]
    f["flow"] = signed.rolling(10, min_periods=3).sum() / f["volume"].rolling(10, min_periods=3).sum()

    # Opening range: only published once the range has finished forming.
    g = f.groupby(session)
    run_high = g["high"].cummax()
    run_low = g["low"].cummin()
    done = f["bar_of_day"] >= opening_range_bars - 1
    or_high = run_high.where(f["bar_of_day"] == opening_range_bars - 1)
    or_low = run_low.where(f["bar_of_day"] == opening_range_bars - 1)
    f["or_high"] = or_high.groupby(session).ffill().where(done)
    f["or_low"] = or_low.groupby(session).ffill().where(done)
    return f.replace([np.inf, -np.inf], np.nan)
