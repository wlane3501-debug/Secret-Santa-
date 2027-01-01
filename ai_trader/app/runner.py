"""Runs the desk in a background thread and exposes thread-safe state + controls.

Modes:
* demo   - replays an endless simulated market at a watchable speed (no broker).
* alpaca - drives a LiveSession against an Alpaca paper (or, explicitly, live) account.
"""

from __future__ import annotations

import logging
import math
import queue
import threading
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from ..backtest import run_backtest
from ..config import TraderConfig
from ..data import synthetic_market
from ..features import compute_features
from ..heroes import comms, hero_states, research_asks
from ..orchestrator import Desk
from ..consumer import consumer_pulse, gemini_prompt
from ..housing import housing_watch
from ..lab.forward import ForwardTournament
from ..lab.positions import PositionTest, default_start
from ..lab.tournament import Tournament
from ..research.gemini import GeminiResearcher
from ..sources import Sources

log = logging.getLogger(__name__)

CONTROL_ACTIONS = {"pause", "resume", "paper", "allow_live", "flatten"}


def _num(x, nd=2):
    """JSON-safe rounding (NaN/inf -> None, numpy -> python)."""
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if math.isfinite(x) else None


def clean(x):
    """Make anything JSON-safe: numpy -> python, NaN/inf -> None, tuples -> lists."""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        x = float(x)
        return x if math.isfinite(x) else None
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, pd.Timestamp):
        return str(x)
    return x


def downsample(points: list, n: int = 400) -> list:
    if len(points) <= n:
        return points
    step = len(points) / n
    out = [points[int(i * step)] for i in range(n)]
    out[-1] = points[-1]
    return out


