"""Housing Watch: a housing-stress gauge and a paper "bet against housing" playbook.

The gauge blends market signals that have historically turned before and during
housing busts (home-builder stocks falling, mortgage lenders weakening, rates
climbing, REITs sliding) with official data when a free FRED key is set
(mortgage rates, starts, permits, supply, prices, delinquencies). Each signal is
scored 0-100 by where today sits in ITS OWN history up to that day (no peeking),
and the gauge is their average.

The playbook only ever trades on paper. When the gauge stays high it "bets
against housing" two ways and tracks both:
* short home builders (ITB): needs a margin account (at least $2,000);
* an inverse real-estate ETF (SRS, 2x daily): works in a cash account, but
  leveraged inverse ETFs lose value over time in choppy markets.
Decisions use the close and take effect the next day. Official monthly data is
delayed 45 days to match when it is actually published.
"""

from __future__ import annotations

import logging
import math

import numpy as np
import pandas as pd

from .sources import SourceError, Sources

log = logging.getLogger(__name__)

MARKET = {
    "ITB": "Home builders",
    "REM": "Mortgage lenders",
    "VNQ": "Real-estate stocks (REITs)",
    "^TNX": "10-year Treasury yield",
    "SPY": "S&P 500",
    "SRS": "Inverse real estate (2x)",
}
FRED = {  # id: (label, direction that means stress, transform)
    "MORTGAGE30US": ("30-year mortgage rate", +1, "change"),
    "HOUST": ("Housing starts", -1, "yoy"),
    "PERMIT": ("Building permits", -1, "yoy"),
    "MSACSR": ("Months of unsold new homes", +1, "level"),
    "CSUSHPISA": ("Home prices (Case-Shiller)", -1, "yoy"),
    "DRSFRMACBS": ("Mortgage delinquency rate", +1, "level"),
    "HSN1F": ("New home sales", -1, "yoy"),
}
PUBLICATION_LAG_DAYS = 45
LEVELS = [(0, "Calm", "good"), (45, "Watch", "warning"), (60, "Warning", "serious"), (75, "Crash risk", "critical")]
ENTER, EXIT, CONFIRM_DAYS, STOP = 65.0, 50.0, 5, 0.15
EPISODES = [("Housing bust", "2007-01-01", "2009-03-31"), ("COVID shock", "2020-02-01", "2020-04-30"),
            ("Rate shock", "2022-01-01", "2022-10-31")]
PLAYBOOK = [
    {"how": "Short home-builder stocks or ETFs (ITB, XHB)", "account": "Margin account, $2,000+",
     "risk": "Losses are unlimited if prices rise; borrowing fees apply."},
    {"how": "Buy an inverse real-estate ETF (SRS)", "account": "Works in a cash account",
     "risk": "Leveraged and reset daily: loses value in choppy markets even if housing drifts lower."},
    {"how": "Buy put options on home builders or REITs", "account": "Options approval needed",
     "risk": "Puts expire; you can be right about the crash and still lose if it comes late."},
    {"how": "Sell or avoid housing-sensitive stocks you own", "account": "Any account",
     "risk": "The cheapest protection: you miss gains if housing holds up."},
]


def _level(x: float) -> tuple[str, str]:
    name, tone = LEVELS[0][1], LEVELS[0][2]
    for lo, n, t in LEVELS:
        if x >= lo:
            name, tone = n, t
    return name, tone


def causal_pct(s: pd.Series, min_obs: int = 252) -> pd.Series:
    """Percentile of each value within the history up to and including that day."""
    s = s.dropna()
    r = s.expanding(min_periods=min_obs).rank(pct=True)
    return r * 100


def market_components(px: dict[str, pd.DataFrame]) -> dict[str, tuple[str, pd.Series]]:
    c = {}
    if "ITB" in px:
        itb = px["ITB"]["adjclose"]
        c["builders_drawdown"] = ("Home builders below their 1-year high", -(itb / itb.rolling(252, 1).max() - 1))
        if "SPY" in px:
            spy = px["SPY"]["adjclose"].reindex(itb.index).ffill()
            c["builders_vs_market"] = ("Home builders lagging the market (3 mo)",
                                       -(itb.pct_change(63) - spy.pct_change(63)))
    if "^TNX" in px:
        tnx = px["^TNX"]["close"]
        c["rates_up"] = ("Rates rising (10-yr yield, 6 mo change)", tnx - tnx.shift(126))
    if "REM" in px:
        c["lenders"] = ("Mortgage lenders falling (3 mo)", -px["REM"]["adjclose"].pct_change(63))
    if "VNQ" in px:
        c["reits"] = ("Real-estate stocks falling (6 mo)", -px["VNQ"]["adjclose"].pct_change(126))
    return c


