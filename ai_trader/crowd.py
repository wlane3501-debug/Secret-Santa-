"""Crowd watchdog: what other traders online are buying and talking about right now.

Sources (public, free, no account needed):
* StockTwits: the symbols trending among its traders right now, and for each one the share of
  recent posts that traders tagged Bullish or Bearish.
* ApeWisdom: how often each ticker is mentioned across Reddit trading groups (wallstreetbets,
  stocks, investing, ...) in the last 24 hours, and how fast that is rising.

Information only: nothing here places a trade. Crowd excitement often peaks near the top, so a
hot ticker is something to look at, not a reason to buy. Live video streams can't be read, so
this follows what traders post instead.
"""

from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger(__name__)
UA = {"User-Agent": "ai-desk/1.0 (personal paper-trading dashboard)"}
ST_TRENDING = "https://api.stocktwits.com/api/2/trending/symbols.json"
ST_STREAM = "https://api.stocktwits.com/api/2/streams/symbol/{sym}.json"
APE = "https://apewisdom.io/api/v1.0/filter/all-stocks/page/1"


def _get(url: str, timeout: float = 12) -> dict | None:
    try:
        r = requests.get(url, headers=UA, timeout=timeout)
        if r.status_code != 200:
            log.info("crowd: %s -> HTTP %s", url, r.status_code)
            return None
        return r.json()
    except (requests.RequestException, ValueError) as e:
        log.info("crowd: %s failed (%s)", url, e)
        return None


def mood(messages: list[dict]) -> dict:
    """Bullish / bearish share of the posts that carry a tag."""
    tags = [((m.get("entities") or {}).get("sentiment") or {}).get("basic") for m in messages]
    bull, bear = tags.count("Bullish"), tags.count("Bearish")
    n = bull + bear
    return {"posts": len(messages), "tagged": n, "bullish_pct": round(100 * bull / n) if n else None}


def parse_trending(js: dict | None, limit: int = 15) -> list[dict]:
    out = []
    for s in (js or {}).get("symbols", [])[:limit]:
        out.append({"symbol": s.get("symbol"), "name": s.get("title"),
                    "watchers": s.get("watchlist_count"), "rank": len(out) + 1})
    return out


def parse_ape(js: dict | None, limit: int = 15) -> list[dict]:
    out = []
    for r in (js or {}).get("results", [])[:limit]:
        m, before = int(r.get("mentions") or 0), int(r.get("mentions_24h_ago") or 0)
        out.append({"symbol": r.get("ticker"), "name": r.get("name"), "mentions": m,
                    "change_pct": round(100 * (m / before - 1)) if before else None,
                    "upvotes": int(r.get("upvotes") or 0), "rank": int(r.get("rank") or len(out) + 1)})
    return out


class CrowdWatch:
    def __init__(self, ttl: float = 15 * 60, get=_get):
        self.ttl, self.get = ttl, get
        self.data: dict = {}

    def refresh(self, watchlist: list[str] | None = None, force: bool = False) -> dict:
        if not force and self.data.get("time") and time.time() - self.data["time"] < self.ttl:
            return self.data
        trending = parse_trending(self.get(ST_TRENDING))
        for t in trending[:8]:
            js = self.get(ST_STREAM.format(sym=t["symbol"]))
            if js:
                t.update(mood(js.get("messages") or []))
        reddit = parse_ape(self.get(APE))
        wl = set(watchlist or [])
        hot_on_watchlist = sorted({t["symbol"] for t in trending + reddit if t["symbol"] in wl})
        ok = bool(trending or reddit)
        self.data = {"time": time.time(), "ok": ok, "stocktwits": trending, "reddit": reddit,
                     "on_your_watchlist": hot_on_watchlist,
                     "note": None if ok else "Couldn't reach StockTwits or ApeWisdom right now."}
        return self.data
