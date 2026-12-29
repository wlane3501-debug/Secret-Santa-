"""Hourly crypto for the Academy: slower charts, trades that last hours to days, cash when falling.

Five-minute crypto trades can't pay Alpaca's fee (about 0.6% a round trip against a typical
0.27% move per bar). On hourly bars, held for hours to days, a trade aims for moves of several
percent, so the fee is a small slice. Three rules keep it honest:

* Long only (Alpaca can't short crypto). The "stay out when falling" filter, on by default,
  only buys a coin trading above its own 20-day average; otherwise the method sits in cash.
* Limit orders: entries and exits are costed at a maker-style fee plus a little slippage
  (COST_SIDE), not the full taker fee. Fills are still assumed at the next hour's open, and a
  stop that the price gaps through fills at the worse open.
* A cooldown between trades in the same coin keeps it to a few trades a week, not dozens a day.

Results are in R like the rest of the Academy: one R is what a trade risked, after costs.
"""

from __future__ import annotations

import json
import random

import numpy as np
import pandas as pd

COST_SIDE = 0.0020  # per side: ~0.15% limit-order fee + 0.05% slippage
WARMUP = 480        # hours of history before a coin may trade (its 20-day average needs them)

# key: (name, what it does)
SWING: dict[str, tuple[str, str]] = {
    "trend_cross": ("Trend turn", "Buy when the 12-hour average crosses above the 50-hour average"),
    "breakout_24h": ("1-day breakout", "Buy a close above the last 24 hours' high"),
    "breakout_3d": ("3-day breakout", "Buy a close above the last 3 days' high"),
    "dip_uptrend": ("Dip in an uptrend", "Buy RSI under 35 while the coin is above its 20-day average"),
    "momentum_24h": ("Day momentum", "Buy a 24-hour rise 1.5x bigger than usual"),
    "rsi_turn": ("Oversold turn", "Buy RSI turning back up through 30"),
    "volume_breakout": ("Breakout on volume", "Buy a 1-day breakout on twice the usual volume"),
    "slow_turn": ("Slow trend turn", "Buy when the 50-hour average crosses above the 20-day average"),
}

DEFAULT = {"stop_atr": 3.0, "rr": 2.0, "hold": 48, "trend_filter": True, "cooldown": 48, "swing": True}


def to_hourly(df: pd.DataFrame) -> pd.DataFrame:
    h = df.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return h.dropna(subset=["open", "close"])