def fred_components(src: Sources) -> dict[str, tuple[str, pd.Series]]:
    out = {}
    if not src.has_fred:
        return out
    for sid, (label, direction, how) in FRED.items():
        try:
            s = src.fred(sid)
        except SourceError as e:
            log.info("FRED %s unavailable: %s", sid, e)
            continue
        if how == "yoy":
            s = s.pct_change(12)  # monthly series
        elif how == "change":
            s = s - s.shift(52)
        s = direction * s
        s.index = s.index + pd.Timedelta(days=PUBLICATION_LAG_DAYS)  # when it was actually known
        out[f"fred_{sid}"] = (label, s)
    return out


def stress_index(components: dict[str, tuple[str, pd.Series]], index: pd.DatetimeIndex) -> tuple[pd.Series, dict]:
    pcts = {}
    for k, (_, s) in components.items():
        p = causal_pct(s.reindex(s.index.union(index)).ffill().reindex(index) if k.startswith("fred_") else s)
        pcts[k] = p.reindex(index).ffill()
    frame = pd.DataFrame(pcts)
    return frame.mean(axis=1, skipna=True), pcts


def playbook_replay(idx: pd.Series, px: dict[str, pd.DataFrame], start_cash: float = 1000.0,
                    trend_filter: bool = True) -> dict:
    """Paper-trade the bet-against-housing rules over all available history.

    With trend_filter, a bet is only on while home builders also trade below their
    200-day average: stress alone was early and costly on real 2006-2026 data."""
    itb_px = px["ITB"]["adjclose"]
    downtrend = (itb_px < itb_px.rolling(200, min_periods=200).mean()).reindex(idx.index).fillna(False)
    itb_ret = px["ITB"]["adjclose"].pct_change().reindex(idx.index).fillna(0.0)
    srs_ret = (px["SRS"]["adjclose"].pct_change().reindex(idx.index) if "SRS" in px else
               pd.Series(np.nan, index=idx.index))
    legs = {
        "short_builders": {"label": "Short home builders (margin)", "ret": -itb_ret - 0.01 / 252},
        "inverse_etf": {"label": "Inverse real-estate ETF (cash account)", "ret": srs_ret},
    }
    on, streak, cooldown = False, 0, 0
    states = []
    for ts, x in idx.items():
        if math.isnan(x):
            states.append(False)
            continue
        streak = streak + 1 if x >= ENTER else 0
        if cooldown:
            cooldown -= 1
        trend_ok = bool(downtrend.loc[ts]) or not trend_filter
        if not on and streak >= CONFIRM_DAYS and not cooldown and trend_ok:
            on = True
        elif on and (x < EXIT or not trend_ok):
            on = False
        states.append(on)
    signal = pd.Series(states, index=idx.index)
    held = signal.shift(1, fill_value=False)  # decided at the close, held from the next day

    out = {}
    for key, leg in legs.items():
        r = leg["ret"]
        eq, cash, in_pos, entry_eq, trades, cool = [], start_cash, False, 0.0, [], 0
        entry_t = None
        for ts in idx.index:
            want = bool(held.loc[ts]) and not math.isnan(r.loc[ts]) and cool == 0
            if cool:
                cool -= 1
            if want and not in_pos:
                in_pos, entry_eq, entry_t = True, cash, ts
                cash *= 1 - 5 / 1e4
            if in_pos:
                cash *= 1 + float(r.loc[ts])
                stopped = cash <= entry_eq * (1 - STOP)
                if stopped or not want:
                    cash *= 1 - 5 / 1e4
                    trades.append({"entry": str(entry_t.date()), "exit": str(ts.date()),
                                   "return_pct": round(100 * (cash / entry_eq - 1), 2),
                                   "reason": "stop-loss" if stopped else "all clear"})
                    cool = 20 if stopped else 0
                    in_pos = False
            eq.append(cash)
        curve = pd.Series(eq, index=idx.index)
        open_pos = None
        if in_pos:
            open_pos = {"since": str(entry_t.date()), "return_pct": round(100 * (cash / entry_eq - 1), 2)}
        episodes = []
        for name, a, b in EPISODES:
            part = curve[(curve.index >= a) & (curve.index <= b)]
            if len(part) > 5 and not np.isnan(r[(r.index >= a) & (r.index <= b)]).all():
                episodes.append({"name": name, "return_pct": round(float(100 * (part.iloc[-1] / part.iloc[0] - 1)), 1)})
        out[key] = {"label": leg["label"], "end": round(float(curve.iloc[-1]), 2),
                    "return_pct": round(100 * (curve.iloc[-1] / start_cash - 1), 1),
                    "trades": trades[-12:], "n_trades": len(trades),
                    "win_rate": round(100 * sum(t["return_pct"] > 0 for t in trades) / len(trades), 1) if trades else None,
                    "open": open_pos, "episodes": episodes,
                    "curve": [(str(t.date()), round(float(v), 2)) for t, v in curve.resample("W").last().dropna().items()]}
    itb = px["ITB"]["adjclose"].reindex(idx.index).ffill()
    out["buy_hold_builders"] = {"label": "Buy and hold home builders",
                                "curve": [(str(t.date()), round(float(start_cash * v / itb.dropna().iloc[0]), 2))
                                          for t, v in itb.resample("W").last().dropna().items()]}
    out["signal_days"] = int(signal.sum())
    out["signal_on"] = bool(signal.iloc[-1]) if len(signal) else False
    return out


