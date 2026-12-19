"""Consumer Pulse: what people are buying, and what they are paying attention to.

Three free lenses, each honest about what it can and can't tell you:

* Where money is flowing: how the companies people buy from are doing versus the
  whole market over 1 and 3 months (stock prices react to spending reports and
  earnings first, so they are a fast, daily read of consumer demand).
* What people are paying attention to: Wikipedia page views for products,
  brands and topics; a jump in reading usually comes before or with a buying craze.
* The official picture (with a free FRED key): retail sales, consumer sentiment,
  the saving rate and card delinquencies.

None of this trades by itself; it tells the heroes which themes are hot or cooling.
"""

from __future__ import annotations

import logging
import math

import numpy as np
import pandas as pd

from .sources import SourceError, Sources

log = logging.getLogger(__name__)

SPENDING = {  # theme: tickers that live off it
    "Online shopping": ["AMZN", "SHOP", "EBAY"],
    "Bargain & warehouse": ["WMT", "COST", "DG"],
    "Eating out": ["MCD", "SBUX", "CMG"],
    "Travel": ["BKNG", "DAL", "MAR"],
    "Home improvement": ["HD", "LOW"],
    "Clothes & shoes": ["NKE", "TJX", "LULU"],
    "Gadgets & tech": ["AAPL", "BBY"],
    "Entertainment & streaming": ["NFLX", "DIS"],
    "Cars": ["TSLA", "GM", "F"],
    "Beauty & self-care": ["ULTA", "ELF"],
}
BENCH = "SPY"
ATTENTION = {  # Wikipedia article: (shown as, related ticker)
    "Nvidia": ("Nvidia / AI chips", "NVDA"),
    "ChatGPT": ("AI chatbots", "MSFT"),
    "Tesla,_Inc.": ("Tesla", "TSLA"),
    "IPhone": ("iPhone", "AAPL"),
    "Nintendo_Switch_2": ("Nintendo Switch 2", "NTDOY"),
    "Costco": ("Costco", "COST"),
    "Walmart": ("Walmart", "WMT"),
    "Temu": ("Temu", "PDD"),
    "Shein": ("Shein", None),
    "Bitcoin": ("Bitcoin", "IBIT"),
    "Semaglutide": ("Weight-loss drugs (GLP-1)", "NVO"),
    "Taylor_Swift": ("Taylor Swift (concerts)", "LYV"),
    "Netflix": ("Netflix", "NFLX"),
    "Labubu": ("Labubu collectibles", None),
}
OFFICIAL = {
    "RSAFS": ("Retail sales", "yoy", +1),
    "UMCSENT": ("Consumer sentiment", "level", +1),
    "PSAVERT": ("Personal saving rate", "level", 0),
    "DRCCLACBS": ("Credit card delinquency rate", "level", -1),
    "REVOLSL": ("Credit card balances", "yoy", 0),
}


def _ret(c: pd.Series, n: int) -> float:
    return float(c.iloc[-1] / c.iloc[-1 - n] - 1) if len(c) > n else float("nan")


def _r(x: float, nd: int = 2) -> float | None:
    return round(float(x), nd) if x is not None and math.isfinite(x) else None


def spending_flows(src: Sources) -> tuple[list[dict], list[str]]:
    missing = []
    try:
        bench = src.daily(BENCH, years=1)["adjclose"]
    except SourceError:
        return [], [BENCH]
    b1, b3 = _ret(bench, 21), _ret(bench, 63)
    themes = []
    for theme, tickers in SPENDING.items():
        rel1, rel3, members = [], [], []
        for t in tickers:
            try:
                c = src.daily(t, years=1)["adjclose"]
            except SourceError:
                missing.append(t)
                continue
            r1, r3 = _ret(c, 21) - b1, _ret(c, 63) - b3
            rel1.append(r1)
            rel3.append(r3)
            members.append({"symbol": t, "rel_1m": _r(100 * r1), "chg_1m": _r(100 * _ret(c, 21)),
                            "spark": [round(float(v), 2) for v in c.iloc[-63:].values[::3]]})
        if not members:
            continue
        m1, m3 = float(np.nanmean(rel1)), float(np.nanmean(rel3))
        trend = "heating up" if m1 > 0.02 and m1 > m3 / 3 else "cooling" if m1 < -0.02 else "steady"
        themes.append({"theme": theme, "rel_1m": _r(100 * m1), "rel_3m": _r(100 * m3), "trend": trend,
                       "members": members})
    themes.sort(key=lambda x: -(x["rel_1m"] or -999))
    return themes, missing