class SwingMarket:
    """All coins' hourly bars in one set of arrays, with each coin's last row marked."""

    name = "crypto_swing"
    label = "crypto"  # reported as crypto alongside the 5-minute results

    def __init__(self, data: dict[str, pd.DataFrame]):
        frames = []
        for sym, df in data.items():
            h = to_hourly(df)
            if len(h) < WARMUP + 200:
                continue
            c, hi, lo = h["close"], h["high"], h["low"]
            prev = c.shift(1)
            tr = pd.concat([hi - lo, (hi - prev).abs(), (lo - prev).abs()], axis=1).max(axis=1)
            h["atr"] = tr.rolling(14).mean()
            h["ema12"], h["ema50"] = c.ewm(span=12, adjust=False).mean(), c.ewm(span=50, adjust=False).mean()
            h["sma20d"] = c.rolling(480).mean()
            d = c.diff()
            up, dn = d.clip(lower=0).rolling(14).mean(), (-d.clip(upper=0)).rolling(14).mean()
            h["rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
            h["hi24"], h["hi72"] = hi.rolling(24).max().shift(1), hi.rolling(72).max().shift(1)
            h["ret24"] = c / c.shift(24) - 1
            h["ret24_sd"] = h["ret24"].rolling(480).std()
            h["vol_avg"] = h["volume"].rolling(24 * 7).mean().shift(1)
            h["sym"] = sym
            frames.append(h)
        if not frames:
            raise ValueError("no usable crypto data for hourly bars")
        F = pd.concat(frames)
        self.F, self.n = F, len(F)
        col = lambda k: F[k].to_numpy(dtype=float)
        self.o, self.h, self.l, self.c, self.atr = col("open"), col("high"), col("low"), col("close"), np.nan_to_num(col("atr"))
        codes, _ = pd.factorize(F["sym"])
        idx = np.arange(self.n)
        self.end = pd.Series(idx).groupby(codes).transform("max").to_numpy()
        self.pos = pd.Series(idx).groupby(codes).cumcount().to_numpy()  # hours since the coin's first bar
        self.day = F.index.normalize().tz_localize(None).to_numpy() if F.index.tz is not None else F.index.normalize().to_numpy()
        days = np.sort(np.unique(self.day))
        self.mid, self.first_day, self.last_day = days[len(days) // 2], days[0], days[-1]
        self.n_symbols = F["sym"].nunique()
        self._sig: dict[str, np.ndarray] = {}

    def x(self, k: str) -> np.ndarray:
        return self.F[k].to_numpy(dtype=float)

    def signal(self, key: str) -> np.ndarray:
        if key in self._sig:
            return self._sig[key]
        c, x = self.c, self.x
        same = np.r_[False, self.end[:-1] == self.end[1:]]  # the previous row is the same coin

        def cross_up(a, b):
            pa, pb = np.r_[np.nan, a[:-1]], np.r_[np.nan, b[:-1]]
            return (a > b) & (pa <= pb) & same

        if key == "trend_cross":
            s = cross_up(x("ema12"), x("ema50"))
        elif key == "breakout_24h":
            s = c > x("hi24")
        elif key == "breakout_3d":
            s = c > x("hi72")
        elif key == "dip_uptrend":
            s = (x("rsi") < 35) & (c > x("sma20d"))
        elif key == "momentum_24h":
            s = x("ret24") > 1.5 * x("ret24_sd")
        elif key == "rsi_turn":
            s = cross_up(x("rsi"), np.full(self.n, 30.0))
        elif key == "volume_breakout":
            s = (c > x("hi24")) & (x("volume") > 2 * x("vol_avg"))
        elif key == "slow_turn":
            s = cross_up(x("ema50"), x("sma20d"))
        else:
            raise KeyError(key)
        self._sig[key] = np.nan_to_num(s.astype(float)).astype(np.int8)
        return self._sig[key]

    def simulate(self, recipe: dict) -> tuple[np.ndarray, np.ndarray]:
        sigs = [self.signal(k) for k in recipe["signals"]]
        need = min(recipe.get("need", 1), len(sigs))
        s = (np.sum(sigs, axis=0) >= need) if len(sigs) > 1 else sigs[0].astype(bool)
        if recipe.get("trend_filter", True):
            s = s & (self.c > np.nan_to_num(self.x("sma20d"), nan=np.inf))
        s = s & (self.pos >= WARMUP) & (self.atr > 0)
        stop_atr, rr = float(recipe.get("stop_atr", 3.0)), float(recipe.get("rr", 2.0))
        hold, cool = int(recipe.get("hold", 48)), int(recipe.get("cooldown", 48))
        o, h, l, c, end = self.o, self.h, self.l, self.c, self.end
        rs, days, free_from = [], [], -1
        for i in np.flatnonzero(s):
            if i < free_from or i + 1 > end[i]:
                continue
            e, dist = o[i + 1], stop_atr * self.atr[i]
            if e <= 0 or dist <= 0:
                continue
            stop, tgt = e - dist, e + rr * dist
            last = min(end[i], i + hold)
            lo_, hi_ = l[i + 1:last + 1], h[i + 1:last + 1]
            hs, ht = lo_ <= stop, hi_ >= tgt
            js = int(np.argmax(hs)) if hs.any() else 10**9
            jt = int(np.argmax(ht)) if ht.any() else 10**9
            if js == 10**9 and jt == 10**9:
                j, x_ = last - (i + 1), c[last]
            elif js <= jt:  # the stop wins ties; a gap through it fills at the worse open
                j = js
                x_ = min(stop, o[i + 1 + j]) if j > 0 else stop
            else:
                j, x_ = jt, tgt
            rs.append((x_ - e) / dist - COST_SIDE * (e + x_) / dist)
            days.append(self.day[i])
            free_from = i + 1 + j + cool
        return np.asarray(rs, dtype=float), np.asarray(days, dtype="datetime64[ns]")


# -- recipes for the classroom ------------------------------------------------------------------

def random_recipe(rng: random.Random, pool: list[str]) -> dict:
    sigs = rng.sample(pool, min(rng.choice([1, 1, 2, 2, 3]), len(pool)))
    return {"signals": sigs, "need": rng.randint(1, len(sigs)), "stop_atr": rng.choice([1.5, 2.0, 3.0, 4.0, 5.0]),
            "rr": rng.choice([1.0, 1.5, 2.0, 3.0, 4.0]), "hold": rng.choice([12, 24, 48, 96, 168]),
            "trend_filter": rng.random() < 0.8, "cooldown": rng.choice([12, 24, 48, 96]), "swing": True}


def mutate(rng: random.Random, r: dict, pool: list[str]) -> dict:
    r = json.loads(json.dumps(r))
    for _ in range(rng.randint(1, 3)):
        k = rng.choice(["signals", "signals", "need", "stop_atr", "rr", "hold", "trend_filter", "cooldown"])
        if k == "signals":
            extra = [s for s in pool if s not in r["signals"]]
            if len(r["signals"]) > 1 and rng.random() < 0.4:
                r["signals"].remove(rng.choice(r["signals"]))
            elif extra and len(r["signals"]) < 3:
                r["signals"].append(rng.choice(extra))
            elif extra:
                r["signals"][rng.randrange(len(r["signals"]))] = rng.choice(extra)
        elif k == "need":
            r["need"] = rng.randint(1, len(r["signals"]))
        elif k in ("stop_atr", "rr"):
            r[k] = round(min(6.0, max(1.0, r.get(k, 2.0) * rng.choice([0.75, 0.85, 1.15, 1.3]))), 2)
        elif k == "hold":
            r[k] = rng.choice([12, 24, 48, 96, 168])
        elif k == "trend_filter":
            r[k] = not r.get(k, True)
        elif k == "cooldown":
            r[k] = rng.choice([12, 24, 48, 96])
        r["need"] = min(r.get("need", 1), len(r["signals"]))
    r["swing"] = True
    return r


def crossover(rng: random.Random, a: dict, b: dict) -> dict:
    c = {k: (a if rng.random() < 0.5 else b).get(k) for k in set(a) | set(b)}
    sigs = list(dict.fromkeys(a["signals"] + b["signals"]))
    c["signals"] = rng.sample(sigs, min(len(sigs), rng.randint(1, 3)))
    c["need"] = min(c.get("need") or 1, len(c["signals"]))
    c["swing"] = True
    return c


def describe(r: dict) -> str:
    names = [SWING[s][0] for s in r["signals"]]
    what = names[0] if len(names) == 1 else (" + ".join(names) + " (all must agree)" if r.get("need", 1) >= len(names)
                                             else f"{r.get('need', 1)} of: " + ", ".join(names))
    bits = [what, "hourly chart"]
    if r.get("trend_filter", True):
        bits.append("cash when the coin is below its 20-day average")
    hold = int(r.get("hold", 48))
    bits.append(f"stop {r.get('stop_atr', 3.0)} ATR, target {r.get('rr', 2.0)}R, hold up to "
                + (f"{hold // 24} days" if hold >= 48 else f"{hold} hours"))
    bits.append(f"{r.get('cooldown', 48)} h between trades in a coin")
    return "; ".join(bits)
