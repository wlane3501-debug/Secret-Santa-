"""The Academy: classrooms of AI student agents that test day-trading methods on real prices.

* The Methods classroom tests every classic day-trading method in the catalog below.
* Research classrooms each have a theme and a class of student agents. Every student holds a
  "recipe" (which signals to combine, when in the day to trade, stop, target, how long to hold).
  Each generation the class studies: students are graded on the STUDY months, the weakest drop
  out, and the best teach the next generation (their recipes are combined and tweaked). Classes
  remember their students between runs, so they keep learning night after night.
* The Master Scorer grades every method on the EXAM months, the newer half of the history,
  which no student ever studied. Only exam results decide the ranking and the recommendations.
  A method is recommended only with enough exam trades, a clearly positive average, and no
  collapse from study to exam (a sign of memorising the past rather than finding an edge).

The simulator here is a fast, simplified version of the desk: one trade at a time per stock,
enter at the next bar's open after a signal, a fixed stop and target, out by the end of the day.
Results are in R: one R is what a trade risked, so +0.10R per trade means each trade made a
tenth of what it put at risk, after costs. Nothing here changes the live desks.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .features import compute_features
from . import swing_crypto as SW
from .swing_crypto import SWING

log = logging.getLogger(__name__)

ACADEMY_DIR = Path.home() / ".ai_trader" / "academy"
COST_BPS = {"stocks": 3.0, "crypto": 30.0}  # per side: slippage (+ Alpaca's crypto fee)

# ---------------------------------------------------------------------------------------------
# Data: features for every symbol, flattened into arrays the simulator can scan quickly
# ---------------------------------------------------------------------------------------------


def _daily_levels(f: pd.DataFrame) -> None:
    """Levels day traders mark before the open, from earlier days only: yesterday's high, low and
    close, the floor-trader pivots, a narrow-range day (Crabel's NR7), the 5- and 15-minute opening
    ranges, the first half hour's move, and a few more indicators the classic methods use."""
    g = f.groupby("session")
    d = g.agg(h=("high", "max"), l=("low", "min"), c=("close", "last"), o=("open", "first"))
    prev = d.shift(1)
    rng = d["h"] - d["l"]
    nr7 = (rng <= rng.rolling(7, min_periods=7).min()).shift(1)
    piv = (prev["h"] + prev["l"] + prev["c"]) / 3
    trend20 = np.sign(prev["c"] - d["c"].rolling(20, min_periods=10).mean().shift(1))
    day = f["session"]
    f["pdh"], f["pdl"], f["pdc"] = day.map(prev["h"]), day.map(prev["l"]), day.map(prev["c"])
    f["piv"], f["r1"], f["s1"] = day.map(piv), day.map(2 * piv - prev["l"]), day.map(2 * piv - prev["h"])
    f["nr7"] = day.map(nr7.astype(float)).fillna(0)
    f["trend20"] = day.map(trend20).fillna(0)
    f["day_open"] = g["open"].transform("first")
    bar = f["bar_of_day"]
    for name, n in (("or1", 1), ("or3", 3)):  # 5- and 15-minute opening ranges, once formed
        hi = g["high"].cummax().where(bar == n - 1).groupby(day).ffill()
        lo = g["low"].cummin().where(bar == n - 1).groupby(day).ffill()
        f[name + "_high"], f[name + "_low"] = hi.where(bar >= n - 1), lo.where(bar >= n - 1)
    first30 = (f["close"] / f["day_open"] - 1).where(bar == 5).groupby(day).ffill()
    f["first30"] = first30.where(bar >= 5)
    c = f["close"]
    delta = c.diff()
    up, dn = delta.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean(), (-delta.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    f["rsi2"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    lo14, hi14 = f["low"].rolling(14).min(), f["high"].rolling(14).max()
    f["stoch_k"] = 100 * (c - lo14) / (hi14 - lo14).replace(0, np.nan)
    f["stoch_d"] = f["stoch_k"].rolling(3).mean()
    f["ema200"] = c.ewm(span=200, adjust=False).mean()
    e20 = c.ewm(span=20, adjust=False).mean()
    f["kc_up"], f["kc_dn"] = e20 + 2 * f["atr"], e20 - 2 * f["atr"]
    f["prev_open"], f["prev_close"] = f["open"].shift(1), c.shift(1)


class Market:
    def __init__(self, name: str, data: dict[str, pd.DataFrame]):
        self.name = name
        crypto = name == "crypto"
        frames = []
        for sym, df in data.items():
            if len(df) < 500:
                continue
            f = compute_features(df, 6, crypto=crypto)
            c = f["close"]
            ema12, ema26 = c.ewm(span=12, adjust=False).mean(), c.ewm(span=26, adjust=False).mean()
            f["macd"] = ema12 - ema26
            f["macd_sig"] = f["macd"].ewm(span=9, adjust=False).mean()
            f["don_hi"] = f["high"].rolling(20).max().shift(1)
            f["don_lo"] = f["low"].rolling(20).min().shift(1)
            g = f.groupby("session")
            f["day_hi"] = g["high"].cummax().groupby(f["session"]).shift(1)
            f["day_lo"] = g["low"].cummin().groupby(f["session"]).shift(1)
            day_open = g["open"].transform("first")
            # Opening gap: today's open vs the previous day's last close, in "normal 5-minute moves".
            prev_close = f["close"].shift(1).where(f["bar_of_day"] == 0).groupby(f["session"]).transform("first")
            f["gap"] = (day_open / prev_close - 1) / f["rv"]
            f["inside_prev"] = (f["high"].shift(1) <= f["high"].shift(2)) & (f["low"].shift(1) >= f["low"].shift(2))
            f["prev_hi"] = f["high"].shift(1)
            f["prev_lo"] = f["low"].shift(1)
            f["left"] = f["bars_in_day"] - 1 - f["bar_of_day"]
            # Key levels (prices the last 30 days kept turning at), known before the day starts.
            from .scorecard import daily_bars, levels_by_day

            lv = levels_by_day(daily_bars(df, crypto))
            lv.index = [str(pd.Timestamp(d).date()) for d in lv.index]
            day_key = pd.Series([str(pd.Timestamp(d).date()) for d in f["session"]], index=f.index)
            f["lvl_up"] = day_key.map(lv["lvl_up"]).astype(float)
            f["lvl_dn"] = day_key.map(lv["lvl_dn"]).astype(float)
            _daily_levels(f)
            f["sym"] = sym
            frames.append(f)
        if not frames:
            raise ValueError(f"no usable {name} data")
        F = pd.concat(frames)
        self.F = F
        self.n = len(F)
        col = lambda k: F[k].to_numpy(dtype=float)
        self.o, self.h, self.l, self.c = col("open"), col("high"), col("low"), col("close")
        self.atr = np.nan_to_num(col("atr"))
        self.bar = F["bar_of_day"].to_numpy()
        self.left = F["left"].to_numpy()
        # Last row index of each stock-day, so a trade never runs past the close or into another stock.
        key = F["sym"].astype(str) + "|" + F["session"].astype(str)
        codes, uniq = pd.factorize(key)
        last = pd.Series(np.arange(self.n)).groupby(codes).transform("max").to_numpy()
        self.day_end = last
        self.day = F["session"].to_numpy()
        days = np.sort(np.unique(self.day))
        self.mid = days[len(days) // 2]
        self.first_day, self.last_day = days[0], days[-1]
        self.n_symbols = F["sym"].nunique()
        self._cache: dict = {}

    def x(self, k: str) -> np.ndarray:
        if k not in self._cache:
            self._cache[k] = self.F[k].to_numpy(dtype=float)
        return self._cache[k]


# ---------------------------------------------------------------------------------------------
# The method catalog: classic day-trading setups, each a signal (+1 buy, -1 sell, 0 nothing)
# ---------------------------------------------------------------------------------------------


def _cross_up(a, b):
    return (a > b) & (np.roll(a, 1) <= np.roll(b, 1))


def _sig(long_, short_):
    return np.where(long_, 1, np.where(short_, -1, 0)).astype(np.int8)


def s_orb(m, p):
    c, hi, lo = m.c, m.x("or_high"), m.x("or_low")
    return _sig(_cross_up(c, hi), _cross_up(-c, -lo))


def s_vwap_reversion(m, p):
    d = m.x("vwap_dev")
    k = p.get("k", 2.0)
    return _sig(d < -k, d > k)


def s_vwap_pullback(m, p):
    c, v, ef, es, a = m.c, m.x("vwap"), m.x("ema_fast"), m.x("ema_slow"), m.atr
    near = np.abs(c - ef) < 0.3 * a
    return _sig((c > v) & (ef > es) & near, (c < v) & (ef < es) & near)


def s_vwap_cross(m, p):
    c, v = m.c, m.x("vwap")
    return _sig(_cross_up(c, v), _cross_up(-c, -v))


def s_ema_cross(m, p):
    ef, es = m.x("ema_fast"), m.x("ema_slow")
    return _sig(_cross_up(ef, es), _cross_up(-ef, -es))


def s_macd_cross(m, p):
    a, b = m.x("macd"), m.x("macd_sig")
    return _sig(_cross_up(a, b), _cross_up(-a, -b))


def s_trend_adx(m, p):
    ef, es, et, adx = m.x("ema_fast"), m.x("ema_slow"), m.x("ema_trend"), m.x("adx")
    up = (adx > p.get("adx", 25)) & (ef > es) & (es > et)
    dn = (adx > p.get("adx", 25)) & (ef < es) & (es < et)
    return _sig(up & ~np.roll(up, 1), dn & ~np.roll(dn, 1))


def s_rsi_reversion(m, p):
    r = m.x("rsi")
    lo = p.get("lo", 30)
    return _sig(r < lo, r > 100 - lo)


def s_rsi_momentum(m, p):
    r = m.x("rsi")
    return _sig(_cross_up(r, np.full_like(r, 60)), _cross_up(-r, np.full_like(r, -40)))


def s_bb_reversion(m, p):
    b = m.x("bb_pos")
    return _sig(b < -1, b > 1)


def s_bb_breakout(m, p):
    b, rv = m.x("bb_pos"), m.x("rel_volume")
    return _sig((b > 1) & (rv > 1.5), (b < -1) & (rv > 1.5))


def s_momentum(m, p):
    r = m.x("roc")
    k = p.get("k", 1.5)
    return _sig(_cross_up(r, np.full_like(r, k)), _cross_up(-r, np.full_like(r, k)))


def s_mean_revert_ema(m, p):
    d = (m.c - m.x("ema_slow")) / np.where(m.atr > 0, m.atr, np.nan)
    k = p.get("k", 2.0)
    return _sig(d < -k, d > k)


def s_donchian(m, p):
    c = m.c
    return _sig(c > m.x("don_hi"), c < m.x("don_lo"))


def s_hod_break(m, p):
    c, bar = m.c, m.bar
    late = bar >= 12
    return _sig(late & (c > m.x("day_hi")), late & (c < m.x("day_lo")))


def s_inside_bar(m, p):
    ib = m.x("inside_prev") > 0
    return _sig(ib & (m.c > m.x("prev_hi")), ib & (m.c < m.x("prev_lo")))


def s_volume_spike(m, p):
    rv, r = m.x("rel_volume"), m.x("ret1")
    return _sig((rv > 2.5) & (r > 0), (rv > 2.5) & (r < 0))


def s_order_flow(m, p):
    f = m.x("flow")
    k = p.get("k", 0.5)
    return _sig(_cross_up(f, np.full_like(f, k)), _cross_up(-f, np.full_like(f, k)))


def s_opening_drive(m, p):
    z, bar = m.x("day_z"), m.bar
    at = bar == 6
    return _sig(at & (z > 1.0), at & (z < -1.0))


def s_gap_go(m, p):
    g, bar, z = m.x("gap"), m.bar, m.x("day_z")
    at = bar == 6  # 10:00, when every method's trading window opens
    return _sig(at & (g > 2) & (z > 0), at & (g < -2) & (z < 0))


def s_gap_fade(m, p):
    g, bar, z = m.x("gap"), m.bar, m.x("day_z")
    at = bar == 6  # 10:00, when every method's trading window opens
    return _sig(at & (g < -2) & (z > 0), at & (g > 2) & (z < 0))


def s_day_trend(m, p):
    z, bar = m.x("day_z"), m.bar
    k = p.get("k", 1.5)
    ok = bar >= 12
    return _sig(ok & _cross_up(z, np.full_like(z, k)), ok & _cross_up(-z, np.full_like(z, k)))


def s_late_momentum(m, p):
    z, left = m.x("day_z"), m.left
    at = left == 24  # two hours before the close
    return _sig(at & (z > 1), at & (z < -1))


def s_squeeze(m, p):
    vr, r, rv = m.x("vol_ratio"), m.x("ret1"), m.x("rv")
    quiet = np.roll(vr, 1) < 0.7
    return _sig(quiet & (r > 2 * rv), quiet & (r < -2 * rv))


def s_level_break(m, p):
    c, up, dn = m.c, m.x("lvl_up"), m.x("lvl_dn")
    return _sig(_cross_up(c, up), _cross_up(-c, -dn))


def s_level_bounce(m, p):
    # Price dips to a floor that held at least 3 times in the last 30 days, and closes back above it.
    c, lo, hi, up, dn, atr = m.c, m.l, m.h, m.x("lvl_up"), m.x("lvl_dn"), m.atr
    near = 0.25 * atr
    return _sig((lo <= dn + near) & (c > dn + near), (hi >= up - near) & (c < up - near))


# -- more of the classics: what Wall Street desks and day traders use ---------------------------

def s_pdh_break(m, p):
    # Previous day's high/low breakout
    c = m.c
    return _sig(_cross_up(c, m.x("pdh")), _cross_up(-c, -m.x("pdl")))


def s_red_to_green(m, p):
    # Red-to-green: a stock that opened below yesterday's close climbs through it (and the mirror)
    c, pdc, o = m.c, m.x("pdc"), m.x("day_open")
    return _sig((o < pdc) & _cross_up(c, pdc), (o > pdc) & _cross_up(-c, -pdc))


def s_pivot_break(m, p):
    c = m.c
    return _sig(_cross_up(c, m.x("r1")), _cross_up(-c, -m.x("s1")))


def s_pivot_fade(m, p):
    # Pivot reversal: a poke through R1/S1 that closes back inside
    c, hi, lo, r1, s1 = m.c, m.h, m.l, m.x("r1"), m.x("s1")
    return _sig((lo < s1) & (c > s1), (hi > r1) & (c < r1))


def s_orb5(m, p):
    c = m.c
    return _sig(_cross_up(c, m.x("or1_high")), _cross_up(-c, -m.x("or1_low")))


def s_orb15(m, p):
    c = m.c
    return _sig(_cross_up(c, m.x("or3_high")), _cross_up(-c, -m.x("or3_low")))


def s_nr7_orb(m, p):
    # Crabel: after the narrowest day of the last seven, trade the opening range breakout
    n = m.x("nr7") > 0
    s = s_orb(m, p)
    return np.where(n, s, 0).astype(np.int8)


def s_keltner(m, p):
    c = m.c
    return _sig(_cross_up(c, m.x("kc_up")), _cross_up(-c, -m.x("kc_dn")))


def s_stoch_cross(m, p):
    k, d = m.x("stoch_k"), m.x("stoch_d")
    return _sig(_cross_up(k, d) & (d < 20), _cross_up(-k, -d) & (d > 80))


def s_rsi2(m, p):
    # Connors RSI(2): buy a sharp dip above the long average, sell a sharp pop below it
    r, c, e = m.x("rsi2"), m.c, m.x("ema200")
    return _sig((r < 5) & (c > e), (r > 95) & (c < e))


def s_ema200(m, p):
    c, e = m.c, m.x("ema200")
    return _sig(_cross_up(c, e), _cross_up(-c, -e))


def s_first_pullback(m, p):
    # Bull flag: on a strong day, the first dip to the 9 EMA that turns back up (and the mirror)
    z, c, ef, pc, bar = m.x("day_z"), m.c, m.x("ema_fast"), m.x("prev_close"), m.bar
    touch = np.abs(m.l - ef) < 0.2 * m.atr
    touch_s = np.abs(m.h - ef) < 0.2 * m.atr
    ok = bar >= 12
    return _sig(ok & (z > 1.5) & touch & (c > pc), ok & (z < -1.5) & touch_s & (c < pc))


def s_opening_reversal(m, p):
    # At 10:30, fade a strong first half hour that has already lost VWAP
    f30, c, v, bar = m.x("first30"), m.c, m.x("vwap"), m.bar
    at = bar == 12
    big = np.abs(f30) > 2 * m.x("rv") * np.sqrt(6)
    return _sig(at & big & (f30 < 0) & (c > v), at & big & (f30 > 0) & (c < v))


def s_gap_fill(m, p):
    # A small opening gap drifts back toward yesterday's close
    g, bar = m.x("gap"), m.bar
    at = bar == 6  # 10:00, like the other gap methods
    small = (np.abs(g) > 0.5) & (np.abs(g) < 2)
    return _sig(at & small & (g < 0), at & small & (g > 0))


def s_engulfing(m, p):
    # Engulfing candle at a new low/high of the day
    o, c, po, pc = m.o, m.c, m.x("prev_open"), m.x("prev_close")
    bull = (pc < po) & (o <= pc) & (c > po) & (m.l <= m.x("day_lo"))
    bear = (pc > po) & (o >= pc) & (c < po) & (m.h >= m.x("day_hi"))
    return _sig(bull, bear)


def s_vwap_reclaim(m, p):
    # Opened weak, then takes back VWAP on heavy volume (and the mirror)
    c, v, o, rv = m.c, m.x("vwap"), m.x("day_open"), m.x("rel_volume")
    return _sig((o < v) & _cross_up(c, v) & (rv > 1.5), (o > v) & _cross_up(-c, -v) & (rv > 1.5))


def s_last_half_hour(m, p):
    # Intraday momentum (Gao, Han, Li and Zhou, 2018): the first half hour's direction tends to
    # repeat in the last half hour. Enters at 15:25, held to the close.
    f30, left = m.x("first30"), m.left
    at = left == 7
    return _sig(at & (f30 > 0), at & (f30 < 0))


def s_failed_break(m, p):
    # A break of yesterday's high that fails within 3 bars: short it (and the mirror)
    c, hi, lo, pdh, pdl = m.c, m.h, m.l, m.x("pdh"), m.x("pdl")
    was_above = (np.roll(hi, 1) > pdh) | (np.roll(hi, 2) > pdh) | (np.roll(hi, 3) > pdh)
    was_below = (np.roll(lo, 1) < pdl) | (np.roll(lo, 2) < pdl) | (np.roll(lo, 3) < pdl)
    return _sig(was_below & (c > pdl) & (np.roll(c, 1) <= pdl), was_above & (c < pdh) & (np.roll(c, 1) >= pdh))


def s_daily_trend_orb(m, p):
    # Opening range breakout only in the direction of the 20-day trend
    t = m.x("trend20")
    s = s_orb(m, p)
    return np.where(((s > 0) & (t > 0)) | ((s < 0) & (t < 0)), s, 0).astype(np.int8)


# key: (name, what it does, function, family)
CATALOG: dict[str, tuple[str, str, callable, str]] = {
    "orb": ("Opening range breakout", "Trade the break of the first 30 minutes' high or low", s_orb, "breakout"),
    "vwap_reversion": ("VWAP reversion", "Fade stretches 2 ATR away from VWAP back toward it", s_vwap_reversion, "reversion"),
    "vwap_pullback": ("VWAP trend pullback", "In an uptrend above VWAP, buy the dip to the 9 EMA (and the mirror)", s_vwap_pullback, "trend"),
    "vwap_cross": ("VWAP cross", "Follow price crossing VWAP", s_vwap_cross, "flow"),
    "ema_cross": ("9/21 EMA cross", "Follow the fast average crossing the slow one", s_ema_cross, "trend"),
    "macd_cross": ("MACD cross", "Follow MACD crossing its signal line", s_macd_cross, "trend"),
    "trend_adx": ("ADX trend start", "Enter when a strong trend (ADX > 25) lines up 9 > 21 > 50 EMA", s_trend_adx, "trend"),
    "rsi_reversion": ("RSI reversion", "Buy RSI under 30, sell over 70", s_rsi_reversion, "reversion"),
    "rsi_momentum": ("RSI momentum", "Buy RSI crossing up through 60, sell crossing down through 40", s_rsi_momentum, "trend"),
    "bb_reversion": ("Bollinger band fade", "Fade closes outside the 2-sigma bands", s_bb_reversion, "reversion"),
    "bb_breakout": ("Bollinger breakout on volume", "Follow closes outside the bands on 1.5x volume", s_bb_breakout, "breakout"),
    "momentum": ("Momentum burst", "Follow an hour's move of 1.5x normal size", s_momentum, "trend"),
    "mean_revert_ema": ("Rubber band", "Fade price stretched 2 ATR from the 21 EMA", s_mean_revert_ema, "reversion"),
    "donchian": ("Donchian breakout", "Follow a break of the last 20 bars' high or low", s_donchian, "breakout"),
    "hod_break": ("High/low of day break", "After the first hour, follow a new high or low of the day", s_hod_break, "breakout"),
    "inside_bar": ("Inside bar breakout", "Follow the break of a bar that sat inside the one before", s_inside_bar, "breakout"),
    "volume_spike": ("Volume spike follow", "Follow a bar on 2.5x normal volume", s_volume_spike, "flow"),
    "order_flow": ("Order flow imbalance", "Follow strong buying or selling pressure in recent bars", s_order_flow, "flow"),
    "opening_drive": ("Opening drive", "At 10:00, follow a strong first half hour", s_opening_drive, "clock"),
    "gap_go": ("Gap and go", "At 10:00, follow a big opening gap that is still going", s_gap_go, "clock"),
    "gap_fade": ("Gap fade", "At 10:00, fade a big opening gap that has started reversing", s_gap_fade, "clock"),
    "day_trend": ("Trend of the day", "After the first hour, join a day moving 1.5x its normal amount", s_day_trend, "trend"),
    "late_momentum": ("Power hour momentum", "Two hours before the close, join the day's direction", s_late_momentum, "clock"),
    "level_break": ("Key level breakout", "Follow a break through a price the last 30 days turned at 3+ times", s_level_break, "breakout"),
    "level_bounce": ("Key level bounce", "Buy a dip that holds a 30-day floor (sell a stall at a ceiling)", s_level_bounce, "reversion"),
    "squeeze": ("Volatility squeeze", "After a quiet stretch, follow the first big bar", s_squeeze, "breakout"),
    "pdh_break": ("Yesterday's high/low break", "Follow a break of yesterday's high or low", s_pdh_break, "breakout"),
    "red_to_green": ("Red to green", "A stock that opened below yesterday's close climbs through it (and the mirror)", s_red_to_green, "flow"),
    "pivot_break": ("Floor pivot breakout", "Follow a break of the classic R1/S1 pivots", s_pivot_break, "breakout"),
    "pivot_fade": ("Floor pivot reversal", "Fade a poke through R1/S1 that closes back inside", s_pivot_fade, "reversion"),
    "orb5": ("5-minute opening range breakout", "Trade the break of the first 5 minutes' high or low", s_orb5, "breakout"),
    "orb15": ("15-minute opening range breakout", "Trade the break of the first 15 minutes' high or low", s_orb15, "breakout"),
    "nr7_orb": ("NR7 breakout (Crabel)", "After the narrowest day in seven, trade the opening range break", s_nr7_orb, "breakout"),
    "keltner": ("Keltner channel breakout", "Follow a close outside the 20-EMA +/- 2 ATR channel", s_keltner, "breakout"),
    "stoch_cross": ("Stochastic cross", "Buy %K crossing up through %D under 20, sell the mirror over 80", s_stoch_cross, "reversion"),
    "rsi2": ("Connors RSI(2)", "Buy RSI(2) under 5 above the 200 EMA, sell over 95 below it", s_rsi2, "reversion"),
    "ema200": ("200 EMA cross", "Follow price crossing the 200-bar average", s_ema200, "trend"),
    "first_pullback": ("First pullback (bull flag)", "On a strong day, buy the first dip to the 9 EMA that turns up", s_first_pullback, "trend"),
    "opening_reversal": ("Opening reversal", "At 10:30, fade a strong first half hour that lost VWAP", s_opening_reversal, "reversion"),
    "gap_fill": ("Gap fill", "A small opening gap drifts back toward yesterday's close", s_gap_fill, "reversion"),
    "engulfing": ("Engulfing candle", "Follow an engulfing candle at a new low or high of the day", s_engulfing, "reversion"),
    "vwap_reclaim": ("VWAP reclaim", "Opened weak, then takes back VWAP on heavy volume", s_vwap_reclaim, "flow"),
    "last_half_hour": ("Intraday momentum (last half hour)", "At 3:25, follow the first half hour's direction into the close", s_last_half_hour, "clock"),
    "failed_break": ("Failed breakout", "Fade a break of yesterday's high or low that fails within 15 minutes", s_failed_break, "reversion"),
    "trend_orb": ("Trend-filtered ORB", "Opening range breakout only with the 20-day trend", s_daily_trend_orb, "breakout"),
}

DEFAULT_EXIT = {"stop_atr": 1.5, "rr": 2.0, "hold": 24, "start": 6, "stop_before": 6}

# ---------------------------------------------------------------------------------------------
# Simulator
# ---------------------------------------------------------------------------------------------


def signal_for(m: Market, recipe: dict) -> np.ndarray:
    """Combine a recipe's signals: 'any' fires on any member, 'vote' needs `need` agreeing."""
    sigs = [CATALOG[k][2](m, recipe.get("params", {}).get(k, {})) for k in recipe["signals"]]
    if len(sigs) == 1:
        s = sigs[0]
    else:
        total = np.sum(sigs, axis=0)
        need = min(recipe.get("need", 1), len(sigs))
        s = np.where(total >= need, 1, np.where(total <= -need, -1, 0)).astype(np.int8)
    if recipe.get("with_trend"):
        z = m.x("day_z")
        s = np.where((s > 0) & (z < 0), 0, np.where((s < 0) & (z > 0), 0, s))
    if recipe.get("min_rel_volume"):
        s = np.where(m.x("rel_volume") >= recipe["min_rel_volume"], s, 0)
    side = recipe.get("side", "both")
    if side == "long" or m.name == "crypto":
        s = np.where(s > 0, s, 0)
    elif side == "short":
        s = np.where(s < 0, s, 0)
    return s


def simulate(m: Market, recipe: dict) -> tuple[np.ndarray, np.ndarray]:
    """Returns (R per trade after costs, entry day per trade)."""
    if hasattr(m, "simulate"):  # the hourly crypto market has its own simulator
        return m.simulate(recipe)
    sig = signal_for(m, recipe)
    stop_atr, rr, hold = recipe.get("stop_atr", 1.5), recipe.get("rr", 2.0), int(recipe.get("hold", 24))
    start, stop_before = int(recipe.get("start", 6)), int(recipe.get("stop_before", 6))
    cost = 2 * COST_BPS[m.name] / 1e4
    scale = [float(x) for x in recipe.get("scale") or []]  # take profits in pieces at these R targets
    ok = (sig != 0) & (m.bar >= start) & (m.left > stop_before) & (m.atr > 0)
    cand = np.flatnonzero(ok)
    rs, days = [], []
    free_from = -1
    o, h, l, c, de = m.o, m.h, m.l, m.c, m.day_end
    once = bool(recipe.get("once_a_day"))  # only the first signal of each stock-day
    traded_day = -1
    for i in cand:
        if i < free_from or i + 1 > de[i]:
            continue
        if once:
            if de[i] == traded_day:
                continue
            traded_day = de[i]
        d = int(sig[i])
        e = o[i + 1]
        dist = stop_atr * m.atr[i]
        if dist <= 0 or e <= 0:
            continue
        stop, tgt = e - d * dist, e + d * dist * rr
        end = min(de[i], i + hold)
        if scale:
            r, j = _scaled_exit(o, h, l, c, i, end, d, e, dist, scale, rr)
            rs.append(r - cost * e / dist)
            days.append(m.day[i])
            free_from = i + 1 + j + 1
            continue
        lo_, hi_ = l[i + 1:end + 1], h[i + 1:end + 1]
        if d > 0:
            hs, ht = lo_ <= stop, hi_ >= tgt
        else:
            hs, ht = hi_ >= stop, lo_ <= tgt
        js = int(np.argmax(hs)) if hs.any() else 10**9
        jt = int(np.argmax(ht)) if ht.any() else 10**9
        if js == 10**9 and jt == 10**9:
            x, j = c[end], end - (i + 1)
        elif js <= jt:  # stop wins ties
            j = js
            x = o[i + 1 + j] if j > 0 and ((d > 0 and o[i + 1 + j] < stop) or (d < 0 and o[i + 1 + j] > stop)) else stop
        else:
            j, x = jt, tgt
        r = d * (x - e) / dist - cost * e / dist
        rs.append(r)
        days.append(m.day[i])
        free_from = i + 1 + j + 1
    return np.asarray(rs, dtype=float), np.asarray(days, dtype="datetime64[ns]")


def _scaled_exit(o, h, l, c, i, end, d, e, dist, scale, rr) -> tuple[float, int]:
    """Sell the position in equal pieces: one at each `scale` target (in R), the last at `rr` or the
    close. After the first piece is sold the stop moves to the entry price, so the rest can't lose.
    Each bar checks the stop first (the cautious assumption). Returns (R before costs, bars held)."""
    targets = sorted(scale) + [rr]
    piece = 1.0 / len(targets)
    got, k, stop = 0.0, 0, e - d * dist
    for j, b in enumerate(range(i + 1, end + 1)):
        lo, hi = (l[b], h[b]) if d > 0 else (-h[b], -l[b])  # in the trade's direction
        st = d * stop
        if lo <= st:  # stopped: everything left goes at the stop (or the open, if it gapped through)
            px = min(st, d * o[b]) if j > 0 else st
            return got + (len(targets) - k) * piece * (px - d * e) / dist, j
        while k < len(targets) and hi >= d * (e + d * dist * targets[k]):
            got += piece * targets[k]
            k += 1
            stop = e  # breakeven once the first piece is sold
        if k == len(targets):
            return got, j
    return got + (len(targets) - k) * piece * d * (c[end] - e) / dist, end - (i + 1)


def stats(r: np.ndarray) -> dict:
    n = len(r)
    if n == 0:
        return {"trades": 0, "win_rate": None, "avg_r": 0.0, "total_r": 0.0, "pf": None, "t": 0.0, "max_dd_r": 0.0}
    wins, losses = r[r > 0].sum(), -r[r <= 0].sum()
    sd = r.std(ddof=1) if n > 1 else 0.0
    eq = np.cumsum(r)
    return {"trades": int(n), "win_rate": round(100 * float((r > 0).mean()), 1), "avg_r": round(float(r.mean()), 3),
            "total_r": round(float(r.sum()), 1), "pf": round(float(wins / losses), 2) if losses > 0 else None,
            "t": round(float(r.mean() / sd * math.sqrt(n)), 2) if sd > 0 else 0.0,
            "max_dd_r": round(float((np.maximum.accumulate(eq) - eq).max()), 1)}


def evaluate(m: Market, recipe: dict) -> dict:
    r, d = simulate(m, recipe)
    study, exam = r[d < m.mid], r[d >= m.mid]
    return {"study": stats(study), "exam": stats(exam)}


MIN_STUDY_TRADES = 20


def fitness(st: dict) -> float:
    """What students optimise on the study months: a t-score that needs a real sample.

    A t-score from 2-4 trades can be enormous by luck (one class scored 117 on 2 trades), and the
    class then breeds recipes that almost never trade. Below 20 study trades a recipe always ranks
    under any that trades enough; the t-score also counts only in proportion to the sample up to
    60 trades."""
    n = st["trades"]
    if n < MIN_STUDY_TRADES:
        return -10.0 + n / MIN_STUDY_TRADES  # more trades is still better, but never good enough
    return st["t"] * min(1.0, n / 60) - (0.5 if n < 40 else 0.0)


# ---------------------------------------------------------------------------------------------
# Classrooms of student agents
# ---------------------------------------------------------------------------------------------

STUDENT_NAMES = ["Ada", "Blaise", "Cleo", "Dax", "Echo", "Faye", "Gus", "Hana", "Ira", "Juno", "Kai", "Lux",
                 "Milo", "Nova", "Orin", "Pia", "Quill", "Rex", "Sol", "Tess", "Uma", "Vik", "Wren", "Zed"]

# (key, name, theme, market, signal pool, what they may change)
CLASSROOMS = [
    ("trend", "Trend Riders", "Ride moves that keep going", "stocks",
     ["ema_cross", "macd_cross", "trend_adx", "day_trend", "vwap_pullback", "rsi_momentum", "momentum"], "all"),
    ("reversion", "Mean Reverters", "Bet on stretched prices snapping back", "stocks",
     ["vwap_reversion", "rsi_reversion", "bb_reversion", "mean_revert_ema", "gap_fade", "level_bounce"], "all"),
    ("breakout", "Breakout Hunters", "Catch the break of a level", "stocks",
     ["orb", "donchian", "hod_break", "bb_breakout", "inside_bar", "squeeze", "level_break"], "all"),
    ("flow", "Flow Readers", "Follow volume and buying pressure", "stocks",
     ["order_flow", "volume_spike", "vwap_cross", "opening_drive", "bb_breakout"], "all"),
    ("clock", "Clock Watchers", "Trade the best times of day", "stocks",
     ["opening_drive", "gap_go", "gap_fade", "late_momentum", "orb", "day_trend"], "all"),
    ("risk", "Risk Engineers", "Keep the entry, perfect the stop, target and timing", "stocks",
     list(CATALOG), "exits"),
    ("free", "Free Thinkers", "Mix anything that works", "stocks", list(CATALOG), "all"),
    ("crypto_swing", "Crypto Night Owls", "Hourly charts, trades lasting hours to days, cash when a coin is falling",
     "crypto_swing", list(SWING), "all"),
]

STUDENTS_PER_CLASS = 12


# Crypto fees (~0.6% a round trip) swamp a 5-minute stop, so crypto students work with stops
# several times wider: targets big enough that fees are a small part of each trade.
WIDE = {"stocks": 1.0, "crypto": 5.0}


def random_recipe(rng: random.Random, pool: list[str], wide: float = 1.0) -> dict:
    k = rng.choice([1, 1, 2, 2, 3])
    sigs = rng.sample(pool, min(k, len(pool)))
    return {"signals": sigs, "need": rng.randint(1, len(sigs)),
            "stop_atr": round(wide * rng.choice([1.0, 1.5, 2.0, 2.5, 3.0]), 2),
            "rr": rng.choice([1.0, 1.5, 2.0, 2.5, 3.0]), "hold": rng.choice([6, 12, 24, 48, 999]),
            "start": rng.choice([3, 6, 12, 18]), "stop_before": rng.choice([3, 6, 12, 24]),
            "with_trend": rng.random() < 0.3, "min_rel_volume": rng.choice([0, 0, 0, 1.2, 1.5]),
            "side": rng.choice(["both", "both", "both", "long", "short"])}


def mutate(rng: random.Random, r: dict, pool: list[str], exits_only: bool, wide: float = 1.0) -> dict:
    r = json.loads(json.dumps(r))
    knobs = ["stop_atr", "rr", "hold", "start", "stop_before", "with_trend", "min_rel_volume", "side"]
    if not exits_only:
        knobs += ["signals", "signals", "need"]
    for _ in range(rng.randint(1, 3)):
        k = rng.choice(knobs)
        if k == "signals":
            if len(r["signals"]) > 1 and rng.random() < 0.4:
                r["signals"].remove(rng.choice(r["signals"]))
            else:
                extra = [s for s in pool if s not in r["signals"]]
                if extra and len(r["signals"]) < 3:
                    r["signals"].append(rng.choice(extra))
                elif extra:
                    r["signals"][rng.randrange(len(r["signals"]))] = rng.choice(extra)
            r["need"] = min(r.get("need", 1), len(r["signals"]))
        elif k == "need":
            r["need"] = rng.randint(1, len(r["signals"]))
        elif k in ("stop_atr", "rr"):
            hi = 4.0 * (wide if k == "stop_atr" else 1.0)
            r[k] = round(min(hi, max(0.5, r.get(k, 1.5) * rng.choice([0.75, 0.85, 1.15, 1.3]))), 2)
        elif k == "hold":
            r[k] = rng.choice([3, 6, 12, 24, 48, 999])
        elif k == "start":
            r[k] = rng.choice([0, 3, 6, 9, 12, 18, 24])
        elif k == "stop_before":
            r[k] = rng.choice([1, 3, 6, 12, 24])
        elif k == "with_trend":
            r[k] = not r.get(k, False)
        elif k == "min_rel_volume":
            r[k] = rng.choice([0, 1.0, 1.2, 1.5, 2.0])
        elif k == "side":
            r[k] = rng.choice(["both", "long", "short"])
    return r


def crossover(rng: random.Random, a: dict, b: dict) -> dict:
    c = {k: (a if rng.random() < 0.5 else b).get(k) for k in set(a) | set(b)}
    sigs = list(dict.fromkeys(a["signals"] + b["signals"]))
    c["signals"] = rng.sample(sigs, min(len(sigs), rng.randint(1, 3)))
    c["need"] = min(c.get("need") or 1, len(c["signals"]))
    return c


def describe(r: dict) -> str:
    names = [CATALOG[s][0] for s in r["signals"]]
    if len(names) == 1:
        what = names[0]
    elif r.get("need", 1) >= len(names):
        what = " + ".join(names) + " (all must agree)"
    else:
        what = f"{r.get('need', 1)} of: " + ", ".join(names)
    bits = [what]
    if r.get("side", "both") != "both":
        bits.append(f"{r['side']} only")
    if r.get("with_trend"):
        bits.append("only with the day's trend")
    if r.get("min_rel_volume"):
        bits.append(f"volume {r['min_rel_volume']}x normal")
    hold = r.get("hold", 24)
    bits.append(f"stop {r.get('stop_atr', 1.5)} ATR, target {r.get('rr', 2.0)}R, "
                + ("hold to the close" if hold >= 999 else f"hold up to {hold * 5} min"))
    return "; ".join(bits)


def _load_state() -> dict:
    p = ACADEMY_DIR / "classrooms.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_class(m: Market, key: str, name: str, pool: list[str], mode: str, state: dict, generations: int,
              seed: int) -> dict:
    rng = random.Random(seed)
    exits_only = mode == "exits"
    wide = WIDE.get(m.name, 1.0)
    swing = m.name == "crypto_swing"
    new_recipe = (lambda: SW.random_recipe(rng, pool)) if swing else (lambda: random_recipe(rng, pool, wide))
    tweak = (lambda r: SW.mutate(rng, r, pool)) if swing else (lambda r: mutate(rng, r, pool, exits_only, wide))
    mix = SW.crossover if swing else crossover
    say = SW.describe if swing else describe
    saved = state.get(key, {})
    if saved.get("wide", 1.0) != wide:  # the recipe space changed: start a fresh class
        saved = {}
    students = saved.get("students") or []
    if exits_only and not students:
        # Risk Engineers start from the best-studied catalog entries and work on everything but the entry.
        ranked = sorted(((fitness(evaluate(m, {"signals": [k], **DEFAULT_EXIT})["study"]), k) for k in pool), reverse=True)
        students = [{"recipe": {"signals": [k], "need": 1, **DEFAULT_EXIT}} for _, k in ranked[:STUDENTS_PER_CLASS]]
    while len(students) < STUDENTS_PER_CLASS:
        students.append({"recipe": new_recipe()})
    if m.name == "crypto":  # long only: keep the recipes honest about it
        for s_ in students:
            s_["recipe"]["side"] = "long"
    names = iter(rng.sample(STUDENT_NAMES, len(STUDENT_NAMES)))
    for s in students:
        s.setdefault("name", next(names))
    history = saved.get("history", [])
    gen0 = saved.get("generation", 0)
    for g in range(generations):
        for s in students:
            s["study"] = evaluate(m, s["recipe"])["study"]
            s["fit"] = fitness(s["study"])
        students.sort(key=lambda s: s["fit"], reverse=True)
        history.append({"generation": gen0 + g + 1, "best": round(students[0]["fit"], 2),
                        "median": round(float(np.median([s["fit"] for s in students])), 2)})
        if g == generations - 1:
            break
        keep = students[: STUDENTS_PER_CLASS // 2]  # the top half teach
        kids = []
        used = {s["name"] for s in keep}
        spare = [n for n in STUDENT_NAMES if n not in used]
        rng.shuffle(spare)
        while len(keep) + len(kids) < STUDENTS_PER_CLASS:
            a, b = rng.sample(keep, 2)
            child = tweak(mix(rng, a["recipe"], b["recipe"]) if not exits_only and rng.random() < 0.5
                          else a["recipe"])
            if exits_only:
                child["signals"] = a["recipe"]["signals"]
            if m.name == "crypto":
                child["side"] = "long"
            kids.append({"recipe": child, "name": spare.pop() if spare else f"S{rng.randint(100, 999)}",
                         "teacher": a["name"]})
        students = keep + kids
    for s in students:
        s["exam"] = evaluate(m, s["recipe"])["exam"]  # the Master Scorer's view; students never see it
        s["describe"] = say(s["recipe"])
    state[key] = {"students": [{k: s[k] for k in ("name", "recipe") if k in s} for s in students],
                  "generation": gen0 + generations, "history": history[-60:], "wide": wide}
    return {"key": key, "name": name, "market": getattr(m, "label", m.name), "generation": gen0 + generations,
            "history": history[-60:], "students": [
                {"name": s["name"], "describe": s["describe"], "recipe": s["recipe"], "study": s["study"],
                 "exam": s["exam"], "fit": round(s["fit"], 2), "teacher": s.get("teacher")} for s in students]}


# ---------------------------------------------------------------------------------------------
# Master Scorer
# ---------------------------------------------------------------------------------------------


def grade(study: dict, exam: dict) -> tuple[str, str, float]:
    """(letter grade, verdict, score). Only exam numbers rank; study is used to catch memorising."""
    n, t, pf = exam["trades"], exam["t"], exam["pf"] or 0.0
    score = t - (1.5 if n < 40 else 0.0)
    if study["trades"] >= 30 and study["t"] - t > 3.0:
        score -= 1.0  # shone on the study months, much worse on the exam: memorised, not learned
    if n >= 40 and t >= 2.0 and pf >= 1.15 and study["t"] > 0.5:
        return "A", "Use", score
    if n >= 40 and t >= 1.0 and pf >= 1.05 and study["t"] > 0:
        return "B", "Promising: keep testing", score
    if n >= 20 and t > 0:
        return "C", "Not proven", score
    if n < 20:
        return "–", "Too few trades to judge", score
    return ("D" if t > -2 else "F"), "Avoid", score


def master_score(entries: list[dict]) -> list[dict]:
    # Students often converge on the same recipe: rank it once and credit everyone who found it.
    seen: dict[tuple, dict] = {}
    unique = []
    for e in entries:
        k = (e["market"], e.get("by"), e["what"], e["exam"].get("trades"), e["exam"].get("t"))
        if k in seen:
            seen[k].setdefault("also", []).append(e["name"].replace("'s method", ""))
            continue
        seen[k] = e
        unique.append(e)
    entries[:] = unique
    for e in entries:
        e["grade"], e["verdict"], e["score"] = grade(e["study"], e["exam"])
        e["score"] = round(e["score"], 2)
    order = {"A": 0, "B": 1, "C": 2, "–": 3, "D": 4, "F": 5}
    entries.sort(key=lambda e: (order[e["grade"]], -e["score"]))
    for i, e in enumerate(entries):
        e["rank"] = i + 1
    return entries


# ---------------------------------------------------------------------------------------------
# A full run
# ---------------------------------------------------------------------------------------------


def _write(report: dict) -> None:
    ACADEMY_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ACADEMY_DIR / "latest.json.tmp"
    tmp.write_text(json.dumps(report, default=str), encoding="utf-8")
    os.replace(tmp, ACADEMY_DIR / "latest.json")


def load_markets(days: int = 120) -> dict[str, dict]:
    """Real bars from the overnight lab's cache (downloading if it isn't there yet)."""
    from . import nightly

    out = {}
    for market in ("stocks", "crypto"):
        path = nightly.LAB_DIR / f"bars_{market}.pkl"
        if path.exists():
            out[market] = pd.read_pickle(path)
    if not out:
        from .__main__ import CRYPTO_DEFAULT, parse_symbols

        wl = Path.cwd() / "watchlist.txt"
        stocks = parse_symbols("", str(wl)) if wl.exists() else ["AAPL", "MSFT", "NVDA", "AMZN", "META", "SPY"]
        out["stocks"] = nightly.cached_bars("stocks", stocks, days)
        out["crypto"] = nightly.cached_bars("crypto", CRYPTO_DEFAULT, days)
    return out


def run_academy(data: dict[str, dict] | None = None, generations: int = 25, seed: int | None = None) -> dict:
    t0 = time.time()
    seed = seed if seed is not None else int(time.time()) % 100000
    report = {"status": "running", "started": datetime.now().isoformat(timespec="seconds"), "step": "loading prices",
              "classrooms": [], "methods": [], "leaderboard": []}
    _write(report)
    try:
        data = data or load_markets()
        markets = {k: Market(k, v) for k, v in data.items() if v}
        if data.get("crypto"):
            try:
                markets["crypto_swing"] = SW.SwingMarket(data["crypto"])
            except ValueError as e:
                log.warning("hourly crypto: %s", e)
    except Exception as e:
        report.update(status="error", error=f"could not load prices: {e}")
        _write(report)
        return report
    report["markets"] = {k: {"symbols": m.n_symbols, "from": str(pd.Timestamp(m.first_day).date()),
                             "exam_from": str(pd.Timestamp(m.mid).date()), "to": str(pd.Timestamp(m.last_day).date())}
                         for k, m in markets.items()}
    # 1. The Methods classroom: every catalog method, standard exits, on each market.
    report["step"] = "Methods classroom: testing every method"
    _write(report)
    methods = []
    for mk, m in markets.items():
        if mk == "crypto_swing":
            for key, (name, what) in SWING.items():
                recipe = dict(SW.DEFAULT, signals=[key], need=1)
                ev = evaluate(m, recipe)
                methods.append({"id": f"crypto:hourly_{key}", "name": name + " (hourly)", "what": SW.describe(recipe),
                                "family": "hourly", "market": "crypto", "by": "Methods classroom (hourly crypto)",
                                "study": ev["study"], "exam": ev["exam"], "recipe": recipe})
            continue
        for key, (name, what, _, family) in CATALOG.items():
            if mk == "crypto" and key in ("gap_go", "gap_fade"):
                continue
            exit_ = {**DEFAULT_EXIT, "stop_atr": DEFAULT_EXIT["stop_atr"] * WIDE.get(mk, 1.0)}
            if mk == "crypto":
                exit_["hold"] = 999  # wider stops need time: hold until the target, stop or day's end
            recipe = {"signals": [key], "need": 1, **exit_}
            ev = evaluate(m, recipe)
            methods.append({"id": f"{mk}:{key}", "name": name, "what": what, "family": family, "market": mk,
                            "by": "Methods classroom", "study": ev["study"], "exam": ev["exam"], "recipe": recipe})
    report["methods"] = methods
    from .scorecard import score as score_watchlist

    report["scorecard"] = {mk: score_watchlist(d, mk) for mk, d in data.items()}
    _write(report)
    # 2. Research classrooms.
    state = _load_state()
    classes = []
    for i, (key, name, theme, mk, pool, mode) in enumerate(CLASSROOMS):
        if mk not in markets:
            continue
        report["step"] = f"{name}: generation by generation"
        _write(report)
        c = run_class(markets[mk], key, name, pool, mode, state, generations, seed + i)
        c["theme"] = theme
        classes.append(c)
        report["classrooms"] = classes
        _write(report)
    ACADEMY_DIR.mkdir(parents=True, exist_ok=True)
    (ACADEMY_DIR / "classrooms.json").write_text(json.dumps(state), encoding="utf-8")
    # 3. Master Scorer: catalog methods + each classroom's top 3 inventions, ranked on the exam.
    entries = [dict(m) for m in methods]
    for c in classes:
        for s in c["students"][:3]:
            entries.append({"id": f"{c['key']}:{s['name']}", "name": f"{s['name']}'s method", "what": s["describe"],
                            "family": c["key"], "market": c["market"], "by": c["name"], "study": s["study"],
                            "exam": s["exam"], "recipe": s["recipe"]})
    board = master_score(entries)
    report["leaderboard"] = board
    report["recommended"] = [e["id"] for e in board if e["verdict"] == "Use"]
    report["promising"] = [e["id"] for e in board if e["grade"] == "B"]
    report["step"] = "Champion Locker: head-to-head duels"
    _write(report)
    try:
        report["locker"] = run_locker(markets, board)
    except Exception as e:  # the locker must never spoil the rest of the report
        log.exception("champion locker failed")
        report["locker_error"] = f"{type(e).__name__}: {e}"
    report.update(status="done", step="done", finished=datetime.now().isoformat(timespec="seconds"),
                  minutes=round((time.time() - t0) / 60, 1))
    _write(report)
    return report


# ---------------------------------------------------------------------------------------------
# Champion Locker: the best methods move in and go head to head on days none of them were picked on
# ---------------------------------------------------------------------------------------------

LOCKER_SIZE = 6        # champions per market
WARMUP_DAYS = 15       # the opening round: the latest sessions (already part of the exam, so only a warm-up)
K = 16.0               # rating change per duel


def _recipe_key(recipe: dict) -> str:
    return json.dumps(recipe, sort_keys=True, default=str)


def qualifies(e: dict) -> bool:
    """Good enough to enter: graded A, B or C on the exam with a real sample and a positive edge."""
    x = e["exam"]
    return (e.get("recipe") is not None and e.get("grade") in ("A", "B", "C") and x["trades"] >= 40
            and x["avg_r"] > 0 and x["t"] >= 0.5)


def daily_r(m: Market, recipe: dict) -> dict[str, float]:
    """A method's result per session, in R (0 on days it didn't trade)."""
    r, d = simulate(m, recipe)
    out: dict[str, float] = {}
    for x, day in zip(r, d):
        k = str(pd.Timestamp(day).date())
        out[k] = out.get(k, 0.0) + float(x)
    return out


def duel_table(champs: list[dict], days: list[str]) -> tuple[dict[str, float], dict[str, list[int]], list[dict]]:
    """Round-robin, one duel per pair per day (higher R that day wins; equal is a draw; a day
    neither traded is skipped). Ratings start at 1500 and move K x (result - expected)."""
    rating = {c["id"]: 1500.0 for c in champs}
    record = {c["id"]: [0, 0, 0] for c in champs}  # won, lost, drawn
    last: list[dict] = []
    for day in days:
        today = []
        for i, a in enumerate(champs):
            for b in champs[i + 1:]:
                ra, rb = a["daily"].get(day, 0.0), b["daily"].get(day, 0.0)
                if day not in a["daily"] and day not in b["daily"]:
                    continue
                sa = 0.5 if abs(ra - rb) < 1e-9 else (1.0 if ra > rb else 0.0)
                ea = 1 / (1 + 10 ** ((rating[b["id"]] - rating[a["id"]]) / 400))
                rating[a["id"]] += K * (sa - ea)
                rating[b["id"]] -= K * (sa - ea)
                if sa == 0.5:
                    record[a["id"]][2] += 1
                    record[b["id"]][2] += 1
                else:
                    w, l_ = (a, b) if sa == 1.0 else (b, a)
                    record[w["id"]][0] += 1
                    record[l_["id"]][1] += 1
                today.append({"day": day, "a": a["name"], "b": b["name"], "a_r": round(ra, 2), "b_r": round(rb, 2),
                              "winner": None if sa == 0.5 else (a["name"] if sa == 1.0 else b["name"])})
        if today:
            last = today
    return rating, record, last


def run_locker(markets: dict[str, "Market"], board: list[dict], folder: Path | None = None) -> dict:
    """Admit qualifying methods, score every champion on every session, and run the duels.

    * The season counts only sessions AFTER a champion moved in: nobody was picked on those days.
    * The warm-up round replays the latest sessions for everyone (they were part of the exam
      that picked them, so it's a preview, not proof).
    * When the locker is full, a better newcomer replaces the lowest-rated champion only once that
      champion has had 10 season days and is not making money; otherwise the newcomer waits on the bench.
    """
    folder = folder or ACADEMY_DIR
    path = folder / "locker.json"
    try:
        locker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        locker = {}
    out = {}
    for mk, m in markets.items():
        if mk == "crypto_swing":
            continue  # its methods compete in the crypto locker
        L = locker.setdefault(mk, {"champions": [], "history": []})
        today = str(pd.Timestamp(m.last_day).date())
        champs = L["champions"]
        have = {_recipe_key(c["recipe"]) for c in champs}
        bench, events = [], []
        for e in sorted((e for e in board if e["market"] == mk and qualifies(e)), key=lambda e: -e["score"]):
            sig = _recipe_key(e["recipe"])
            if sig in have:
                continue
            entry = {"id": e["id"], "name": e["name"].replace("'s method", ""), "what": e["what"], "by": e["by"],
                     "recipe": e["recipe"], "entered": today, "grade_at_entry": e["grade"],
                     "exam_at_entry": {k: e["exam"][k] for k in ("trades", "win_rate", "avg_r", "t", "pf")}}
            if len(champs) < LOCKER_SIZE:
                champs.append(entry)
                have.add(sig)
                events.append(f"{entry['name']} ({e['by']}) moved into the locker")
                continue
            ratings = L.get("ratings", {})
            weak = sorted(champs, key=lambda c: ratings.get(c["id"], 1500.0))
            out_ = next((c for c in weak if c.get("season_days", 0) >= 10 and c.get("season_r", 0.0) <= 0), None)
            if out_:
                champs.remove(out_)
                champs.append(entry)
                have.add(sig)
                events.append(f"{entry['name']} replaced {out_['name']}, who lost money over {out_['season_days']} season days")
            else:
                bench.append({"name": entry["name"], "by": e["by"], "grade": e["grade"], "exam": entry["exam_at_entry"]})
        for c in champs:
            on = markets.get("crypto_swing", m) if c["recipe"].get("swing") else m
            c["daily"] = daily_r(on, c["recipe"])
        all_days = sorted({d for c in champs for d in c["daily"]} | {str(pd.Timestamp(x).date()) for x in np.unique(m.day)})
        # season days: at least two champions were already in the locker (each duels only after moving in)
        season = [d for d in all_days if sum(1 for c in champs if d > c["entered"]) >= 2]

        def pairs_on(days):
            rating = {c["id"]: 1500.0 for c in champs}
            record = {c["id"]: [0, 0, 0] for c in champs}
            last = []
            for d in days:
                sub = [c for c in champs if d > c["entered"]]
                r_, rec, l_ = duel_table(sub, [d])
                for c in sub:  # carry the running rating across days
                    rating[c["id"]] += r_[c["id"]] - 1500.0
                    for j in range(3):
                        record[c["id"]][j] += rec[c["id"]][j]
                if l_:
                    last = l_
            return rating, record, last
        s_rating, s_record, s_last = pairs_on(season)
        warm = all_days[-WARMUP_DAYS:]
        w_rating, w_record, w_last = duel_table(champs, warm)
        rows = []
        for c in champs:
            sd = [d for d in all_days if d > c["entered"]]
            sr = [c["daily"].get(d, 0.0) for d in sd]
            c["season_days"], c["season_r"] = len(sd), round(sum(sr), 2)
            wr = [c["daily"].get(d, 0.0) for d in warm]
            rows.append({"id": c["id"], "name": c["name"], "what": c["what"], "by": c["by"], "entered": c["entered"],
                         "grade_at_entry": c["grade_at_entry"], "exam_at_entry": c["exam_at_entry"],
                         "season": {"days": len(sd), "total_r": round(sum(sr), 2),
                                    "winning_days": sum(1 for x in sr if x > 0), "losing_days": sum(1 for x in sr if x < 0),
                                    "rating": round(s_rating[c["id"]]), "record": s_record[c["id"]]},
                         "warmup": {"days": len(warm), "total_r": round(sum(wr), 2),
                                    "winning_days": sum(1 for x in wr if x > 0), "losing_days": sum(1 for x in wr if x < 0),
                                    "rating": round(w_rating[c["id"]]), "record": w_record[c["id"]],
                                    "curve": [round(float(v), 2) for v in np.cumsum(wr)]}})
        real_season = any(r["season"]["days"] >= 5 for r in rows) and len(season) >= 5
        key = (lambda r: (-r["season"]["rating"], -r["season"]["total_r"])) if real_season else \
              (lambda r: (-r["warmup"]["rating"], -r["warmup"]["total_r"]))
        rows.sort(key=key)
        L["ratings"] = {r["id"]: r["season"]["rating"] for r in rows}
        L["history"] = (L.get("history", []) + [{"date": today, "events": events}] if events else L.get("history", []))[-30:]
        for c in champs:
            c.pop("daily", None)
        out[mk] = {"champions": rows, "bench": bench[:5], "title_holder": rows[0]["name"] if rows else None,
                   "ranked_by": "season" if real_season else "warm-up", "season_days": len(season),
                   "last_duels": (s_last if real_season else w_last)[:15], "events": L["history"][-8:][::-1],
                   "note": "Champions duel every session: the higher R that day wins. The season counts only days "
                           "after a champion moved in, so nobody was picked on those days."}
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(locker, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return out


def latest() -> dict:
    try:
        rep = json.loads((ACADEMY_DIR / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "never"}
    return rep