def sample_prices(seed: int = 7) -> dict[str, pd.DataFrame]:
    """Offline stand-in with a 2007-style bust, so the page still works without internet."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2006-01-02", pd.Timestamp.today().normalize())
    n = len(idx)
    t = np.arange(n)
    bust = (t > 300) & (t < 1100)
    out = {}
    for sym, beta, base in [("ITB", 1.6, 30), ("REM", 1.3, 20), ("VNQ", 1.0, 60), ("SPY", 0.6, 120)]:
        drift = np.where(bust, -0.0012 * beta, 0.0004)
        r = drift + rng.normal(0, 0.012 * beta, n)
        p = base * np.exp(np.cumsum(r))
        out[sym] = pd.DataFrame({"open": p, "high": p, "low": p, "close": p, "adjclose": p}, index=idx)
    y = 4 + np.cumsum(rng.normal(0, 0.03, n)) + np.where(bust, -0.002 * (t - 300), 0).clip(-2, 0)
    out["^TNX"] = pd.DataFrame({"close": y, "adjclose": y}, index=idx)
    itb = out["ITB"]["close"].pct_change().fillna(0).values
    srs = 50 * np.exp(np.cumsum(-2 * itb - 0.0002))
    out["SRS"] = pd.DataFrame({"close": srs, "adjclose": srs}, index=idx)
    return out


def housing_watch(src: Sources) -> dict:
    px, missing = {}, []
    for sym in MARKET:
        try:
            px[sym] = src.daily(sym, years=20)
        except SourceError as e:
            missing.append(sym)
            log.info("housing: %s unavailable (%s)", sym, e)
    sample = "ITB" not in px
    if sample:
        px = sample_prices()
    comps = market_components(px)
    comps.update(fred_components(src))
    index = px["ITB"].index
    idx, pcts = stress_index(comps, index)
    idx = idx.dropna()
    now = float(idx.iloc[-1]) if len(idx) else float("nan")
    name, tone = _level(now) if not math.isnan(now) else ("Unknown", "warning")
    replay = playbook_replay(idx, px) if len(idx) > 300 else {}
    week_ago = float(idx.iloc[-6]) if len(idx) > 6 else now
    drivers = []
    for k, (label, raw) in comps.items():
        p = pcts[k].dropna()
        if len(p):
            drivers.append({"key": k, "label": label, "score": round(float(p.iloc[-1]), 1),
                            "official": k.startswith("fred_")})
    drivers.sort(key=lambda d: -d["score"])
    snaps = {}
    for sym, df in px.items():
        c = df["close"].dropna()
        if len(c) > 260:
            snaps[sym] = {"name": MARKET.get(sym, sym), "last": round(float(c.iloc[-1]), 2),
                          "chg_1m": round(100 * float(c.iloc[-1] / c.iloc[-22] - 1), 2),
                          "chg_1y": round(100 * float(c.iloc[-1] / c.iloc[-253] - 1), 2),
                          "spark": [round(float(v), 2) for v in c.iloc[-126:].values[::3]]}
    return {
        "sample": sample, "missing": missing, "official_data": src.has_fred,
        "as_of": str(idx.index[-1].date()) if len(idx) else None,
        "index": round(now, 1) if not math.isnan(now) else None, "week_change": round(now - week_ago, 1),
        "level": name, "tone": tone, "enter_at": ENTER, "exit_at": EXIT,
        "history": [(str(t.date()), round(float(v), 1)) for t, v in idx.resample("W").last().dropna().items()],
        "drivers": drivers, "market": snaps, "playbook": PLAYBOOK, "replay": replay,
        "levels": [{"from": lo, "name": n, "tone": t} for lo, n, t in LEVELS],
    }