class DeskRunner:
    def __init__(self, mode: str = "demo", symbols: list[str] | None = None, cfg: TraderConfig | None = None,
                 speed: float = 8.0, trend_strength: float = 2.5, live: bool = False):
        self.mode = mode
        self.cfg = cfg or TraderConfig()
        self.speed = speed  # demo: timestamps per second
        self.trend_strength = trend_strength
        self.lock = threading.RLock()
        self.clock: pd.Timestamp | None = None
        self._fwd_cache: dict | None = None
        self.error: str | None = None
        self.session = None
        self._stop = threading.Event()
        if mode == "alpaca":
            from ..live import LiveSession

            self.session = LiveSession(symbols or ["SPY"], self.cfg, live=live)
            self.desk = self.session.desk
            self.account = "live" if live else "paper"
        else:
            self.desk = Desk(self.cfg)
            self.account = "demo"
        self.symbols = symbols or [f"SYN{i}" for i in range(3)]
        self.research = GeminiResearcher(self.cfg.research)
        if mode == "demo":
            self.research.status = ("standing by: research needs real tickers, the demo market is simulated"
                                    if self.research.available else "not connected (no GEMINI_API_KEY)")
        self._last_research = 0.0
        self._research_thread: threading.Thread | None = None
        # Proving Ground: a simulated 90-day tournament on demand, and the forward one that runs as days pass.
        self.tournament = Tournament()
        self.forward: ForwardTournament | None = None
        self.postest: PositionTest | None = None
        self._forward_q: queue.Queue = queue.Queue()
        self._last_catchup = 0.0
        # Market intelligence (consumer + housing), refreshed in the background.
        self.sources = Sources()
        self.intel: dict = {"status": "not loaded yet"}
        self._intel_lock = threading.Lock()
        from ..crowd import CrowdWatch
        self.crowd = CrowdWatch()
        self._crowd_thread = None
        self._intel_thread: threading.Thread | None = None
        from .procs import Academy, Battle, Peer

        self.peer = Peer("crypto" if self.cfg.crypto else "stocks", None, None)  # set by the CLI
        self.academy = Academy()
        self.battle = Battle()
        self.kalshi = None  # the Kalshi paper bot, when the CLI turns it on (--kalshi)
        from ..sentinel import Sentinel, claude_diagnoser

        # The incident watcher: records every crash, freeze, error and restart with its cause.
        name = "demo" if mode == "demo" else ("crypto" if self.cfg.crypto else "stocks")
        self.sentinel = Sentinel(name, ai=None if self.cfg.zero_cost else claude_diagnoser())
        from ..memory import cap_mb

        # 8 GB PCs: a desk that grows past this is restarted fresh by the keep-alive watcher.
        self.sentinel.mem_cap = cap_mb(600 if self.cfg.crypto else 1000)
        self.heartbeat = time.time()  # the desk loop touches this every pass (see healthy())
        self.restarts = 0
        self.thread = threading.Thread(target=self._run, daemon=True, name="desk")
        threading.Thread(target=self._forward_worker, daemon=True, name="forward").start()

    # -- lifecycle --------------------------------------------------------
    def start(self) -> "DeskRunner":
        self.sentinel.heartbeat = lambda: self.heartbeat
        self.sentinel.start()
        self.thread.start()
        self.sentinel.watch_thread("desk loop thread", self.thread)
        if self.kalshi is not None:
            self.kalshi.start()
            self.sentinel.watch_thread("Kalshi bot", self.kalshi.thread)
        self.refresh_intel()
        return self

    # -- Proving Ground (forward 90 days) ---------------------------------------
    def _forward_worker(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._forward_q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                job()
            except Exception:
                log.exception("forward tournament step failed")
            finally:
                import gc

                gc.collect()  # the catch-up reads many days of bars: hand that memory back

    def _forward_alpaca(self) -> None:
        """Start (or resume) the real-data forward tournament and catch up on finished sessions."""
        path = Path.home() / ".ai_trader" / "proving_ground" / "forward_alpaca.pkl"
        if self.forward is None:
            ft = ForwardTournament.load_or_new(path, source="real market data (Alpaca, paper)",
                                               symbols=self.symbols, start=date.today())
            if ft.symbols != self.symbols and not ft.processed:
                # the list changed before the contest really started: start it on the new list
                ft = ForwardTournament(source=ft.source, symbols=self.symbols, start=ft.start, path=path)
            elif ft.symbols != self.symbols:
                log.info("forward tournament keeps its original %d symbols for a fair 90 days", len(ft.symbols))
            self.forward = ft
        if self.postest is None and not getattr(self.cfg, "crypto", False):
            self.postest = PositionTest.load_or_new(Path.home() / ".ai_trader" / "proving_ground" / "positions_2v5.pkl",
                                                    self.cfg, self.symbols, default_start())
        self._postest_catchup()
        ft, broker = self.forward, self.session.broker
        now = pd.Timestamp.now(tz="America/New_York").tz_localize(None)
        last = date.fromisoformat(ft.processed[-1]) if ft.processed else None
        for day in pd.bdate_range(ft.start, min(now.normalize(), pd.Timestamp(ft.end))):
            d = day.date()
            if last and d <= last:
                continue
            if d == now.date() and now.hour < 16:
                break  # today's session isn't finished
            end = (day + pd.Timedelta(hours=23)).tz_localize("America/New_York").to_pydatetime()
            bars = broker.bars(ft.symbols, days=8, end=end)
            if any((df.index.normalize() == day).any() for df in bars.values()):
                ft.process_day(d, bars)

    # -- market intelligence ----------------------------------------------------
    def refresh_intel(self, force: bool = False) -> dict:
        busy = self._intel_thread is not None and self._intel_thread.is_alive()
        if busy:
            return self.intel_state()
        fresh = time.time() - self.intel.get("updated", 0) < 6 * 3600
        if fresh and not force:
            return self.intel_state()

        def work():
            with self._intel_lock:
                self.intel["status"] = "loading"
            try:
                pulse = consumer_pulse(self.sources)
                house = housing_watch(self.sources)
                try:
                    from ..housing_analyst import analyze
                    km = getattr(self.kalshi, "housing_markets", None) if self.kalshi else None
                    house["analyst"] = analyze(house, km)
                except Exception as e:
                    log.warning("housing analyst failed: %s", e)
                if not pulse["offline"]:
                    pulse["ai_brief"] = self.research.brief("consumer", gemini_prompt(pulse))
                advisors = None
                if not self.cfg.crypto:  # one set of reads (the stock desk's), not one per desk
                    try:
                        from ..advisors import run_all
                        snap = self.snapshot()
                        money = {k: snap.get(k) for k in ("equity", "day_pnl", "total_return_pct", "drawdown_pct",
                                                          "trades_today", "wins_today")}
                        money["open_positions"] = len(snap.get("positions") or [])
                        advisors = run_all(self.sources, list(self.symbols), money)
                    except Exception as e:
                        log.warning("advisors failed: %s", e)
                result = {"consumer": pulse, "housing": house, "advisors": advisors, "updated": time.time(), "status": "ready",
                          "fred": self.sources.has_fred, "errors": dict(self.sources.errors)}
            except Exception as e:
                log.exception("intel refresh failed")
                result = {**self.intel, "status": f"error: {type(e).__name__}: {e}"}
            with self._intel_lock:
                self.intel = result
        self._intel_thread = threading.Thread(target=work, daemon=True, name="intel")
        self._intel_thread.start()
        return self.intel_state()

    def crowd_state(self, force: bool = False) -> dict:
        """What traders online are trading (refreshed in the background, every 15 minutes)."""
        busy = self._crowd_thread is not None and self._crowd_thread.is_alive()
        stale = force or not self.crowd.data or time.time() - self.crowd.data.get("time", 0) > self.crowd.ttl
        if stale and not busy:
            self._crowd_thread = threading.Thread(target=lambda: self.crowd.refresh(list(self.symbols), force=force),
                                                  daemon=True, name="crowd")
            self._crowd_thread.start()
        return clean(dict(self.crowd.data) or {"loading": True})

    def intel_state(self) -> dict:
        with self._intel_lock:
            return clean(dict(self.intel))

    def _phase(self) -> dict:
        """Where the trading day is, by the desk's clock (Eastern; crypto: UTC days)."""
        sc = self.desk.cfg.strategy
        if self.desk.cfg.crypto:
            return self._crypto_phase()
        first = 9 * 60 + 30 + 5 * (sc.no_entry_first_bars + 1)
        live_day = self.desk.cfg.bars_per_day - (1 if self.mode == "alpaca" else 0)  # live acts on 15:50 last
        last = 9 * 60 + 30 + 5 * (live_day - sc.no_entry_last_bars)
        hm = lambda m: f"{m // 60 if m // 60 <= 12 else m // 60 - 12}:{m % 60:02d}"
        if self.mode == "alpaca" and self.session is not None and not self.session.market_open:
            return {"name": "closed", "text": "Market closed", "first": hm(first), "last": hm(last)}
        now = (self.clock.hour * 60 + self.clock.minute) if self.clock is not None else 0
        if now < first:
            name, text = "learning", f"Watching and learning until {hm(first)} ET. No trades yet"
        elif now < last:
            name, text = "trading", f"Trading window open until {hm(last)} ET"
        else:
            name, text = "closing", "Managing open trades only. All flat by the close"
        return {"name": name, "text": text, "first": hm(first), "last": hm(last)}

    def _crypto_phase(self) -> dict:
        sc, bpd = self.desk.cfg.strategy, self.desk.cfg.bars_per_day
        now = pd.Timestamp.now(tz="UTC")
        bar = (now.hour * 60 + now.minute) // 5

        def et(b: int) -> str:
            t = (now.normalize() + pd.Timedelta(minutes=5 * b)).tz_convert("America/New_York")
            return f"{t:%I:%M %p}".lstrip("0")
        first, last = et(sc.no_entry_first_bars + 1), et(bpd - sc.no_entry_last_bars)
        if bar <= sc.no_entry_first_bars:
            name, text = "learning", f"New crypto day: watching and learning until {first} ET"
        elif bar < bpd - sc.no_entry_last_bars:
            name, text = "trading", f"Crypto trading 24/7. Today's window is open until {last} ET"
        else:
            name, text = "closing", "Managing open trades only. All flat when the UTC day ends"
        return {"name": name, "text": text, "first": first, "last": last}

    def _postest_catchup(self) -> None:
        """Feed every finished session the 2-vs-5 test hasn't seen yet (same real bars to both)."""
        pt = self.postest
        if pt is None:
            return
        broker = self.session.broker
        now = pd.Timestamp.now(tz="America/New_York").tz_localize(None)
        last = date.fromisoformat(pt.processed[-1]) if pt.processed else None
        for day in pd.bdate_range(pt.start, now.normalize()):
            d = day.date()
            if last and d <= last:
                continue
            if d == now.date() and now.hour < 16:
                break
            end = (day + pd.Timedelta(hours=23)).tz_localize("America/New_York").to_pydatetime()
            bars = broker.bars(pt.symbols, days=8, end=end)
            if any((df.index.normalize() == day).any() for df in bars.values()):
                pt.process_day(d, bars)

    def postest_state(self) -> dict:
        pt = self.postest
        if pt is None:
            return {"status": "waiting", "note": "Starts the next time the market is closed (it replays the last 4 weeks first)."}
        if not pt.lock.acquire(timeout=0.5):
            return {**(getattr(self, "_pt_cache", None) or {"status": "running"}), "updating": True}
        try:
            self._pt_cache = clean(pt.snapshot())
        finally:
            pt.lock.release()
        return self._pt_cache

    def forward_state(self) -> dict:
        if self.forward is None:
            return {"status": "waiting", "note": "Starts with the first completed trading day."}
        ft = self.forward
        # A day with many stocks takes a while to process: show the last results meanwhile.
        if not ft.lock.acquire(timeout=0.5):
            return {**(self._fwd_cache or {"status": "running"}), "updating": True}
        try:
            self._fwd_cache = clean({"status": "running", **ft.snapshot()})
        finally:
            ft.lock.release()
        return self._fwd_cache

    def performance(self) -> dict:
        """Top earners and losers for the latest day, 7 days and 30 days (cached for a minute)."""
        import time as _time
        from datetime import datetime, timedelta, timezone

        from ..performance import closes_from_fills, demo_closes, summarize

        cached = getattr(self, "_perf_cache", None)
        if cached and _time.time() - cached[0] < 60 and self.mode == "alpaca":
            return cached[1]
        if self.mode == "alpaca":
            after = datetime.now(timezone.utc) - timedelta(days=35)
            mine = set(self.session.symbols)
            fills = [f for f in self.session.broker.fills(after) if f["symbol"] in mine]  # not the other bot's
            # What was already held when the window opened (now minus everything since), so a
            # trade that started before the window isn't mistaken for a new one.
            held = {s: q for s, q in self.session.broker.positions().items() if s in mine}
            start = dict(held)
            for f in fills:
                start[f["symbol"]] = start.get(f["symbol"], 0.0) - f["qty"]
            closes = closes_from_fills(fills, start)
            for c in closes:
                c["time"] = c["time"].tz_convert(self.session.tz).tz_localize(None)
            now = pd.Timestamp.now(tz=self.session.tz).tz_localize(None)
            source = "Alpaca paper account fills" if self.account == "paper" else "Alpaca account fills"
        else:
            with self.lock:
                closes = demo_closes(self.desk.portfolio.trades)
                now = self.clock if self.clock is not None else pd.Timestamp.now()
            source = "simulated demo trades"
        out = clean({**summarize(closes, now, crypto=self.cfg.crypto), "source": source})
        self._perf_cache = (_time.time(), out)
        self._closes = (closes, now)
        return out

    def _weather(self) -> dict | None:
        w = getattr(self.session, "weather", None) if self.session else None
        if w is None:
            return None
        try:
            return clean(w.for_day(pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()))
        except Exception:
            return None

    def desk_result(self) -> dict:
        """This desk's own money, separate from the other desk that shares the paper account:
        what it banked today, what its open positions are up or down, and banked this week and
        month. The account balance mixes both desks; this doesn't (cached for 20 seconds)."""
        import time as _time

        cached = getattr(self, "_result_cache", None)
        if cached and _time.time() - cached[0] < 20:
            return cached[1]
        perf = self.performance()
        closes, now = getattr(self, "_closes", ([], pd.Timestamp.now()))
        today = pd.Timestamp(now).normalize()
        banked = sum(c["pnl"] for c in closes if c["time"] >= today)
        won = sum(1 for c in closes if c["time"] >= today and c["pnl"] > 0)
        n = sum(1 for c in closes if c["time"] >= today)
        open_total = open_today = 0.0
        if self.mode == "alpaca":
            try:
                skip = set(self.session.hands_off)
                for sym, d in self.session.broker.position_details().items():
                    if sym in self.session.symbols and sym not in skip:
                        open_total += d["unrealized"]
                        open_today += d["unrealized_today"]
            except Exception as e:  # the result is a nicety: never break the page over it
                log.warning("could not read open positions: %s", e)
        else:
            with self.lock:
                pf = self.desk.portfolio
                for sym, p in pf.positions.items():
                    if not p.shadow:
                        open_total += (pf.marks.get(sym, p.entry_price) - p.entry_price) * p.qty
                open_today = open_total
        periods = perf.get("periods", {})
        out = clean({"market": "crypto" if self.cfg.crypto else "stocks",
                     "today": round(banked + open_today, 2), "banked_today": round(banked, 2),
                     "open": round(open_total, 2), "trades_today": n, "won_today": won,
                     "week": (periods.get("week") or {}).get("total"), "month": (periods.get("month") or {}).get("total"),
                     "month_win_rate": (periods.get("month") or {}).get("win_rate"),
                     "kalshi": self.kalshi_balance()})
        self._result_cache = (_time.time(), out)
        return out

    def kalshi_balance(self) -> dict | None:
        """The Kalshi paper bankroll (it runs with the stock desk; None here otherwise)."""
        bot = self.kalshi
        if bot is None:
            return None
        with bot.lock:
            eq, start = bot.equity(), bot.book["start"]
            open_n = sum(1 for b in bot.book["bets"] if b["status"] == "open")
        return {"balance": round(eq, 2), "start": start, "pnl": round(eq - start, 2), "open_bets": open_n}

    def balances(self, peer_result: dict | None = None) -> dict:
        """Stocks, crypto, Kalshi and the total, each in dollars.

        Both desks trade ONE Alpaca paper account, so its balance is split by what the money is in
        right now: crypto = what the crypto held is worth; stocks = everything else in the account
        (cash and stocks, including positions the desk doesn't manage). Kalshi is its own paper
        bankroll. The total adds the account and Kalshi."""
        import time as _time

        cached = getattr(self, "_bal_cache", None)
        if cached and _time.time() - cached[0] < 20:
            return cached[1]
        kal = self.kalshi_balance() or (peer_result or {}).get("kalshi")
        if self.mode == "alpaca":
            broker = self.session.broker
            account = broker.equity()
            held = broker.holdings()
            crypto = sum(h["value"] for h in held if h["crypto"])
            outside = [h["symbol"] for h in held if not h["crypto"] and h["symbol"] in self.session.hands_off]
            source = "Alpaca paper account" if self.account == "paper" else "Alpaca account"
        else:
            with self.lock:
                account = self.desk.portfolio.equity()
            crypto = account if self.cfg.crypto else 0.0
            outside, source = [], "demo"
        stocks = account - crypto
        out = {"stocks": {"balance": round(stocks, 2), "outside": outside},
               "crypto": {"balance": round(crypto, 2)},
               "kalshi": kal,
               "account": round(account, 2),
               "total": round(account + (kal["balance"] if kal else 0.0), 2),
               "source": source}
        self._bal_cache = (_time.time(), out)
        return out

    def bars(self, symbol: str, n: int = 240) -> dict:
        with self.lock:
            log_ = self.desk.bar_log.get(symbol)
            if log_ is None:
                raise KeyError(symbol)
            rows = list(log_)[-n:]
            first = rows[0][0] if rows else None
            marks = [j for j in self.desk.journal if j.get("symbol") == symbol
                     and ("ENTRY" in j.get("event", "") or "EXIT" in j.get("event", ""))]
            marks = [m for m in marks if first is not None and pd.Timestamp(m["time"]) >= first]
            pos = self.desk.portfolio.get(symbol)
            last = self.desk.strategist.last.get(symbol, {})
        return clean({
            "symbol": symbol,
            "bars": [[str(r[0])] + [None if v is None else round(v, 4) for v in r[1:]] for r in rows],
            "markers": [{"time": m["time"], "event": m["event"], "price": m.get("price"),
                         "pnl": m.get("net_pnl")} for m in marks[-40:]],
            "position": None if pos is None else {"side": "long" if pos.qty > 0 else "short", "qty": abs(pos.qty),
                                                  "entry": pos.entry_price, "stop": pos.stop, "target": pos.target,
                                                  "paper": pos.shadow},
            "regime": last.get("regime"), "consensus": last.get("consensus"),
        })

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        """Run the desk forever: if anything breaks (a network outage at start-up, a bad bar, a bug),
        log it, wait a little longer each time (10 s up to 5 min) and start the loop again."""
        wait = 10.0
        while not self._stop.is_set():
            started = time.time()
            try:
                self._run_demo() if self.mode == "demo" else self._run_alpaca()
                return  # asked to stop
            except Exception as e:  # surface to the app and recover instead of dying
                log.exception("desk loop failed; restarting it in %.0f s", wait)
                self.error = f"{type(e).__name__}: {e} (restarting in {wait:.0f} s)"
                self.restarts += 1
            if time.time() - started > 1800:
                wait = 10.0  # it ran fine for a while: this is a new problem, retry quickly
            self._stop.wait(wait)
            wait = min(300.0, wait * 2)

    def healthy(self) -> tuple[bool, str]:
        """For the keep-alive watcher: is the desk loop alive and still ticking?"""
        if not self.thread.is_alive():
            return False, "desk thread is not running"
        quiet = time.time() - self.heartbeat
        if quiet > 900:
            return False, f"desk loop has not ticked for {quiet:.0f} s"
        from ..memory import process_mb

        mine, cap = process_mb(), self.sentinel.mem_cap
        if mine and cap and mine > cap:
            return False, f"using {mine:.0f} MB of memory (cap {cap:.0f} MB): restart it fresh"
        return True, "ok"

    def _run_alpaca(self) -> None:
        with self.lock:
            self.session.warm_start()
        while not self._stop.is_set():
            self.heartbeat = time.time()
            try:
                with self.lock:
                    if self.session.step():
                        self.clock = pd.Timestamp.now(tz=self.session.tz).tz_localize(None)
                self.error = None
            except Exception as e:  # network blips shouldn't kill the desk
                log.warning("step failed: %s", e)
                self.error = f"{type(e).__name__}: {e}"
            try:
                if self.sentinel.pc_low:
                    pass  # the PC is short of memory: skip optional background work until it frees up
                elif self.session.market_open:
                    self._maybe_research()
                elif time.time() - self._last_catchup > 3600:
                    self._last_catchup = time.time()
                    self._forward_q.put(self._forward_alpaca)
            except Exception as e:
                log.warning("research/catch-up step failed: %s", e)
            self._stop.wait(20 if self.session.market_open else 60)

    def _maybe_research(self) -> None:
        """Brief the heroes' second brain on a schedule, in its own thread (Gemini can be slow)."""
        due = time.time() - self._last_research >= self.cfg.research.refresh_minutes * 60
        busy = self._research_thread is not None and self._research_thread.is_alive()
        if not self.research.available or not due or busy:
            return
        self._last_research = time.time()
        with self.lock:
            ctx = {}
            for sym, last in self.desk.strategist.last.items():
                ctx[sym] = {"last_price": round(last["close"], 2), "regime": last["regime"],
                            "desk_consensus": round(last["consensus"], 2)}
        if not ctx:
            return

        def work():
            self.research.research(ctx, research_asks())
            with self.lock:
                self.desk.risk.research_flags = self.research.risk_flags()
                self.desk.risk.elevated_multiplier = self.cfg.research.elevated_size_multiplier
        self._research_thread = threading.Thread(target=work, daemon=True, name="research")
        self._research_thread.start()

    def _run_demo(self) -> None:
        start, chunk, history = pd.Timestamp("2026-01-05"), 0, {}
        prices = {s: 50 + 30 * i for i, s in enumerate(self.symbols)}
        while not self._stop.is_set():
            self.heartbeat = time.time()
            data = {}
            for i, s in enumerate(self.symbols):
                new = synthetic_market(days=10, seed=1000 * chunk + i, start=str(start.date()),
                                       start_price=prices[s], trend_strength=self.trend_strength)
                # Keep a few days of history so indicators are warm across chunks.
                data[s] = (pd.concat([history[s], new]) if s in history else new, new.index[0])
            feats = {s: compute_features(df, self.cfg.strategy.opening_range_bars) for s, (df, _) in data.items()}
            rows = {s: f[f.index >= data[s][1]].to_dict("index") for s, f in feats.items()}
            timeline = sorted(set().union(*(r.keys() for r in rows.values())))
            if self.forward is None:
                self.forward = ForwardTournament("simulated demo market (fast-forward)", self.symbols,
                                                 start=timeline[0].date())
            prev_day = None
            for ts in timeline:
                if self._stop.is_set():
                    return
                if prev_day is not None and ts.normalize() != prev_day:
                    self._queue_forward_day(prev_day, {s: df for s, (df, _) in data.items()})
                prev_day = ts.normalize()
                with self.lock:
                    for s in self.symbols:
                        r = rows[s].get(ts)
                        if r is not None:
                            self.desk.on_bar(s, pd.Series(r, name=ts))
                    self.desk.mark_equity(ts)
                    self.clock = ts
                time.sleep(1.0 / self.speed)
            if prev_day is not None:
                self._queue_forward_day(prev_day, {s: df for s, (df, _) in data.items()})
            for s, (df, _) in data.items():
                history[s] = df.iloc[-5 * self.cfg.bars_per_day:]
                prices[s] = float(df["close"].iloc[-1])
            start = pd.bdate_range(timeline[-1].normalize() + pd.Timedelta(days=1), periods=1)[0]
            chunk += 1

    def _queue_forward_day(self, day: pd.Timestamp, frames: dict) -> None:
        ft = self.forward
        if ft is None or ft.finished:
            return
        bars = {s: df[df.index.normalize() == day] for s, df in frames.items()}
        self._forward_q.put(lambda: ft.process_day(day.date(), bars))

    # -- operator controls (risk-reducing only) ----------------------------
    def command(self, action: str) -> dict:
        if action not in CONTROL_ACTIONS:
            raise ValueError(f"unknown action {action!r}")
        with self.lock:
            d = self.desk
            ts = self.clock or pd.Timestamp.now()
            if action == "pause":
                d.paused = True
                d.pending_entries.clear()  # an entry decided a moment ago would otherwise still be bought
            elif action == "resume":
                d.paused = False
            elif action == "paper":
                d.force_paper = True
            elif action == "allow_live":
                d.force_paper = False  # the performance monitor still decides
            elif action == "flatten":
                d.flatten_all(ts)
            if action != "flatten":
                d._log(ts, "*", "OPERATOR", action=action)
            if self.session is not None:
                self.session.reconcile()
            return self.snapshot()

    # -- read model for the app ---------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            d = self.desk
            pf, risk, mon = d.portfolio, d.risk, d.monitor
            equity = pf.equity()
            start = d.cfg.risk.starting_equity
            curve = [(str(t), v) for t, v in d.equity_curve]
            peak = max([v for _, v in d.equity_curve] + [start])
            friction = pf.total_commission + pf.total_slippage + pf.llm_spend
            day = self.clock.normalize() if self.clock is not None else None
            today = [t for t in pf.trades if day is not None and t.exit_time.normalize() == day]

            positions = []
            for s, p in pf.all_positions().items():
                mark = pf.marks.get(s, p.entry_price)
                upnl = p.qty * (mark - p.entry_price)
                positions.append({
                    "symbol": s, "side": "long" if p.qty > 0 else "short", "qty": abs(p.qty),
                    "entry": _num(p.entry_price, 4), "mark": _num(mark, 4), "stop": _num(p.stop, 4),
                    "target": _num(p.target, 4), "upnl": _num(upnl),
                    "r": _num((mark - p.entry_price) * p.direction / p.initial_risk if p.initial_risk else 0),
                    "paper": p.shadow, "since": str(p.entry_time),
                })

            if d.force_paper:
                capital_reason = "You switched the desk to shadow mode"
            elif mon.live and mon.t_stat >= mon.cfg.resume_t:
                capital_reason = f"Edge confirmed (t = {mon.t_stat:.2f})"
            elif mon.live:
                capital_reason = (f"Edge still positive (t = {mon.t_stat:.2f}); "
                                  f"returns to paper at {mon.cfg.pause_t}")
            elif len(mon.window) < mon.cfg.min_trades:
                capital_reason = f"Proving itself on paper: {len(mon.window)} of {mon.cfg.min_trades} trades"
            else:
                capital_reason = f"Edge not proven (t = {mon.t_stat:.2f}, needs {mon.cfg.resume_t})"

            skill = d.strategist.skill_report()
            watch = []
            for sym in self.symbols:
                bl = d.bar_log.get(sym)
                last = d.strategist.last.get(sym, {})
                if not bl:
                    continue
                session_bars = [b for b in bl if b[0].normalize() == bl[-1][0].normalize()]
                o = session_bars[0][1] if session_bars else None
                c = bl[-1][4]
                watch.append({"symbol": sym, "last": _num(c, 2), "open": _num(o, 2),
                              "chg_pct": _num(100 * (c / o - 1), 2) if o and c else None,
                              "high": _num(max(b[2] for b in session_bars), 2) if session_bars else None,
                              "low": _num(min(b[3] for b in session_bars), 2) if session_bars else None,
                              "volume": int(sum(b[5] or 0 for b in session_bars)),
                              "regime": last.get("regime"), "consensus": _num(last.get("consensus"), 2),
                              "agreement": _num(last.get("agreement"), 2),
                              "signals": {k: {"dir": v[0], "conf": _num(v[1], 2), "why": v[2]}
                                          for k, v in last.get("signals", {}).items()},
                              "spark": [_num(b[4], 2) for b in list(bl)[-60:]]})
            return {
                "watchlist": watch,
                "mode": self.mode, "account": self.account, "crypto": self.desk.cfg.crypto, "clock": str(self.clock) if self.clock is not None else None,
                "error": self.error,
                "status": {
                    "capital": "live" if d.trading_live else "paper",
                    "capital_reason": capital_reason,
                    "paused": d.paused, "force_paper": d.force_paper,
                    "killed": risk.killed, "kill_reason": risk.kill_reason,
                    "halted_today": risk.halted_for_day,
                    "hands_off": dict(self.session.hands_off) if self.session else {},
                    "order_errors": list(self.session.order_errors[:5]) if self.session else [],
                    "symbols": len(self.symbols), "max_positions": d.cfg.risk.max_open_positions,
                    "risk_per_trade": d.cfg.risk.risk_per_trade, "daily_loss_limit": d.cfg.risk.daily_loss_limit,
                    "max_drawdown": d.cfg.risk.max_drawdown, "entry_threshold": d.cfg.strategy.entry_threshold,
                    "min_agreement": d.cfg.strategy.min_agreement,
                    "phase": self._phase(),
                    "weather": self._weather(),
                    "weather_mode": d.cfg.weather, "price_check_pct": d.cfg.price_check_pct if d.cfg.crypto else None,
                },
                "equity": _num(equity), "start_equity": _num(start),
                "day_pnl": _num(equity - risk.day_start_equity),
                "day_pnl_pct": _num(100 * (equity / risk.day_start_equity - 1), 3),
                "total_return_pct": _num(100 * (equity / start - 1), 3),
                "drawdown_pct": _num(100 * (1 - equity / peak), 3),
                "costs": _num(friction), "llm_spend": _num(pf.llm_spend, 4),
                "profit_per_cost": _num((equity - start - pf.llm_spend) / friction) if friction > 0 else None,
                "trades_total": len(pf.trades), "paper_trades_total": len(pf.shadow_trades),
                "trades_today": len(today), "wins_today": sum(1 for t in today if t.net_pnl > 0),
                "positions": positions,
                "monitor": {"t": _num(mon.t_stat), "expectancy_r": _num(mon.expectancy, 3),
                            "n": len(mon.window), "min_trades": mon.cfg.min_trades,
                            "resume_t": mon.cfg.resume_t, "pause_t": mon.cfg.pause_t,
                            "switches": mon.switches[-5:]},
                "analysts": [{"name": k, "weight": v["weight"], "edge": v["avg_edge"], "n": v["graded_signals"]}
                             for k, v in skill.items()],
                "weight_range": [d.cfg.strategy.min_weight, d.cfg.strategy.max_weight],
                "rejections": dict(sorted(risk.rejections.items(), key=lambda kv: -kv[1])[:6]),
                "reviewer": {"enabled": d.cfg.llm.enabled, "calls": d.reviewer.calls, "vetoes": d.reviewer.vetoes,
                             "spent": _num(d.reviewer.spent, 4), "budget": d.cfg.llm.budget_usd},
                "journal": list(reversed(d.journal[-60:])),
                "team": hero_states(d, self.research),
                "comms": comms(d),
                "zero_cost": d.cfg.zero_cost,
                "research": {
                    "available": self.research.available, "status": self.research.status,
                    "model": self.research.model or None, "calls": self.research.calls,
                    "used_today": self.research.budget.used_today(), "max_per_day": self.cfg.research.max_per_day,
                    "flags": d.risk.research_flags,
                    "notes": [{"symbol": n.symbol, "sentiment": n.sentiment, "risk_flag": n.risk_flag,
                               "summary": n.summary, "catalysts": n.catalysts, "grounded": n.grounded}
                              for n in self.research.notes.values()],
                },
                "equity_curve": downsample(curve),
            }


class BacktestJobs:
    """One backtest at a time, run in a thread so the phone UI stays responsive."""

    LIMITS = {"days": (5, 250), "symbols": (1, 5), "trend_strength": (0.0, 5.0), "seed": (0, 10_000)}

    def __init__(self):
        self.lock = threading.Lock()
        self.state: dict = {"status": "idle"}

    def start(self, params: dict) -> dict:
        p = {}
        for k, (lo, hi) in self.LIMITS.items():
            v = params.get(k, {"days": 60, "symbols": 3, "trend_strength": 1.0, "seed": 0}[k])
            v = type(lo)(v)
            if not lo <= v <= hi:
                raise ValueError(f"{k} must be between {lo} and {hi}")
            p[k] = v
        p["monitor"] = bool(params.get("monitor", True))
        with self.lock:
            if self.state["status"] == "running":
                raise RuntimeError("a backtest is already running")
            self.state = {"status": "running", "params": p}
        threading.Thread(target=self._run, args=(p,), daemon=True).start()
        return self.state

    def _run(self, p: dict) -> None:
        try:
            cfg = TraderConfig()
            cfg.monitor.enabled = p["monitor"]
            data = {f"SYN{i}": synthetic_market(days=p["days"], seed=p["seed"] + i, start_price=50 + 30 * i,
                                                trend_strength=p["trend_strength"]) for i in range(p["symbols"])}
            r = run_backtest(data, cfg)
            m = {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in r.metrics.items()}
            m = {k: (float(v) if isinstance(v, np.floating) else v) for k, v in m.items()}
            daily = r.equity.groupby(r.equity.index.normalize()).last()
            result = {"metrics": m, "equity_curve": downsample([(str(t), float(v)) for t, v in r.equity.items()]),
                      "daily": [(str(t.date()), float(v)) for t, v in daily.items()],
                      "agents": r.agent_skill}
            with self.lock:
                self.state = {"status": "done", "params": p, "result": result}
        except Exception as e:
            log.exception("backtest failed")
            with self.lock:
                self.state = {"status": "error", "params": p, "error": str(e)}

    def get(self) -> dict:
        with self.lock:
            return dict(self.state)
