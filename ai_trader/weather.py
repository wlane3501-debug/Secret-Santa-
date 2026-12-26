"""Market weather: a daily read of the bond, credit, currency and volatility markets that can
stop the stock desk from buying into trouble.

The idea (seen in pro cross-asset dashboards): stocks rarely fall alone. When junk-bond spreads
widen while stocks still rise ("credit divergence"), when the fear gauge spikes, when the yen jumps
(carry trades unwinding) or real rates squeeze, breakouts tend to fail. On those days the desk
skips new long trades, and trades smaller on merely shaky days.

All data is free daily prices from Yahoo Finance (the same keyless source the desk already uses):
the VIX, the junk-bond fund HYG against Treasuries (IEF), the 10-year yield, the yen and SPY.
Only yesterday's values are used for today's decision, so the backtest can't peek ahead.
"""

from __future__ import annotations

import logging
import time

import pandas as pd

from .sources import Sources

log = logging.getLogger(__name__)

SYMBOLS = {
    "vix": "^VIX",      # S&P 500 fear gauge
    "hyg": "HYG",       # junk-bond fund
    "ief": "IEF",       # 7-10 year Treasury fund (HYG/IEF falling = credit spreads widening)
    "tnx": "^TNX",      # 10-year Treasury yield, %
    "irx": "^IRX",      # 3-month bill yield, %
    "usdjpy": "JPY=X",  # yen per dollar
    "sp500": "SPY",
}


def load_all(sources: Sources | None = None) -> dict[str, pd.Series]:
    src = sources or Sources()
    out = {}
    for k, sym in SYMBOLS.items():
        try:
            out[k] = src.daily(sym, years=2)["close"]
        except Exception as e:
            log.warning("market weather: %s unavailable: %s", sym, e)
    return out


def weather_table(series: dict[str, pd.Series]) -> pd.DataFrame:
    """One row per day of the conditions as known at that day's close."""
    df = pd.DataFrame({k: v for k, v in series.items()}).sort_index().ffill()
    out = pd.DataFrame(index=df.index)

    def chg(col, n):
        return df[col] - df[col].shift(n) if col in df else pd.Series(0.0, index=df.index)

    def pch(col, n):
        return df[col] / df[col].shift(n) - 1 if col in df else pd.Series(0.0, index=df.index)

    if {"hyg", "ief"} <= set(df):
        credit = df["hyg"] / df["ief"]
        credit_widen = credit / credit.shift(5) - 1 <= -0.008  # junk bonds lag Treasuries by 0.8%+ in a week
    else:
        credit_widen = pd.Series(False, index=df.index)
    out["credit_divergence"] = credit_widen & (pch("sp500", 5) > 0)
    out["credit_widening"] = credit_widen
    vix = df["vix"] if "vix" in df else pd.Series(0.0, index=df.index)
    out["vix_storm"] = (vix >= 25) | (pch("vix", 5) >= 0.25)
    out["rate_squeeze"] = chg("tnx", 5) >= 0.20
    out["yen_unwind"] = pch("usdjpy", 5) <= -0.025
    out["curve"] = df["tnx"] - df["irx"] if {"tnx", "irx"} <= set(df) else float("nan")
    for col in ("vix", "tnx", "usdjpy"):
        out[col] = df[col] if col in df else float("nan")
    out["block_longs"] = out.credit_divergence | out.vix_storm | out.yen_unwind | (credit_widen & out.rate_squeeze)
    shaky = out.rate_squeeze | credit_widen
    out["size_mult"] = 1.0
    out.loc[shaky & ~out.block_longs, "size_mult"] = 0.5
    out["state"] = "risk-on"
    out.loc[shaky, "state"] = "neutral"
    out.loc[out.block_longs, "state"] = "risk-off"
    return out.fillna({"credit_divergence": False, "vix_storm": False, "yen_unwind": False}).astype(
        {"block_longs": bool, "credit_divergence": bool, "vix_storm": bool, "yen_unwind": bool})


REASONS = {"credit_divergence": "credit divergence (junk bonds falling behind while stocks rise)",
           "vix_storm": "volatility storm (fear gauge high or spiking)",
           "yen_unwind": "yen jumping (carry trades unwinding)",
           "rate_squeeze": "rate squeeze (10-year yield up 0.2%+ in a week)",
           "credit_widening": "junk bonds falling behind Treasuries"}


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
                "vix": _f(r.get("vix")), "ten_year": _f(r.get("tnx")), "curve": _f(r.get("curve")),
                "usdjpy": _f(r.get("usdjpy"))}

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
