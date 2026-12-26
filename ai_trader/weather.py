"""Market weather: a daily read of the bond, credit, currency and volatility markets that can
stop the stock desk from buying into trouble.

The idea (seen in pro cross-asset dashboards): stocks rarely fall alone. When junk-bond spreads
widen while stocks still rise ("credit divergence"), when the fear gauge spikes, when the yen jumps
(carry trades unwinding) or real rates squeeze, breakouts tend to fail. On those days the desk
skips new long trades, and trades smaller on merely shaky days.

All data is free and keyless from FRED (Federal Reserve Bank of St. Louis) and only yesterday's
values are used for today's decision, so the backtest can't peek ahead.
"""

from __future__ import annotations

import io
import logging
import time
from pathlib import Path

import pandas as pd
import requests

from .sources import USER_AGENT, Cache

log = logging.getLogger(__name__)

SERIES = {
    "hy_oas": "BAMLH0A0HYM2",   # junk-bond spread over Treasuries, %
    "curve": "T10Y2Y",          # 10-year minus 2-year Treasury yield, %
    "real10": "DFII10",         # 10-year real (inflation-protected) yield, %
    "vix": "VIXCLS",            # S&P 500 fear gauge
    "usdjpy": "DEXJPUS",        # yen per dollar
    "sp500": "SP500",
    "fed_assets": "WALCL",      # Fed balance sheet, $M (weekly)
    "tga": "WTREGEN",           # Treasury's cash account, $M (weekly)
    "rrp": "RRPONTSYD",         # reverse repo, $B (daily)
}


def fetch_series(name: str, http: requests.Session | None = None, cache: Cache | None = None,
                 ttl: float = 6 * 3600) -> pd.Series:
    cache = cache or Cache()
    key = f"fredcsv:{name}"
    hit = cache.get(key, ttl)
    if hit is None:
        http = http or requests.Session()
        try:
            r = http.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": name},
                         headers={"User-Agent": USER_AGENT}, timeout=25)
            r.raise_for_status()
            hit = r.text
            cache.put(key, hit)
        except requests.RequestException as e:
            hit = cache.stale(key)
            if hit is None:
                raise
            log.warning("FRED %s unreachable (%s); using the last saved copy", name, e)
    df = pd.read_csv(io.StringIO(hit))
    df.columns = ["date", "value"]
    s = pd.to_numeric(df["value"], errors="coerce")
    s.index = pd.to_datetime(df["date"])
    return s.dropna()


def load_all(**kw) -> dict[str, pd.Series]:
    out = {}
    for k, sid in SERIES.items():
        try:
            out[k] = fetch_series(sid, **kw)
        except Exception as e:
            log.warning("market weather: %s unavailable: %s", sid, e)
    return out


def weather_table(series: dict[str, pd.Series]) -> pd.DataFrame:
    """One row per day of the conditions as known at that day's close."""
    df = pd.DataFrame({k: v for k, v in series.items()}).sort_index().ffill()
    out = pd.DataFrame(index=df.index)

    def chg(col, n):
        return df[col] - df[col].shift(n) if col in df else pd.Series(0.0, index=df.index)

    def pch(col, n):
        return df[col] / df[col].shift(n) - 1 if col in df else pd.Series(0.0, index=df.index)

    credit_widen = chg("hy_oas", 5) >= 0.20
    out["credit_divergence"] = credit_widen & (pch("sp500", 5) > 0)
    out["credit_widening"] = credit_widen
    vix = df["vix"] if "vix" in df else pd.Series(0.0, index=df.index)
    out["vix_storm"] = (vix >= 25) | (pch("vix", 5) >= 0.25)
    out["real_rate_squeeze"] = chg("real10", 5) >= 0.15
    out["yen_unwind"] = pch("usdjpy", 5) <= -0.025
    if {"fed_assets", "tga", "rrp"} <= set(df):
        net = df["fed_assets"] - df["tga"] - df["rrp"] * 1000
        out["net_liquidity_t"] = net / 1e6
        out["liquidity_drain"] = net / net.shift(20) - 1 <= -0.015
    else:
        out["net_liquidity_t"] = float("nan")
        out["liquidity_drain"] = False
    for col in ("vix", "hy_oas", "curve", "real10", "usdjpy"):
        out[col] = df[col] if col in df else float("nan")
    out["block_longs"] = out.credit_divergence | out.vix_storm | out.yen_unwind | (credit_widen & out.real_rate_squeeze)
    shaky = out.real_rate_squeeze | out.liquidity_drain | credit_widen
    out["size_mult"] = 1.0
    out.loc[shaky & ~out.block_longs, "size_mult"] = 0.5
    out["state"] = "risk-on"
    out.loc[shaky, "state"] = "neutral"
    out.loc[out.block_longs, "state"] = "risk-off"
    return out.fillna({"credit_divergence": False, "vix_storm": False, "yen_unwind": False}).astype(
        {"block_longs": bool, "credit_divergence": bool, "vix_storm": bool, "yen_unwind": bool})


REASONS = {"credit_divergence": "credit divergence (junk-bond spreads widening while stocks rise)",
           "vix_storm": "volatility storm (fear gauge high or spiking)",
           "yen_unwind": "yen jumping (carry trades unwinding)",
           "real_rate_squeeze": "real-rate squeeze", "liquidity_drain": "Fed liquidity draining",
           "credit_widening": "junk-bond spreads widening"}


class MarketWeather:
    """Answers "what's the weather for trading day D?" from the table, using only rows before D."""

    def __init__(self, table: pd.DataFrame | None = None, block: bool = True, shrink: bool = True):
        self.table = table if table is not None else pd.DataFrame()
        self.block, self.shrink = block, shrink
        self.loaded_at = time.time()

    @classmethod
    def load(cls, **kw) -> "MarketWeather":
        s = load_all()
        return cls(weather_table(s) if s else None, **kw)

    def for_day(self, day) -> dict:
        if self.table.empty:
            return {"state": "unknown", "block_longs": False, "size_mult": 1.0, "reasons": [], "as_of": None}
        day = pd.Timestamp(day).normalize()
        if day.tzinfo is not None:
            day = day.tz_localize(None)
        prior = self.table[self.table.index < day]
        if prior.empty:
            return {"state": "unknown", "block_longs": False, "size_mult": 1.0, "reasons": [], "as_of": None}
        r = prior.iloc[-1]
        reasons = [REASONS[k] for k in REASONS if bool(r.get(k, False))]
        return {"state": r["state"], "block_longs": bool(r["block_longs"]), "size_mult": float(r["size_mult"]),
                "reasons": reasons, "as_of": str(prior.index[-1].date()),
                "vix": _f(r.get("vix")), "hy_oas": _f(r.get("hy_oas")), "curve": _f(r.get("curve")),
                "real10": _f(r.get("real10")), "usdjpy": _f(r.get("usdjpy")), "net_liquidity_t": _f(r.get("net_liquidity_t"))}

    def gate(self, proposal, row) -> dict | None:
        """Desk gate: block new longs on risk-off days, halve size on shaky days."""
        w = self.for_day(row.get("session", row.name) if hasattr(row, "get") else row.name)
        if self.block and w["block_longs"] and proposal.direction > 0:
            return {"block": True, "why": "market weather: " + "; ".join(w["reasons"])}
        if self.shrink and w["size_mult"] < 1:
            return {"size": w["size_mult"], "why": "market weather shaky: " + "; ".join(w["reasons"])}
        return None


def _f(x):
    try:
        x = float(x)
        return None if x != x else round(x, 3)
    except (TypeError, ValueError):
        return None