def attention(src: Sources) -> tuple[list[dict], list[str]]:
    out, missing = [], []
    for art, (label, ticker) in ATTENTION.items():
        try:
            v = src.pageviews(art, days=70)
        except SourceError:
            missing.append(label)
            continue
        if len(v) < 35:
            continue
        recent, base = float(v.iloc[-7:].mean()), float(v.iloc[-35:-7].mean())
        surge = recent / base - 1 if base > 0 else 0.0
        out.append({"topic": label, "ticker": ticker, "daily_readers": int(recent), "surge_pct": _r(100 * surge, 1),
                    "spark": [int(x) for x in v.iloc[-42:].values]})
    out.sort(key=lambda x: -(x["surge_pct"] or 0))
    return out, missing


def official(src: Sources) -> list[dict]:
    if not src.has_fred:
        return []
    out = []
    for sid, (label, how, good) in OFFICIAL.items():
        try:
            s = src.fred(sid, years=6)
        except SourceError:
            continue
        if len(s) < 14:
            continue
        val = 100 * (s.iloc[-1] / s.iloc[-13] - 1) if how == "yoy" else s.iloc[-1]
        prev = 100 * (s.iloc[-2] / s.iloc[-14] - 1) if how == "yoy" else s.iloc[-2]
        out.append({"series": sid, "label": label, "value": _r(val), "unit": "% vs last year" if how == "yoy" else "",
                    "change": _r(val - prev), "good_when": good, "date": str(s.index[-1].date()),
                    "spark": [round(float(x), 2) for x in s.iloc[-36:].values]})
    return out


def headline(themes: list[dict], att: list[dict]) -> list[str]:
    lines = []
    hot = [t["theme"] for t in themes if t["trend"] == "heating up"][:3]
    cold = [t["theme"] for t in themes if t["trend"] == "cooling"][-3:]
    if hot:
        lines.append("Money is moving toward " + ", ".join(hot).lower() + ".")
    if cold:
        lines.append("Spending looks weaker in " + ", ".join(cold).lower() + ".")
    buzz = [a["topic"] for a in att if (a["surge_pct"] or 0) > 25][:3]
    if buzz:
        lines.append("Attention is surging for " + ", ".join(buzz) + ".")
    return lines or ["No strong shifts in spending or attention right now."]


def consumer_pulse(src: Sources) -> dict:
    themes, miss1 = spending_flows(src)
    att, miss2 = attention(src)
    offline = not themes and not att
    return {"themes": themes, "attention": att, "official": official(src), "official_data": src.has_fred,
            "headline": headline(themes, att), "missing": miss1 + miss2, "offline": offline}


def gemini_prompt(pulse: dict) -> str:
    themes = ", ".join(f"{t['theme']} ({t['rel_1m']:+.1f}% vs market)" for t in pulse["themes"][:6]
                       if t["rel_1m"] is not None)
    buzz = ", ".join(f"{a['topic']} ({a['surge_pct']:+.0f}% readers)" for a in pulse["attention"][:6]
                     if a["surge_pct"] is not None)
    return f"""You are a consumer-trends analyst for a stock trading desk. Using recent news, describe in \
plain English what US consumers are buying right now, what they are cutting back on, and what products or \
topics are capturing their attention. Our data shows: spending themes {themes or 'n/a'}; attention {buzz or 'n/a'}.
Answer in at most 6 short bullet points, each ending with the US stock tickers most exposed. No advice to buy \
or sell; facts and trends only."""
