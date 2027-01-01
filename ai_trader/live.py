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

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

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


# Symbols another bot trades in the same account; the desk may trade them too, counting its own shares.
SHARED_SYMBOLS = ("QQQ",)


class AlpacaBroker:
    def __init__(self, live: bool = False, feed: str = "iex", crypto: bool = False):
        if live and os.environ.get("AI_TRADER_ALLOW_LIVE") != "yes":
            raise RuntimeError("Live trading requires AI_TRADER_ALLOW_LIVE=yes in the environment.")
        self.base = LIVE_URL if live else PAPER_URL
        self.feed = feed
        self.crypto = crypto  # crypto pairs like BTC/USD: 24/7, UTC bars, good-till-cancelled orders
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
        if self.crypto:
            return True  # crypto trades around the clock
        return bool(self._get(f"{self.base}/v2/clock")["is_open"])

    def clock(self) -> dict:
        """{"is_open", "next_close" (UTC timestamp)} straight from the market clock. For crypto the
        desk's day ends at midnight UTC."""
        if self.crypto:
            now = pd.Timestamp.now(tz="UTC")
            return {"is_open": True, "next_close": now.normalize() + pd.Timedelta(days=1)}
        c = self._get(f"{self.base}/v2/clock")
        return {"is_open": bool(c["is_open"]), "next_close": pd.Timestamp(c["next_close"]).tz_convert("UTC")}

    def open_orders(self) -> set[str]:
        """Symbols with an order still working at the broker (not filled, cancelled or expired)."""
        out = set()
        for o in self._get(f"{self.base}/v2/orders", status="open", limit=500):
            sym = o["symbol"]
            if self.crypto and "/" not in sym and sym.endswith("USD"):
                sym = sym[:-3] + "/USD"
            out.add(sym)
        return out

    def last_equity(self) -> float:
        """The account's equity at the last close: where today's profit and loss is measured from."""
        a = self._get(f"{self.base}/v2/account")
        return float(a.get("last_equity") or a["equity"])

    @staticmethod
    def bars_until(close: pd.Timestamp) -> int | None:
        """The length of the regular session that ends at `close`, in 5-minute bars."""
        close = pd.Timestamp(close).tz_convert("America/New_York")
        minutes = (close - close.normalize()).total_seconds() / 60 - (9 * 60 + 30)
        return int(minutes // 5) if 60 <= minutes <= 390 else None

    def session_bars(self) -> int | None:
        """Today's regular session in 5-minute bars, from the market clock: 78 on a normal day,
        42 on a 1 PM early close (Christmas Eve, July 3, the day after Thanksgiving).
        None for crypto, when the market is shut, or if the clock can't be read."""
        if self.crypto:
            return None
        try:
            clock = self._get(f"{self.base}/v2/clock")
            if not clock.get("is_open"):
                return None
            close = pd.Timestamp(clock["next_close"]).tz_convert("America/New_York")
            minutes = (close - close.normalize()).total_seconds() / 60 - (9 * 60 + 30)
            return int(minutes // 5) if 60 <= minutes <= 390 else None
        except Exception as e:  # never stop trading over this: fall back to a full day
            log.warning("could not read today's closing time: %s", e)
            return None

    def positions(self) -> dict[str, float]:
        out = {}
        for p in self._get(f"{self.base}/v2/positions"):
            sym = p["symbol"]
            if p.get("asset_class") == "crypto" and "/" not in sym and sym.endswith("USD"):
                sym = sym[:-3] + "/USD"  # the account lists BTCUSD; orders and data use BTC/USD
            out[sym] = float(p["qty"])
        return out

    def holdings(self) -> list[dict]:
        """Every position in the account with what it's worth now: [{symbol, crypto, value}]."""
        return [{"symbol": p["symbol"], "crypto": p.get("asset_class") == "crypto",
                 "value": float(p.get("market_value") or 0.0)} for p in self._get(f"{self.base}/v2/positions")]

    def position_details(self) -> dict[str, dict]:
        """Open positions with their profit: in total, and since the last close (today)."""
        out = {}
        for p in self._get(f"{self.base}/v2/positions"):
            sym = p["symbol"]
            if p.get("asset_class") == "crypto" and "/" not in sym and sym.endswith("USD"):
                sym = sym[:-3] + "/USD"
            out[sym] = {"qty": float(p["qty"]), "unrealized": float(p.get("unrealized_pl") or 0),
                        "unrealized_today": float(p.get("unrealized_intraday_pl") or 0)}
        return out

    def fills(self, after: datetime) -> list[dict]:
        """The account's order fills since `after`, oldest first: [{symbol, qty (+buy/-sell), price, time}]."""
        out, token = [], None
        for _ in range(50):  # 100 per page; 50 pages is far more than a month of desk trading
            params = {"after": after.strftime("%Y-%m-%dT%H:%M:%SZ"), "direction": "asc", "page_size": 100}
            if token:
                params["page_token"] = token
            page = self._get(f"{self.base}/v2/account/activities/FILL", **params)
            for a in page:
                q = float(a["qty"])
                sym = a["symbol"]
                if self.crypto and "/" not in sym and sym.endswith("USD"):
                    sym = sym[:-3] + "/USD"
                out.append({"symbol": sym, "qty": q if a["side"] == "buy" else -q,
                            "price": float(a["price"]), "time": a["transaction_time"]})
            if len(page) < 100:
                break
            token = page[-1]["id"]
        return out

    def market_order(self, symbol: str, qty: float) -> None:
        if qty == 0:
            return
        body = {"symbol": symbol, "qty": f"{abs(qty):.9f}".rstrip("0").rstrip(".") if self.crypto else str(abs(qty)),
                "side": "buy" if qty > 0 else "sell", "type": "market",
                "time_in_force": "gtc" if self.crypto else "day"}  # crypto takes gtc/ioc, not day
        r = self.s.post(f"{self.base}/v2/orders", json=body, timeout=20)
        r.raise_for_status()
        log.info("order sent: %s", body)

    CHUNK = 50  # symbols per data request (keeps URLs short; pages handle the rest)

    def bars(self, symbols: list[str], days: int = 7, end: datetime | None = None,
             start: datetime | None = None) -> dict[str, pd.DataFrame]:
        """5-minute regular-session bars from `start` (default: `days` calendar days before `end`) to `end`.
        Crypto: every bar of the day, indexed in UTC."""
        end = end or datetime.now(timezone.utc)
        if self.crypto:
            return self._crypto_bars(symbols, start or (end - timedelta(days=days)), end)
        start_s = (start or (end - timedelta(days=days))).isoformat()
        out: dict[str, list] = {s: [] for s in symbols}
        for i in range(0, len(symbols), self.CHUNK):
            chunk = symbols[i:i + self.CHUNK]
            token = None
            while True:
                params = {"symbols": ",".join(chunk), "timeframe": "5Min", "start": start_s, "end": end.isoformat(),
                          "limit": 10000, "feed": self.feed, "adjustment": "raw"}
                if token:
                    params["page_token"] = token
                data = self._get(f"{DATA_URL}/v2/stocks/bars", **params)
                for sym, rows in (data.get("bars") or {}).items():
                    out.setdefault(sym, []).extend(rows)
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

    def _crypto_bars(self, symbols: list[str], start: datetime, end: datetime) -> dict[str, pd.DataFrame]:
        out: dict[str, list] = {s: [] for s in symbols}
        token = None
        while True:
            params = {"symbols": ",".join(symbols), "timeframe": "5Min", "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 10000}
            if token:
                params["page_token"] = token
            data = self._get(f"{DATA_URL}/v1beta3/crypto/us/bars", **params)
            for sym, rows in (data.get("bars") or {}).items():
                out.setdefault(sym, []).extend(rows)
            token = data.get("next_page_token")
            if not token:
                break
        frames = {}
        for sym, rows in out.items():
            if not rows:
                continue
            df = pd.DataFrame(rows).rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
            df.index = pd.to_datetime(df["t"], utc=True).dt.tz_localize(None)
            df = df[~df.index.duplicated(keep="last")].sort_index()
            frames[sym] = df[["open", "high", "low", "close", "volume"]].astype(float)
        return frames


def target_positions(desk: Desk) -> dict[str, int]:
    """What the desk wants the broker account to hold right now (live book only)."""
    tgt = {s: p.qty for s, p in desk.portfolio.positions.items() if s not in desk.pending_exits}
    if desk.trading_live and not desk.paused and desk.risk.can_trade:
        for s, o in desk.pending_entries.items():
            tgt[s] = o.qty
    return tgt


class LiveSession:
    """A Desk wired to a broker. Call warm_start() once, then step() repeatedly.

    Any number of symbols is fine: bars come in batched requests, and after the warm
    start only the newest bars are downloaded each poll."""

    HISTORY_SESSIONS = 6  # sessions of 5-minute bars kept per symbol for the features

    def __init__(self, symbols: list[str], cfg: TraderConfig | None = None, live: bool = False,
                 broker: AlpacaBroker | None = None, journal_dir: Path | None = None):
        self.symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
        self.cfg = cfg or TraderConfig()
        self.broker = broker or AlpacaBroker(live=live, crypto=self.cfg.crypto)
        self.tz = "UTC" if self.cfg.crypto else "America/New_York"  # the desk's clock
        self.cfg.risk.starting_equity = self.broker.equity()
        self.desk = Desk(self.cfg)
        self.last_seen: dict[str, pd.Timestamp] = {}
        self.history: dict[str, pd.DataFrame] = {}
        self.hands_off: dict[str, float] = {}  # symbols already held outside this desk: never traded
        self.leftovers: dict[str, float] = {}  # this desk's own positions from before a restart: closed
        self.session_bars: int | None = None  # today's length in bars (shorter on early-close days)
        self._session_day = None
        self.order_errors: list[str] = []
        self.market_open = False
        self.next_close: pd.Timestamp | None = None  # the real close, from the broker's clock (UTC)
        self.closing = False  # inside the closing window: no new entries, everything the desk owns is closed
        self.ordered: set[str] = set()  # symbols this desk has sent orders for since it started
        # Symbols another bot may trade in the same account (QQQ). The broker keeps one combined
        # position per symbol, so for these the desk counts its own shares; if shares that aren't
        # the desk's show up, it sells only its own and leaves the symbol alone for the day.
        self.shared = {x for x in SHARED_SYMBOLS if x in self.symbols}
        self.own: dict[str, float] = {}  # the desk's own net shares in each shared symbol
        # Every decision of the trading day (entries with their reasons, exits with stop/target/
        # end-of-day, orders sent and rejections) is appended to one file per day, so the day can
        # be reviewed after the desk is closed. Warm-start replays are not written.
        self.journal_dir = journal_dir or getattr(self, "_default_journal_dir", None) or Path.home() / ".ai_trader" / "journal"
        self._journal_saved = 0
        # Extra pre-trade checks: market weather for stocks, a 3-exchange price check for crypto.
        self.weather = None
        self._weather_at = 0.0
        self.prices = None
        if self.cfg.crypto and self.cfg.price_check_pct > 0:
            from .exchanges import ExchangePrices
            self.prices = ExchangePrices()
            self.desk.gates.append(self._price_gate)
        elif not self.cfg.crypto:
            self.desk.gates.append(self._weather_gate)

    def refresh_weather(self, force: bool = False) -> None:
        """Reload the market weather (Yahoo daily prices) in the background (every 6 hours)."""
        import threading
        import time as _t
        if self.cfg.crypto or (not force and _t.time() - self._weather_at < 6 * 3600):
            return
        self._weather_at = _t.time()

        def work():
            try:
                from .weather import MarketWeather
                mode = self.cfg.weather
                self.weather = MarketWeather.load(block=mode in ("block", "both"), shrink=mode in ("shrink", "both"))
            except Exception as e:
                log.warning("market weather unavailable: %s", e)
        threading.Thread(target=work, daemon=True, name="weather").start()

    def _weather_gate(self, proposal, row):
        if self.weather is None or self.cfg.weather == "off":
            return None
        return self.weather.gate(proposal, row)

    def _price_gate(self, proposal, row):
        """Only for decisions on fresh bars (not the warm-start replay of old history)."""
        if self.prices is None:
            return None
        now = pd.Timestamp.now(tz=self.tz).tz_localize(None)
        if now - row.name > pd.Timedelta(minutes=15):
            return None
        ok, why = self.prices.check(proposal.symbol, float(row.close), self.cfg.price_check_pct)
        return None if ok else {"block": True, "why": why}

    def _save_journal(self, extra: list[dict] | None = None) -> None:
        rows = self.desk.journal[self._journal_saved:] + (extra or [])
        self._journal_saved = len(self.desk.journal)
        if not rows:
            return
        try:
            self.journal_dir.mkdir(parents=True, exist_ok=True)
            day = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
            with open(self.journal_dir / f"{day}.jsonl", "a", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, default=str) + "\n")
        except OSError as e:  # a full disk must never stop trading
            log.warning("could not save the journal: %s", e)

    def warm_start(self, days: int = 10) -> None:
        """Replay recent history so analyst weights and the performance monitor
        begin with evidence, then reset the books to the real account."""
        cfg, desk = self.cfg, self.desk
        # Positions this desk didn't open (another bot, or you by hand) are left alone. Positions
        # its own journal shows it opened and never closed (the desk was restarted, or the market
        # closed early) are leftovers: the next reconcile closes them, since a day trader should
        # never carry a position it isn't managing.
        held = {s: q for s, q in self.broker.positions().items() if q and s in self.symbols}
        mine = self._own_open_positions()
        self.leftovers = {s: q for s, q in held.items() if mine.get(s, 0) * q > 0}
        self.hands_off = {s: q for s, q in held.items() if s not in self.leftovers}
        for s, q in self.hands_off.items():
            log.warning("%s is already held in the account (%g shares) - the desk will not trade it", s, q)
        for s, q in self.leftovers.items():
            log.warning("%s (%g) was opened by this desk and left open - it will be closed", s, q)
        if self.leftovers:
            now = str(pd.Timestamp.now(tz="America/New_York").tz_localize(None))
            self._save_journal([{"time": now, "symbol": s, "event": "LEFTOVER", "qty": q,
                                 "why": "opened by the desk before a restart or an early close; closing it"}
                                for s, q in self.leftovers.items()])
        for s, df in self.broker.bars(self.symbols, days=days).items():
            self.history[s] = df
            done = compute_features(df, cfg.strategy.opening_range_bars, open_session=True,
                                    crypto=cfg.crypto).iloc[:-1]  # newest may be forming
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
        # The replay's day is not the real day: start today's risk limits from the account.
        try:
            day_start = float(getattr(self.broker, "last_equity", self.broker.equity)())
        except Exception:
            day_start = desk.portfolio.equity()
        r = desk.risk
        r.day_start_equity = day_start
        r.halted_for_day = False
        r.trades_today, r.lost_today, r.loss_streak = {}, {}, 0
        r.settled_cash, r.bought_today = desk.portfolio.equity(), 0.0
        r.on_mark(desk.portfolio.equity())  # already down by the daily limit: halted, as it should be
        self.ordered |= set(self.leftovers)
        self.own.update({x: q for x, q in self.leftovers.items() if x in self.shared})
        self._journal_saved = len(desk.journal)
        log.info("warm start done on %d symbols; monitor live=%s t=%.2f", len(self.symbols), desk.monitor.live,
                 desk.monitor.t_stat)

    def _own_open_positions(self, days: int = 14) -> dict[str, float]:
        """Symbols whose latest real (not shadow) entry or exit in the journal is an entry:
        symbol -> the entry's quantity. Both desks share the journal folder."""
        last: dict[str, float] = {}
        net: dict[str, float] = {}
        cutoff = (pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        try:
            files = sorted(p for p in self.journal_dir.glob("*.jsonl") if p.stem >= cutoff)
        except OSError:
            return {}
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                ev, sym = r.get("event"), r.get("symbol")
                if ev == "ENTRY" and r.get("qty"):
                    last[sym] = float(r["qty"])
                elif ev in ("EXIT", "LEFTOVER CLOSED"):
                    last.pop(sym, None)
                # What the desk actually sent to the broker: an exit the broker rejected, or an
                # entry sent just before a restart, still counts as the desk's own position.
                if ev == "ORDER SENT" and r.get("qty"):
                    net[sym] = net.get(sym, 0.0) + float(r["qty"])
                elif ev == "LEFTOVER CLOSED":
                    net.pop(sym, None)
        for sym, q in net.items():
            if abs(q) > 1e-9 and sym not in last:
                last[sym] = q
        return last

    def _fresh_bars(self) -> dict[str, pd.DataFrame]:
        """Merge only the newest bars into each symbol's history (one small batched request)."""
        seen = [t for s, t in self.last_seen.items() if s in self.history]
        if len(seen) < len(self.symbols) or not seen:
            fresh = self.broker.bars(self.symbols, days=5)
        else:
            since = (min(seen) - pd.Timedelta(minutes=30)).tz_localize(self.tz).tz_convert("UTC")
            fresh = self.broker.bars(self.symbols, start=since.to_pydatetime())
        for s, df in fresh.items():
            h = pd.concat([self.history.get(s, df.iloc[:0]), df])
            h = h[~h.index.duplicated(keep="last")].sort_index()
            days_ = h.index.normalize().unique()
            self.history[s] = h[h.index.normalize() >= days_[max(0, len(days_) - self.HISTORY_SESSIONS)]]
        return {s: self.history[s] for s in fresh}

    def step(self) -> bool:
        """Process any newly closed bars and reconcile. Returns True if anything happened."""
        self.refresh_weather()
        clock = self._read_clock()
        self.market_open = clock["is_open"]
        if not self.market_open:
            return False
        now = pd.Timestamp.now(tz=self.tz).tz_localize(None)
        if self._session_day != now.normalize():  # a new trading day
            self._session_day = now.normalize()
            self.closing = self.desk.closing = False
            self._release_shared()
        if self.next_close is not None and not self.cfg.crypto:
            # Read on every poll, so an early close (1 PM on Christmas Eve) is never missed, even
            # when one clock read fails or the desk started mid-day.
            self.session_bars = AlpacaBroker.bars_until(self.next_close) or self.session_bars
        progressed = False
        if self.leftovers:  # close what an earlier run left open, before anything else
            self.reconcile()
        if self._in_closing_window():
            return self._closing_bell(now)
        for s, df in self._fresh_bars().items():
            f = compute_features(df, self.cfg.strategy.opening_range_bars, open_session=True, crypto=self.cfg.crypto,
                                 session_bars=self.session_bars)
            closed = f[f.index + pd.Timedelta(minutes=5) <= now]
            for ts, row in closed[closed.index > self.last_seen.get(s, pd.Timestamp.min)].iterrows():
                self.desk.on_bar(s, row)
                self.last_seen[s] = ts
                progressed = True
        if progressed:
            self.desk.mark_equity(now)
            self.reconcile()
        return progressed

    CLOSE_GUARD_MIN = 7  # minutes before the real close: stop opening, close everything the desk owns

    def _read_clock(self) -> dict:
        reader = getattr(self.broker, "clock", None)
        if reader is None:  # simple test brokers: no closing time known
            self.next_close = None
            return {"is_open": self.broker.market_open(), "next_close": None}
        c = reader()
        self.next_close = c.get("next_close")
        return c

    def minutes_to_close(self) -> float | None:
        if self.next_close is None:
            return None
        return (pd.Timestamp(self.next_close) - pd.Timestamp.now(tz="UTC")).total_seconds() / 60

    def _in_closing_window(self) -> bool:
        m = self.minutes_to_close()
        return m is not None and m <= self.CLOSE_GUARD_MIN

    def _closing_bell(self, now: pd.Timestamp) -> bool:
        """The safety net that does not depend on bars arriving: from a few minutes before the real
        close, take no new trades and close every position the desk owns, at the broker as well as
        in the desk's books. Called on every poll in the window, so a rejected or lost closing
        order is sent again until the account is flat."""
        did = False
        if not self.closing:
            self.closing = self.desk.closing = True
            n = self.desk.close_all(now, "closing bell: the market closes in a few minutes")
            mins = self.minutes_to_close() or 0
            self._save_journal([{"time": str(now), "symbol": "*", "event": "CLOSING BELL",
                                 "closed": n, "why": f"{mins:.0f} minutes to the close (from the market clock)"}])
            did = True
        held = {s: q for s, q in self.broker.positions().items()
                if q and s in self.symbols and s not in self.hands_off}
        if held:
            self.reconcile()
            did = True
        return did

    def _release_shared(self) -> None:
        """At the start of a trading day, a shared symbol the other bot no longer holds is back in play."""
        free = [x for x in self.shared if x in self.hands_off]
        if not free:
            return
        try:
            held = self.broker.positions()
        except Exception as e:
            log.warning("could not read positions to release shared symbols: %s", e)
            return
        for x in free:
            if not held.get(x):
                self.hands_off.pop(x)
                self.own[x] = 0
                log.info("%s: the account holds none now - the desk may trade it again today", x)

    def _hand_back_if_shared(self, s: str, h: float, sent: list) -> bool:
        """For a symbol another bot also trades: True (and the symbol is left alone from now on) when
        the account holds shares that aren't the desk's. The desk then sells only its own shares."""
        mine = self.own.get(s, 0)
        if h == 0 or (mine and h * mine > 0 and abs(h) <= abs(mine)):
            self.own[s] = h  # everything held is the desk's (an order that was rejected or part-filled)
            return False
        outside = h - mine
        now = str(pd.Timestamp.now(tz="America/New_York").tz_localize(None))
        if mine:
            try:
                self.broker.market_order(s, -mine)
                sent.append({"time": now, "symbol": s, "event": "ORDER SENT", "qty": -mine})
            except Exception as e:
                log.warning("could not sell the desk's own %s (%g): %s", s, mine, e)
        self.own[s] = 0
        self.hands_off[s] = outside
        pos = self.desk.portfolio.get(s)
        if pos is not None:  # the desk's books: that position is gone
            self.desk._exit(s, self.desk.portfolio.marks.get(s, pos.entry_price),
                            pd.Series(dtype=float, name=pd.Timestamp(now)), "shared symbol: another bot is trading it")
        self.desk.pending_entries.pop(s, None)
        sent.append({"time": now, "symbol": s, "event": "SHARED", "qty": outside,
                     "why": f"{outside:g} shares that aren't the desk's appeared; sold only the desk's own "
                            f"{mine:g} and leaving {s} alone for the rest of the day"})
        log.warning("%s: %g shares aren't the desk's - sold its own %g, hands off", s, outside, mine)
        return True

    def reconcile(self) -> None:
        """Send every order needed to match the desk's targets. One rejected order never
        blocks the others; a flip from long to short is sent as close-then-open."""
        want = {} if self.closing else target_positions(self.desk)
        have = self.broker.positions()
        try:
            working = getattr(self.broker, "open_orders", lambda: set())()
        except Exception as e:  # can't tell: carry on as before rather than stall
            log.warning("could not read open orders: %s", e)
            working = set()
        errors, sent = [], []
        for s in sorted(set(want) | set(have)):
            if s not in self.symbols or s in self.hands_off:
                continue
            w, h = want.get(s, 0), have.get(s, 0)
            # Shared symbols first: the account can match the desk's target by chance with shares
            # that aren't the desk's (the other bot bought the same amount).
            if s in self.shared and s not in working and self._hand_back_if_shared(s, h, sent):
                continue
            if w == h:
                continue
            if s in working:
                continue  # an order is still working: sending another could double it
            if w == 0 and h and s not in self.ordered and s not in self.leftovers and self.desk.portfolio.get(s) is None:
                # Bought after the desk started, and not by the desk (you, by hand, or another bot).
                self.hands_off[s] = h
                log.warning("%s (%g) appeared in the account without a desk order - leaving it alone", s, h)
                continue
            # Crypto fees come out of the coins bought, so the account holds slightly less than
            # ordered. Treat that as filled rather than buying the gap again and again.
            if self.cfg.crypto and w and h and (w > 0) == (h > 0) and abs(w - h) <= 0.01 * abs(w):
                continue
            legs = [-h, w] if h and w and (h > 0) != (w > 0) else [w - h]
            for qty in legs:
                try:
                    self.broker.market_order(s, qty)
                    self.ordered.add(s)
                    if s in self.shared:
                        self.own[s] = self.own.get(s, 0) + qty
                    sent.append({"time": str(pd.Timestamp.now(tz="America/New_York").tz_localize(None)),
                                 "symbol": s, "event": "ORDER SENT", "qty": qty})
                    if s in self.leftovers and w == 0:
                        self.leftovers.pop(s)
                        sent.append({"time": sent[-1]["time"], "symbol": s, "event": "LEFTOVER CLOSED", "qty": qty})
                except Exception as e:  # e.g. not shortable, halted, buying power
                    msg = getattr(getattr(e, "response", None), "text", "") or str(e)
                    errors.append(f"{s}: {msg[:160]}")
                    log.warning("order for %s (%g) rejected: %s", s, qty, msg[:200])
                    break
        self.order_errors = (errors + self.order_errors)[:20]
        now = str(pd.Timestamp.now(tz="America/New_York").tz_localize(None))
        self._save_journal(sent + [{"time": now, "event": "ORDER REJECTED", "detail": e} for e in errors])
        log.info("equity=%.2f trading_live=%s t=%.2f", self.broker.equity(), self.desk.trading_live,
                 self.desk.monitor.t_stat)


def run_live(symbols: list[str], cfg: TraderConfig | None = None, live: bool = False, poll_seconds: int = 20) -> None:
    session = LiveSession(symbols, cfg, live)
    session.warm_start()
    while True:
        session.step()
        time.sleep(poll_seconds if session.market_open else 60)
