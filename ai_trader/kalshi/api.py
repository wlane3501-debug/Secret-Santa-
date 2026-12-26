"""Kalshi's public REST API (market data needs no account or key)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests

log = logging.getLogger(__name__)
BASE = "https://api.elections.kalshi.com/trade-api/v2"


def num(x, default: float | None = None) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v


def ts(s: str | None) -> float | None:
    """ISO time -> unix seconds."""
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def market_view(m: dict) -> dict:
    """The fields the bot uses, as numbers in dollars (Kalshi sends strings like '0.5100')."""
    return {
        "ticker": m.get("ticker"), "event": m.get("event_ticker"), "title": m.get("title") or "",
        "yes_sub": m.get("yes_sub_title") or "", "status": m.get("status"), "result": m.get("result") or "",
        "yes_bid": num(m.get("yes_bid_dollars"), 0.0), "yes_ask": num(m.get("yes_ask_dollars"), 1.0),
        "no_bid": num(m.get("no_bid_dollars"), 0.0), "no_ask": num(m.get("no_ask_dollars"), 1.0),
        "yes_ask_size": num(m.get("yes_ask_size_fp"), 0.0), "no_ask_size": num(m.get("yes_bid_size_fp"), 0.0),  # NO is bought from YES bids
        "yes_bid_size": num(m.get("yes_bid_size_fp"), 0.0),
        "last": num(m.get("last_price_dollars"), None), "volume": num(m.get("volume_fp"), 0.0),
        "volume_24h": num(m.get("volume_24h_fp"), 0.0), "open_interest": num(m.get("open_interest_fp"), 0.0),
        "strike_type": m.get("strike_type"), "floor": num(m.get("floor_strike")), "cap": num(m.get("cap_strike")),
        "close": ts(m.get("close_time")), "open": ts(m.get("open_time")),
        "expiration_value": num(m.get("expiration_value")),
    }


class KalshiAPI:
    def __init__(self, base: str = BASE, session: requests.Session | None = None, timeout: float = 15.0,
                 min_interval: float = 0.12):
        self.base = base.rstrip("/")
        self.http = session or requests.Session()
        self.http.headers.update({"User-Agent": "ai-trader-desk/1.0 (personal research, read-only)",
                                  "Accept": "application/json"})
        self.timeout = timeout
        self.min_interval = min_interval  # stay well under the public rate limit
        self._last = 0.0
        self.calls = 0

    def get(self, path: str, **params) -> dict:
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            self._last = time.time()
            self.calls += 1
            r = self.http.get(self.base + path, params={k: v for k, v in params.items() if v is not None},
                              timeout=self.timeout)
            if r.status_code == 429 and attempt < 2:
                time.sleep(2 + 3 * attempt)
                continue
            r.raise_for_status()
            return r.json()
        return {}

    def markets(self, **params) -> list[dict]:
        out, cursor = [], None
        for _ in range(60):
            d = self.get("/markets", limit=params.pop("limit", 1000), cursor=cursor, **params)
            out += d.get("markets") or []
            cursor = d.get("cursor")
            if not cursor:
                break
        return out

    def events(self, max_pages: int = 80, **params) -> list[dict]:
        """Open events with their markets nested (gives category and mutual exclusivity)."""
        out, cursor = [], None
        for _ in range(max_pages):
            d = self.get("/events", limit=200, cursor=cursor, with_nested_markets="true", **params)
            out += d.get("events") or []
            cursor = d.get("cursor")
            if not cursor:
                break
        return out

    def candles(self, series: str, ticker: str, start: int, end: int, period: int = 60) -> list[dict]:
        """Hourly (period=60) price history of one market: yes_bid / yes_ask open-high-low-close."""
        return self.get(f"/series/{series}/markets/{ticker}/candlesticks", start_ts=int(start), end_ts=int(end),
                        period_interval=period).get("candlesticks") or []

    def market(self, ticker: str) -> dict:
        return self.get(f"/markets/{ticker}").get("market") or {}

    def series(self, ticker: str) -> dict:
        return self.get(f"/series/{ticker}").get("series") or {}

    def exchange_open(self) -> bool:
        try:
            return bool(self.get("/exchange/status").get("trading_active", True))
        except Exception:
            return True
