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

    def positions(self) -> dict[str, float]:
        return {p["symbol"]: float(p["qty"]) for p in self._get(f"{self.base}/v2/positions")}

    def market_order(self, symbol: str, qty: float) -> None:
        if qty == 0:
            return
        body = {"symbol": symbol, "qty": str(abs(qty)), "side": "buy" if qty > 0 else "sell",
                "type": "market", "time_in_force": "day"}
        r = self.s.post(f"{self.base}/v2/orders", json=body, timeout=20)
        r.raise_for_status()
        log.info("order sent: %s", body)

    def bars(self, symbols: list[str], days: int = 7, end: datetime | None = None) -> dict[str, pd.DataFrame]:
        """5-minute regular-session bars for the `days` calendar days before `end` (default now)."""
        end = end or datetime.now(timezone.utc)
        start = (end - timedelta(days=days)).isoformat()
        out: dict[str, list] = {s: [] for s in symbols}
        token = None
        while True:
            params = {"symbols": ",".join(symbols), "timeframe": "5Min", "start": start, "end": end.isoformat(),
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
    if desk.trading_live and not desk.paused and desk.risk.can_trade:
        for s, o in desk.pending_entries.items():
            tgt[s] = o.qty
    return tgt


class LiveSession:
    """A Desk wired to a broker. Call warm_start() once, then step() repeatedly."""

    def __init__(self, symbols: list[str], cfg: TraderConfig | None = None, live: bool = False,
                 broker: AlpacaBroker | None = None):
        self.symbols = symbols
        self.cfg = cfg or TraderConfig()
        self.broker = broker or AlpacaBroker(live=live)
        self.cfg.risk.starting_equity = self.broker.equity()
        self.desk = Desk(self.cfg)
        self.last_seen: dict[str, pd.Timestamp] = {}
        self.market_open = False

    def warm_start(self, days: int = 10) -> None:
        """Replay recent history so analyst weights and the performance monitor
        begin with evidence, then reset the books to the real account."""
        cfg, desk = self.cfg, self.desk
        for s, df in self.broker.bars(self.symbols, days=days).items():
            done = compute_features(df, cfg.strategy.no_entry_first_bars).iloc[:-1]  # newest bar may be forming
            for _, row in done.iterrows():
                desk.on_bar(s, row)
            if len(done):
                self.last_seen[s] = done.index[-1]
        desk.portfolio = Portfolio(self.broker.equity())
        desk.pending_entries.clear()
        desk.pending_exits.clear()
        desk.equity_curve.clear()
        desk.risk.peak_equity = desk.portfolio.equity()
        desk.risk.killed = False
        log.info("warm start done; monitor live=%s t=%.2f", desk.monitor.live, desk.monitor.t_stat)

    def step(self) -> bool:
        """Process any newly closed bars and reconcile. Returns True if anything happened."""
        self.market_open = self.broker.market_open()
        if not self.market_open:
            return False
        now = pd.Timestamp.now(tz="America/New_York").tz_localize(None)
        progressed = False
        for s, df in self.broker.bars(self.symbols, days=5).items():
            f = compute_features(df, self.cfg.strategy.no_entry_first_bars)
            closed = f[f.index + pd.Timedelta(minutes=5) <= now]
            for ts, row in closed[closed.index > self.last_seen.get(s, pd.Timestamp.min)].iterrows():
                self.desk.on_bar(s, row)
                self.last_seen[s] = ts
                progressed = True
        if progressed:
            self.desk.mark_equity(now)
            self.reconcile()
        return progressed

    def reconcile(self) -> None:
        want = target_positions(self.desk)
        have = self.broker.positions()
        for s in set(want) | set(have):
            if s in self.symbols:
                self.broker.market_order(s, want.get(s, 0) - have.get(s, 0))
        log.info("equity=%.2f trading_live=%s t=%.2f", self.broker.equity(), self.desk.trading_live,
                 self.desk.monitor.t_stat)


def run_live(symbols: list[str], cfg: TraderConfig | None = None, live: bool = False, poll_seconds: int = 20) -> None:
    session = LiveSession(symbols, cfg, live)
    session.warm_start()
    while True:
        session.step()
        time.sleep(poll_seconds if session.market_open else 60)
