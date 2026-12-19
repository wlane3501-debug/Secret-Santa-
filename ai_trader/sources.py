"""Free public data, cached on disk so the desk asks each source as rarely as possible.

* Yahoo Finance chart endpoint: daily prices for stocks, ETFs and yields. Unofficial
  and keyless; the cache keeps requests to a handful per day.
* Wikimedia pageviews API: how many people read a Wikipedia article each day,
  a free and honest proxy for public attention.
* FRED (Federal Reserve Bank of St. Louis): official economic series. Needs a free
  API key in FRED_API_KEY (no billing exists); without it, FRED series are skipped.

Every fetcher raises SourceError on failure so callers can degrade gracefully.
Nothing about you or your account is sent: only public symbols and series names.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger(__name__)
USER_AGENT = "Mozilla/5.0 (compatible; ai-trader-desk/1.0; personal research)"


class SourceError(Exception):
    pass


class Cache:
    def __init__(self, root: Path | None = None):
        self.root = root or Path.home() / ".ai_trader" / "cache"

    def _path(self, key: str) -> Path:
        return self.root / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".json")

    def get(self, key: str, ttl: float) -> object | None:
        p = self._path(key)
        try:
            if time.time() - p.stat().st_mtime <= ttl:
                return json.loads(p.read_text())
        except (OSError, ValueError):
            pass
        return None

    def stale(self, key: str) -> object | None:
        """Last good copy regardless of age (used when the source is down)."""
        try:
            return json.loads(self._path(key).read_text())
        except (OSError, ValueError):
            return None

    def put(self, key: str, value: object) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self._path(key).write_text(json.dumps(value))
        except OSError as e:
            log.warning("cache write failed: %s", e)


class Sources:
    def __init__(self, cache: Cache | None = None, session: requests.Session | None = None,
                 fred_key: str | None = None, offline: bool = False):
        self.cache = cache or Cache()
        self.http = session or requests.Session()
        self.http.headers.update({"User-Agent": USER_AGENT})
        self.fred_key = fred_key if fred_key is not None else os.environ.get("FRED_API_KEY", "")
        self.offline = offline
        self.errors: dict[str, str] = {}

    def _json(self, key: str, url: str, params: dict | None, ttl: float) -> object:
        hit = self.cache.get(key, ttl)
        if hit is not None:
            return hit
        if self.offline:
            raise SourceError("offline")
        try:
            r = self.http.get(url, params=params, timeout=20)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            old = self.cache.stale(key)
            self.errors[key.split(":")[0]] = f"{type(e).__name__}"
            if old is not None:
                return old
            raise SourceError(f"{url}: {type(e).__name__}: {e}") from e
        self.cache.put(key, data)
        return data

    # -- prices ---------------------------------------------------------------
    def daily(self, symbol: str, years: int = 20, ttl: float = 6 * 3600) -> pd.DataFrame:
        """Daily OHLC + adjusted close. Index: dates."""
        # Ask by explicit dates: with range=max/20y Yahoo silently returns MONTHLY bars.
        end = int(time.time()) // 86400 * 86400 + 86400
        start = end - int(years * 365.25 * 86400) - 86400 * 7
        data = self._json(f"yahoo:d:{symbol}:{years}", f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                          {"period1": start, "period2": end, "interval": "1d", "includeAdjustedClose": "true"}, ttl)
        try:
            res = data["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose") or q["close"]
            df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
                               "adjclose": adj, "volume": q.get("volume")},
                              index=pd.to_datetime(res["timestamp"], unit="s").normalize())
        except (KeyError, IndexError, TypeError) as e:
            raise SourceError(f"unexpected price data for {symbol}") from e
        df = df[~df.index.duplicated(keep="last")].dropna(subset=["close"])
        if len(df) > 20 and df.index.to_series().diff().dt.days.median() > 5:
            raise SourceError(f"{symbol}: got weekly/monthly bars instead of daily")
        return df

    # -- attention ------------------------------------------------------------
    def pageviews(self, article: str, days: int = 70, ttl: float = 12 * 3600) -> pd.Series:
        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=days)
        art = article.replace(" ", "_")
        url = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
               f"{requests.utils.quote(art, safe='')}/daily/{start:%Y%m%d}/{end:%Y%m%d}")
        data = self._json(f"wiki:{art}:{end}", url, None, ttl)
        items = data.get("items") or []
        if not items:
            raise SourceError(f"no pageviews for {article}")
        return pd.Series({pd.Timestamp(i["timestamp"][:8]): i["views"] for i in items}).sort_index()

    # -- economy (FRED) ------------------------------------------------------
    @property
    def has_fred(self) -> bool:
        return bool(self.fred_key)

    def fred(self, series: str, years: int = 25, ttl: float = 12 * 3600) -> pd.Series:
        if not self.fred_key:
            raise SourceError("no FRED_API_KEY")
        start = date.today().replace(year=date.today().year - years)
        data = self._json(f"fred:{series}:{years}", "https://api.stlouisfed.org/fred/series/observations",
                          {"series_id": series, "api_key": self.fred_key, "file_type": "json",
                           "observation_start": str(start)}, ttl)
        obs = data.get("observations") if isinstance(data, dict) else None
        if not obs:
            raise SourceError(f"no observations for {series}")
        s = pd.Series({pd.Timestamp(o["date"]): float(o["value"]) for o in obs if o["value"] not in (".", "")})
        return s.sort_index()
