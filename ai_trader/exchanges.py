"""Crypto prices from three big exchanges (Coinbase, Kraken, Bitstamp), keyless and public.

Two uses:
* the crypto desk checks Alpaca's price against the median of the three before a new
  trade, so one bad tick can't trigger a buy or sell;
* the Kalshi bot needs a fair spot price and recent volatility for its crypto markets
  (Kalshi settles on a CF Benchmarks index that is itself built from exchanges like these).

Nothing about you is sent: only public symbol names.
"""

from __future__ import annotations

import logging
import math
import statistics
import time

import requests

log = logging.getLogger(__name__)
UA = {"User-Agent": "Mozilla/5.0 (compatible; ai-trader-desk/1.0; personal research)"}
KRAKEN = {"BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD", "XRP": "XRPUSD", "DOGE": "XDGUSD",
          "LTC": "LTCUSD", "ADA": "ADAUSD", "AVAX": "AVAXUSD", "LINK": "LINKUSD"}


def base_of(symbol: str) -> str:
    """'BTC/USD', 'BTCUSD', 'btc' -> 'BTC'."""
    s = symbol.upper().replace("-", "/")
    return s.split("/")[0] if "/" in s else s.removesuffix("USD") or s


class ExchangePrices:
    def __init__(self, session: requests.Session | None = None, timeout: float = 4.0, ttl: float = 5.0):
        self.http = session or requests.Session()
        self.http.headers.update(UA)
        self.timeout = timeout
        self.ttl = ttl
        self._cache: dict[str, tuple[float, dict]] = {}
        self._vol: dict[str, tuple[float, float]] = {}

    def _get(self, url: str, **params):
        r = self.http.get(url, params=params or None, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def coinbase(self, base: str) -> float:
        return float(self._get(f"https://api.exchange.coinbase.com/products/{base}-USD/ticker")["price"])

    def kraken(self, base: str) -> float:
        res = self._get("https://api.kraken.com/0/public/Ticker", pair=KRAKEN.get(base, base + "USD"))["result"]
        return float(next(iter(res.values()))["c"][0])

    def bitstamp(self, base: str) -> float:
        return float(self._get(f"https://www.bitstamp.net/api/v2/ticker/{base.lower()}usd/")["last"])

    def quote(self, symbol: str) -> dict:
        """{'median': float|None, 'feeds': {name: price}, 'n': feeds that answered}."""
        base = base_of(symbol)
        hit = self._cache.get(base)
        if hit and time.time() - hit[0] < self.ttl:
            return hit[1]
        feeds = {}
        for name in ("coinbase", "kraken", "bitstamp"):
            try:
                px = getattr(self, name)(base)
                if px > 0 and math.isfinite(px):
                    feeds[name] = px
            except Exception as e:  # one exchange down is normal; we need two of three
                log.debug("%s %s failed: %s", name, base, e)
        q = {"median": statistics.median(feeds.values()) if feeds else None, "feeds": feeds, "n": len(feeds),
             "time": time.time()}
        self._cache[base] = (time.time(), q)
        return q

    def check(self, symbol: str, price: float, max_gap_pct: float = 0.5) -> tuple[bool, str]:
        """Is `price` within max_gap_pct of the exchanges' median? Needs at least 2 feeds to block;
        if the exchanges can't be reached, the trade is allowed (we never stall on our own check)."""
        q = self.quote(symbol)
        if q["n"] < 2 or not q["median"]:
            return True, f"price check skipped ({q['n']}/3 exchanges answered)"
        gap = 100 * (price / q["median"] - 1)
        if abs(gap) > max_gap_pct:
            return False, f"price check: Alpaca {price:,.2f} is {gap:+.2f}% from the 3-exchange median {q['median']:,.2f}"
        return True, f"price check ok ({gap:+.2f}% vs {q['n']}-exchange median)"

    def minute_vol(self, symbol: str, minutes: int = 240) -> float | None:
        """Standard deviation of 1-minute log returns over the last `minutes` (Coinbase candles),
        cached for a minute. None if unavailable."""
        base = base_of(symbol)
        hit = self._vol.get(base)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        try:
            rows = self._get(f"https://api.exchange.coinbase.com/products/{base}-USD/candles", granularity=60)
            closes = [float(r[4]) for r in sorted(rows, key=lambda r: r[0])][-minutes - 1:]
            rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
            if len(rets) < 30:
                return None
            sd = statistics.pstdev(rets)
        except Exception as e:
            log.debug("candles %s failed: %s", base, e)
            return hit[1] if hit else None
        self._vol[base] = (time.time(), sd)
        return sd
