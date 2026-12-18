"""Paper/live trading through Alpaca's REST API.

The Desk stays the single source of truth. After each closed 5-minute bar it
decides what it wants to hold; this module reconciles the broker account to that
target with market orders. Shadow (paper-only) positions are never sent.

Safety:
* Paper endpoint by default. Live trading needs BOTH `--live` on the command
  line AND the environment variable AI_TRADER_ALLOW_LIVE=yes.
* The desk's own kill switch and daily loss limit apply; on kill, it flattens.
* Stops are evaluated on bar data, so a live stop is executed at the next
  reconciliation, not intrabar. Expect fills somewhat worse than the backtest.

Credentials come from APCA_API_KEY_ID / APCA_API_SECRET_KEY.
NOTE: written against Alpaca's documented v2 API; verify on a paper account first.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from .config import TraderConfig
from .features import compute_features
from .orchestrator import Desk
from .portfolio import Portfolio

log = logging.getLogger(__name__)

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"


class AlpacaBroker:
    def __init__(self, live: bool = False, feed: str = "iex"):
        if live and os.environ.get("AI_TRADER_ALLOW_LIVE") != "yes":
            raise RuntimeError("Live trading requires AI_TRADER_ALLOW_LIVE=yes in the environment.")
        self.base = LIVE_URL if live else PAPER_URL
        self.feed = feed
        key, secret = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
        if not key or not secret:
            raise RuntimeError("Set APCA_API_KEY_ID and APCA_API_SECRET_KEY.")
        self.s = requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    def _get(self, url: str, **params):
        r = self.s.get(url, params=params, timeout=20)
        r.raise_for_status()
        return r.json()

    def equity(self) -> float:
        return float(self._get(f"{self.base}/v2/account")["equity"])

    def market_open(self) -> bool:
        return bool(self._get(f"{self.base}/v2/clock")["is_open"])

    def positions(self) -> dict[str, int]:
        return {p["symbol"]: int(float(p["qty"])) for p in self._get(f"{self.base}/v2/positions")}

    def market_order(self, symbol: str, qty: int) -> None:
        if qty == 0:
            return
        body = {"symbol": symbol, "qty": str(abs(qty)), "side": "buy" if qty > 0 else "sell",
                "type": "market", "time_in_force": "day"}
        r = self.s.post(f"{self.base}/v2/orders", json=body, timeout=20)
        r.raise_for_status()
        log.info("order sent: %s", body)

    def bars(self, symbols: list[str], days: int = 7) -> dict[str, pd.DataFrame]:
        start = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        out: dict[str, list] = {s: [] for s in symbols}
        token = None
        while True:
            params = {"symbols": ",".join(symbols), "timeframe": "5Min", "start": start,
                      "limit": 10000, "feed": self.feed, "adjustment": "raw"}
            if token:
                params["page_token"] = token
            data = self._get(f"{DATA_URL}/v2/stocks/bars", **params)
            for sym, rows in (data.get("bars") or {}).items():
                out[sym].extend(rows)
            token = data.get("next_page_token")
            if not token:
                break
        frames = {}
        for sym, rows in out.items():
            if not rows:
                continue
            df = pd.DataFrame(rows)
            idx = pd.to_datetime(df["t"]).dt.tz_convert("America/New_York").dt.tz_localize(None)
            df = df.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
            df.index = idx
            df = df.between_time("09:30", "15:55")[["open", "high", "low", "close", "volume"]].astype(float)
            frames[sym] = df
        return frames


def target_positions(desk: Desk) -> dict[str, int]:
    """What the desk wants the broker account to hold right now (live book only)."""
    tgt = {s: p.qty for s, p in desk.portfolio.positions.items() if s not in desk.pending_exits}
    if desk.monitor.live and desk.risk.can_trade:
        for s, o in desk.pending_entries.items():
            tgt[s] = o.qty
    return tgt


def run_live(symbols: list[str], cfg: TraderConfig | None = None, live: bool = False, poll_seconds: int = 20) -> None:
    cfg = cfg or TraderConfig()
    broker = AlpacaBroker(live=live)
    cfg.risk.starting_equity = broker.equity()
    desk = Desk(cfg)

    # Warm start: replay recent history so analyst weights and the performance
    # monitor begin with evidence, then reset the books to the real account.
    history = broker.bars(symbols, days=10)
    last_seen: dict[str, pd.Timestamp] = {}
    for s, df in history.items():
        f = compute_features(df, cfg.strategy.no_entry_first_bars)
        done = f.iloc[:-1]  # the newest bar may still be forming
        for ts, row in done.iterrows():
            desk.on_bar(s, row)
        if len(done):
            last_seen[s] = done.index[-1]
    desk.portfolio = Portfolio(broker.equity())
    desk.pending_entries.clear()
    desk.pending_exits.clear()
    desk.risk.peak_equity = desk.portfolio.equity()
    desk.risk.killed = False
    log.info("warm start done; monitor live=%s t=%.2f", desk.monitor.live, desk.monitor.t_stat)

    while True:
        if not broker.market_open():
            time.sleep(60)
            continue
        frames = broker.bars(symbols, days=5)
        progressed = False
        for s, df in frames.items():
            f = compute_features(df, cfg.strategy.no_entry_first_bars)
            closed = f[f.index + pd.Timedelta(minutes=5) <= pd.Timestamp.now(tz="America/New_York").tz_localize(None)]
            new = closed[closed.index > last_seen.get(s, pd.Timestamp.min)]
            for ts, row in new.iterrows():
                desk.on_bar(s, row)
                last_seen[s] = ts
                progressed = True
        if progressed:
            want = target_positions(desk)
            have = broker.positions()
            for s in set(want) | set(have):
                if s in symbols:
                    broker.market_order(s, want.get(s, 0) - have.get(s, 0))
            log.info("equity=%.2f live=%s t=%.2f", broker.equity(), desk.monitor.live, desk.monitor.t_stat)
        time.sleep(poll_seconds)
