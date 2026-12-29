"""The Kalshi paper bot: a background loop that

* records every Bitcoin 15-minute window (3-exchange price, Kalshi's odds, our model, result),
* scans all of Kalshi every few minutes and ranks the best bets after fees,
* paper-bets the best ones with careful sizing and hard limits,
* settles bets from Kalshi's own results, and
* learns: recalibrates its crypto model from its own record and measures where Kalshi's prices
  are systematically wrong.

It never places a real order. It tells you plainly whether an edge has been proven yet.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..exchanges import ExchangePrices
from .api import KalshiAPI, market_view, num
from .lab import Lab
from .models import MarketCalibration, Platt, brier, crypto_fair, fee, fee_each, kelly_stake, underlying_of
from .scanner import MAX_DISAGREE, MIN_EDGE, scan

log = logging.getLogger(__name__)
DIR = Path.home() / ".ai_trader" / "kalshi"
BTC15 = "KXBTC15M"


def _now() -> float:
    return time.time()


def _day(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


class KalshiBot:
    def __init__(self, root: Path | None = None, api: KalshiAPI | None = None, prices: ExchangePrices | None = None,
                 bankroll: float = 1000.0, tick_seconds: float = 15.0, scan_minutes: float = 10.0,
                 min_edge: float = MIN_EDGE, clock=_now, history_api: KalshiAPI | None = None):
        self.root = root or DIR
        self.root.mkdir(parents=True, exist_ok=True)
        self.api = api or KalshiAPI()
        # History study gets its own slower client so it never crowds out the live scan.
        self.history_api = history_api or (KalshiAPI(min_interval=0.25) if api is None else self.api)
        self.prices = prices or ExchangePrices()
        self.tick_seconds, self.scan_minutes, self.min_edge = tick_seconds, scan_minutes, min_edge
        self.clock = clock
        self.lock = threading.RLock()
        # max_per_category: no single category (crypto, above all) can take every slot.
        self.limits = {"max_open": 24, "max_per_category": 6, "max_stake_pct": 0.02, "daily_loss_pct": 0.05,
                       "kelly": 0.25, "min_edge": min_edge}
        self.book = self._load("book.json", {"start": bankroll, "cash": bankroll, "bets": [], "day": None,
                                             "day_start": bankroll})
        self.windows: list[dict] = self._load("windows.json", [])
        self.lab = Lab(self._load("lab.json", None))
        self.housing_markets: list[dict] = []  # for the housing analyst  # small test bets on every kind of market
        self.pending: list[dict] = self._load("pending.json", [])     # snapshots waiting for a result
        self.learn = self._load("learn.json", {"pairs": {"15m": [], "crypto": []}, "calib": []})
        self.learn.setdefault("studied", [])        # settled markets already learned from (history study)
        self.learn.setdefault("study", {})          # last study: when, how many, categories
        self.platt = {k: Platt().fit([tuple(x) for x in v]) for k, v in self.learn["pairs"].items()}
        self.calib = MarketCalibration()
        for cat, price, yes in self.learn["calib"]:
            self.calib.add(cat, price, bool(yes))
        self.live15: dict = {}
        self.opps: list[dict] = []
        self.scan_stats: dict = {}
        self.last_scan = 0.0
        self.last_settle = 0.0
        self.status = "starting"
        self.error: str | None = None
        self._fee_mult: dict[str, float] = {}
        self._stop = threading.Event()
        self._scanning = False
        self._studying = False
        self.study_progress: dict = {}
        self.background_scan = False  # start() turns it on; tests scan inline
        self.thread = threading.Thread(target=self._loop, daemon=True, name="kalshi")

    # -- storage -------------------------------------------------------------------------------
    def _load(self, name: str, default):
        try:
            return json.loads((self.root / name).read_text())
        except (OSError, ValueError):
            return default

    def _save(self, name: str, value) -> None:
        tmp = self.root / (name + ".tmp")
        tmp.write_text(json.dumps(value, default=str))
        tmp.replace(self.root / name)

    def _persist(self) -> None:
        self._save("book.json", self.book)
        self._save("windows.json", self.windows[-2000:])
        self.lab.s["bets"] = self.lab.s["bets"][-5000:]
        self._save("lab.json", self.lab.s)
        self._save("pending.json", self.pending[-20000:])
        self.learn["pairs"] = {k: v[-5000:] for k, v in self.learn["pairs"].items()}
        self.learn["calib"] = self.learn["calib"][-60000:]
        self.learn["studied"] = self.learn["studied"][-60000:]
        self._save("learn.json", self.learn)

    def _tick_log(self, row: dict) -> None:
        path = self.root / f"ticks-{_day(row['t'])}.jsonl"
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")

    def _prune_ticks(self, keep_days: int = 14) -> None:
        cutoff = _day(self.clock() - keep_days * 86400)
        for p in self.root.glob("ticks-*.jsonl"):
            if p.stem[6:] < cutoff:
                p.unlink(missing_ok=True)

    # -- lifecycle --------------------------------------------------------------------------------
    def start(self) -> "KalshiBot":
        self.background_scan = True
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._prune_ticks()
        while not self._stop.is_set():
            if self.background_scan and not self._studying and \
                    self.clock() - (self.learn["study"].get("time") or 0) > 24 * 3600:
                self._studying = True
                threading.Thread(target=self._study_safe, daemon=True, name="kalshi-study").start()
            self.step()
            self._stop.wait(self.tick_seconds)

    def step(self) -> None:
        now = self.clock()
        with self.lock:
            self._roll_day(now)  # before settling, so overnight losses count toward the new day's limit
        try:
            self.tick_btc15(now)
            if now - self.last_settle > 120:
                self.last_settle = now
                self.settle(now)
            if now - self.last_scan > self.scan_minutes * 60 and not self._scanning:
                self.last_scan = now
                if self.background_scan:  # a full scan reads ~150k markets: don't pause the 15-min recorder
                    threading.Thread(target=self._scan_safe, args=(now,), daemon=True, name="kalshi-scan").start()
                else:
                    self.run_scan(now)
            self.error = None
            self.status = "running (paper)"
        except Exception as e:  # network blips: keep going
            log.warning("kalshi step failed: %s", e)
            self.error = f"{type(e).__name__}: {e}"
        with self.lock:
            self._persist()

    # -- money ----------------------------------------------------------------------------------------
    def _roll_day(self, now: float) -> None:
        d = _day(now)
        if self.book.get("day") != d:
            self.book["day"], self.book["day_start"] = d, self.equity()

    def equity(self) -> float:
        """Cash plus open bets at cost (a paper bet is worth its cost until it settles)."""
        return self.book["cash"] + sum(b["cost"] for b in self.book["bets"] if b["status"] == "open")

    def can_bet(self, now: float) -> tuple[bool, str]:
        self._roll_day(now)
        open_n = sum(1 for b in self.book["bets"] if b["status"] == "open")
        if open_n >= self.limits["max_open"]:
            return False, f"{open_n} bets open (limit {self.limits['max_open']})"
        lost_today = self.book["day_start"] - self.equity()
        if lost_today >= self.limits["daily_loss_pct"] * self.book["day_start"]:
            return False, f"daily loss limit hit (-${lost_today:.2f}); no new bets until tomorrow"
        return True, ""

    @staticmethod
    def _cat(b: dict) -> str:
        """A bet's category (bets made before categories were stored: crypto unless it's a bundle)."""
        return b.get("category") or ("Crypto" if b.get("kind") == "crypto" else "Other")

    def by_category(self) -> list[dict]:
        rows: dict[str, dict] = {}
        for b in self.book["bets"]:
            r = rows.setdefault(self._cat(b), {"category": self._cat(b), "open": 0, "settled": 0, "won": 0,
                                               "staked": 0.0, "pnl": 0.0})
            if b["status"] == "open":
                r["open"] += 1
            elif b["status"] != "void":
                r["settled"] += 1
                r["won"] += int((b.get("pnl") or 0) > 0)
                r["staked"] += b["cost"]
                r["pnl"] += b.get("pnl") or 0.0
        out = []
        for r in rows.values():
            r["staked"], r["pnl"] = round(r["staked"], 2), round(r["pnl"], 2)
            r["roi_pct"] = round(100 * r["pnl"] / r["staked"], 1) if r["staked"] else None
            out.append(r)
        return sorted(out, key=lambda r: -(r["open"] + r["settled"]))

    def place(self, opp: dict, now: float) -> dict | None:
        """Paper-buy at the current ask (as a taker, paying the full fee)."""
        ok, why = self.can_bet(now)
        if not ok:
            return None
        bets = self.book["bets"]
        if any(b["status"] == "open" and b["event"] == opp["event"] for b in bets):
            return None  # one bet per event: outcomes in an event are linked
        cat = opp.get("category") or ("Crypto" if opp.get("kind") == "crypto" else "Other")
        if sum(1 for b in bets if b["status"] == "open" and self._cat(b) == cat) >= self.limits["max_per_category"]:
            return None  # spread the bets across categories
        bank = self.equity()
        if opp["kind"] == "no-bundle":
            per_set = opp["price"]
            sets = int(min(opp["available"], (self.limits["max_stake_pct"] * 2 * bank) // per_set))
            if sets < 1:
                return None
            legs = [{"ticker": l["ticker"], "price": l["price"], "result": None} for l in opp["legs"]]
            cost = round(sum(l["price"] * sets + fee(l["price"], sets) for l in legs), 2)
            count, price, fees = sets, per_set, round(cost - sum(l["price"] for l in legs) * sets, 2)
            if (len(legs) - 1) * sets - cost < 0.01 * sets:
                return None  # each leg's fee rounds up to a cent: the "locked-in" profit is gone
        else:
            price = opp["price"]
            cost_each = price + fee_each(price, opp.get("fee_mult", 1.0))
            cap = self.limits["max_stake_pct"]
            if opp.get("family") == "15m" and self._btc15_report_locked()["settled_bets"] < 200:
                cap /= 2  # half-size Bitcoin bets until 200 have settled
            stake = kelly_stake(opp["fair"], cost_each, bank, self.limits["kelly"], cap)
            count = int(min(opp["available"], stake // cost_each))
            if count < 1:
                return None
            fees = fee(price, count, opp.get("fee_mult", 1.0))
            cost = round(price * count + fees, 2)
            legs = None
        if cost > self.book["cash"]:
            return None
        bet = {"id": uuid.uuid4().hex[:10], "time": now, "kind": opp["kind"], "family": opp.get("family"),
               "ticker": opp.get("ticker"), "event": opp["event"], "title": opp["title"], "side": opp["side"],
               "price": round(price, 4), "count": count, "fees": fees, "cost": cost, "fair": opp["fair"],
               "edge": opp["edge"], "close": opp["close"], "why": opp["why"], "legs": legs,
               "status": "open", "payout": None, "pnl": None, "category": cat}
        self.book["cash"] = round(self.book["cash"] - cost, 2)
        bets.append(bet)
        log.info("kalshi paper bet: %s %s x%d @ %.2f (edge %.3f)", bet["side"], bet.get("ticker") or bet["event"],
                 count, price, bet["edge"])
        return bet

    # -- Bitcoin 15-minute recorder ------------------------------------------------------------------
    def tick_btc15(self, now: float) -> None:
        q = self.prices.quote("BTC")
        sd = self.prices.minute_vol("BTC")
        ms = [market_view(m) for m in self.api.markets(series_ticker=BTC15, status="open", limit=20)]
        ms = [m for m in ms if m["close"] and m["close"] > now and m["floor"]]
        if not ms:
            self.live15 = {"status": "no open 15-minute market right now", "spot": q["median"], "feeds": q["n"]}
            return
        m = min(ms, key=lambda x: x["close"])
        left = m["close"] - now
        raw = crypto_fair(m, q["median"], sd, now, averaging_minutes=1.0) if q["median"] and sd else None
        cal = self.platt.get("15m")
        p = cal(raw) if (cal and raw is not None) else raw
        mid = (m["yes_bid"] + m["yes_ask"]) / 2
        row = {"t": round(now, 1), "spot": q["median"], "feeds": q["n"], "ticker": m["ticker"], "target": m["floor"],
               "yes_bid": m["yes_bid"], "yes_ask": m["yes_ask"], "left": round(left), "p": round(p, 4) if p else None}
        self._tick_log(row)
        decision = "watching"
        with self.lock:
            w = next((x for x in self.windows if x["ticker"] == m["ticker"]), None)
            if w is None:
                w = {"ticker": m["ticker"], "event": m["event"], "target": m["floor"], "close": m["close"],
                     "p_mid": None, "market_mid": None, "result": None, "bet": None, "final": None}
                self.windows.append(w)
            if p is not None and w["p_mid"] is None and left <= 450:  # the model's call at mid-window
                w["p_mid"], w["market_mid"] = round(p, 4), round(mid, 4)
            rep = self._btc15_report_locked()
            if p is not None and w["bet"] is None and 120 <= left <= 780 and not rep["trusted"]:
                decision = "watching only: the market has been more accurate than our model lately"
            elif p is not None and w["bet"] is None and 120 <= left <= 780:
                opp = self._btc15_opp(m, p, mid, q["median"])
                if opp:
                    bet = self.place(opp, now)
                    if bet:
                        w["bet"] = bet["id"]
                        decision = f"paper bet {bet['side'].upper()} x{bet['count']} @ {bet['price']:.2f}"
                    else:
                        decision = "edge found but limits said no"
                else:
                    decision = "no edge after fees"
            elif w["bet"]:
                decision = "bet placed this window"
            self.live15 = {"status": "live", "ticker": m["ticker"], "target": m["floor"], "spot": q["median"],
                           "feeds": q["n"], "feed_prices": q["feeds"], "left": round(left), "yes_bid": m["yes_bid"],
                           "yes_ask": m["yes_ask"], "p_model": round(p, 4) if p else None, "decision": decision}

    def _btc15_report_locked(self, last: int = 100, need: int = 40) -> dict:
        """Who has been more accurate on the last 100 Bitcoin windows, our model or the market?
        Bets are only placed while the model is at least as accurate (lower Brier score). Also how
        the paper bets did on underdogs (the side the market priced under 50 cents) vs favourites."""
        ws = [w for w in self.windows if w.get("result") in ("yes", "no") and w.get("p_mid") is not None
              and w.get("market_mid") is not None][-last:]
        y = [1.0 if w["result"] == "yes" else 0.0 for w in ws]
        bm = sum((w["p_mid"] - o) ** 2 for w, o in zip(ws, y)) / len(ws) if ws else None
        bk = sum((w["market_mid"] - o) ** 2 for w, o in zip(ws, y)) / len(ws) if ws else None
        bets = [b for b in self.book["bets"] if b.get("family") == "15m" and b["status"] in ("won", "lost")]
        def grp(g):
            return {"bets": len(g), "won": sum(b["status"] == "won" for b in g),
                    "avg_price": round(sum(b["price"] for b in g) / len(g), 3) if g else None,
                    "pnl": round(sum(b.get("pnl") or 0 for b in g), 2)}
        trusted = len(ws) < need or (bm is not None and bm <= bk)
        return {"windows": len(ws), "model_brier": round(bm, 4) if bm is not None else None,
                "market_brier": round(bk, 4) if bk is not None else None, "trusted": trusted,
                "warming_up": len(ws) < need, "settled_bets": len(bets),
                "underdog": grp([b for b in bets if b["price"] < 0.5]),
                "favourite": grp([b for b in bets if b["price"] >= 0.5]),
                "half_size": len(bets) < 200}

    def _btc15_opp(self, m: dict, p: float, mid: float, spot: float) -> dict | None:
        if abs(p - mid) > MAX_DISAGREE:
            return None  # the market knows something the model doesn't (or a feed is stale)
        w = 0.75 if self.platt["15m"].state()["active"] else 0.5
        pb = mid + w * (p - mid)
        best = None
        for side, price, size in (("yes", m["yes_ask"], m["yes_ask_size"]), ("no", m["no_ask"], m["no_ask_size"])):
            if not 0.03 <= price <= 0.97:
                continue
            fair = pb if side == "yes" else 1 - pb
            edge = fair - price - fee_each(price)
            if edge >= self.min_edge and (best is None or edge > best["edge"]):
                best = {"kind": "crypto", "family": "15m", "ticker": m["ticker"], "event": m["event"],
                        "title": f"BTC up in this 15 min? (target ${m['floor']:,.2f})", "side": side, "price": price,
                        "fair": round(fair, 4), "edge": round(edge, 4), "available": size or 0, "close": m["close"],
                        "why": f"BTC ${spot:,.2f} vs target ${m['floor']:,.2f}: model {p:.0%}, market {mid:.0%}"}
        return best

    # -- scanning all of Kalshi ------------------------------------------------------------------------
    def _scan_safe(self, now: float) -> None:
        self._scanning = True
        try:
            self.run_scan(now)
        except Exception as e:
            log.warning("kalshi scan failed: %s", e)
            self.error = f"scan: {type(e).__name__}: {e}"
        finally:
            self._scanning = False

    def run_scan(self, now: float) -> None:
        events = self.api.events(status="open")
        bases = {b for b in ("BTC", "ETH", "SOL", "XRP", "DOGE")
                 if any((e.get("series_ticker") or "").upper().startswith("KX" + b) for e in events)}
        spots, vols = {}, {}
        for b in bases:
            q = self.prices.quote(b)
            if q["n"] >= 2:
                spots[b], vols[b] = q["median"], self.prices.minute_vol(b)
        opps, stats = scan(events, now, spots, vols, self.platt, self.calib, self._fee_mult, self.min_edge)
        with self.lock:
            self._snapshot(events, now, spots, vols)
        placed = 0
        with self.lock:
            self.opps, self.scan_stats = opps[:60], {**stats, "time": now, "opportunities": len(opps),
                                                     "api_calls": self.api.calls}
            for o in self._round_robin(opps):
                if o["kind"] == "crypto" and o.get("family") == "15m":
                    continue  # the 15-minute recorder handles these at the right moment
                if o["close"] - now > 7 * 86400:
                    continue  # money tied up too long
                if self.place(o, now):
                    placed += 1
                if placed >= 6:
                    break
            self.scan_stats["placed"] = placed
            self.scan_stats["lab_placed"] = self.lab.run(events, now)
            try:
                from ..housing_analyst import housing_markets
                self.housing_markets = housing_markets(events)
            except Exception as e:
                log.debug("housing markets: %s", e)

    @staticmethod
    def _round_robin(opps: list[dict]) -> list[dict]:
        """Locked-in bundles first, then the best bet of each category in turn, so a busy category
        (crypto has hundreds of price markets) can't take every new bet."""
        bundles = [o for o in opps if o["kind"] == "no-bundle"]
        queues: dict[str, list] = {}
        for o in opps:
            if o["kind"] != "no-bundle":
                queues.setdefault(o.get("category") or "Other", []).append(o)
        out, qs = list(bundles), [q[::-1] for q in queues.values()]
        while qs:
            for q in qs:
                out.append(q.pop())
            qs = [q for q in qs if q]
        return out

    # -- studying settled markets (learns every category without waiting weeks) -----------------------
    def _study_safe(self) -> None:
        try:
            self.study_history(self.clock())
        except Exception as e:
            log.warning("kalshi history study failed: %s", e)
            self.study_progress["error"] = f"{type(e).__name__}: {e}"
        finally:
            self._studying = False

    def study_history(self, now: float, days: int = 60, max_markets: int = 9000, hours_before: float = 3.0) -> dict:
        """Learn from markets that already settled: what each one cost about 3 hours before it closed,
        and whether it resolved YES. That is exactly the situation the scanner bets in, so after one
        study every category Kalshi lists (sports, politics, weather, economics, ...) has a measured
        track record instead of waiting weeks for live snapshots. Markets are sampled evenly across
        categories so one busy category can't crowd out the rest."""
        api = self.history_api
        studied = set(self.learn["studied"])
        self.study_progress = {"stage": "listing settled markets", "done": 0, "learned": 0, "started": now}
        by_cat: dict[str, list] = {}
        cursor = None
        for _ in range(60):
            d = api.get("/events", limit=200, status="settled", with_nested_markets="true",
                        min_close_ts=int(now - days * 86400), cursor=cursor)
            for ev in d.get("events") or []:
                et = ev.get("event_ticker") or ""
                if et.startswith("KXMVE"):
                    continue
                series = ev.get("series_ticker") or et.split("-")[0]
                cat = ev.get("category") or "Other"
                for mk in ev.get("markets") or []:
                    v = market_view(mk)
                    if v["ticker"] in studied or v["result"] not in ("yes", "no") or not v["close"]:
                        continue
                    if (v["volume"] or 0) < 100 or v["close"] > now:
                        continue
                    by_cat.setdefault(cat, []).append((cat, series, v["ticker"], v["close"], v["result"] == "yes"))
            cursor = d.get("cursor")
            if not cursor:
                break
        # round-robin across categories, busiest markets are already well represented
        order, queues = [], [list(reversed(q)) for q in by_cat.values()]
        while queues and len(order) < max_markets:
            queues = [q for q in queues if q]
            for q in queues:
                if q and len(order) < max_markets:
                    order.append(q.pop())
        self.study_progress.update(stage="reading price history", total=len(order), categories=len(by_cat))
        learned = 0
        for i, (cat, series, ticker, close, yes) in enumerate(order):
            if self._stop.is_set():
                break
            self.study_progress["done"] = i + 1
            try:
                # Kalshi only stores an hour when something changed, so look back a day and carry the
                # last two-sided quote forward to "3 hours before close".
                cs = api.candles(series, ticker, close - (hours_before + 24) * 3600, close - hours_before * 3600)
            except Exception as e:
                log.debug("candles %s: %s", ticker, e)
                continue
            mid = None
            for c in reversed(cs):
                bid = num((c.get("yes_bid") or {}).get("close_dollars"), 0.0)
                ask = num((c.get("yes_ask") or {}).get("close_dollars"), 0.0)
                if bid > 0 and ask > 0 and ask - bid <= 0.10:
                    mid = (bid + ask) / 2
                    break
            with self.lock:
                self.learn["studied"].append(ticker)
                if mid is None or not 0.02 <= mid <= 0.98:
                    continue
                self.calib.add(cat, round(mid, 4), yes)
                self.learn["calib"].append([cat, round(mid, 4), int(yes)])
            learned += 1
            self.study_progress["learned"] = learned
            if (i + 1) % 200 == 0:
                with self.lock:
                    self._persist()
        with self.lock:
            prev = self.learn["study"]
            self.learn["study"] = {"time": now, "new": learned, "markets": (prev.get("markets") or 0) + learned,
                                   "categories": max(len(by_cat), prev.get("categories") or 0), "days": days}
            self.study_progress.update(stage="done")
            self._persist()
        return self.learn["study"]

    def _snapshot(self, events: list[dict], now: float, spots: dict, vols: dict) -> None:
        """Remember markets that close in 1-24 hours (price + our model, if any) to learn from their results."""
        seen = {s["ticker"] for s in self.pending}
        new = 0
        for ev in events:
            series = ev.get("series_ticker") or ""
            if (ev.get("event_ticker") or "").startswith("KXMVE"):
                continue
            for mk in ev.get("markets") or []:
                v = market_view(mk)
                if v["ticker"] in seen or not v["close"] or not (3600 <= v["close"] - now <= 24 * 3600):
                    continue
                if v["yes_bid"] <= 0 or v["yes_ask"] - v["yes_bid"] > 0.10 or (v["volume"] or 0) < 50:
                    continue
                mid = (v["yes_bid"] + v["yes_ask"]) / 2
                if not 0.02 <= mid <= 0.98:
                    continue
                base = underlying_of(series)
                pm = crypto_fair(v, spots[base], vols[base], now, averaging_minutes=1.0) \
                    if base in spots and vols.get(base) else None
                self.pending.append({"ticker": v["ticker"], "category": ev.get("category") or "Other",
                                     "family": "15m" if series.upper().endswith("15M") else ("crypto" if base else None),
                                     "mid": round(mid, 4), "p": round(pm, 4) if pm else None, "close": v["close"]})
                new += 1
                if new >= 1500:
                    return

    # -- settlement and learning -----------------------------------------------------------------------
    def _results(self, tickers: list[str]) -> dict[str, dict]:
        out = {}
        for i in range(0, len(tickers), 50):
            chunk = tickers[i:i + 50]
            try:
                for m in self.api.markets(tickers=",".join(chunk), limit=200):
                    out[m["ticker"]] = market_view(m)
            except Exception:
                for t in chunk:
                    try:
                        out[t] = market_view(self.api.market(t))
                    except Exception as e:
                        log.debug("result %s: %s", t, e)
        return out

    @staticmethod
    def _settled(v: dict | None) -> str | None:
        if not v or v["status"] not in ("settled", "finalized", "determined"):
            return None
        return v["result"] if v["result"] in ("yes", "no") else "void"

    def settle(self, now: float) -> None:
        with self.lock:
            due_bets = [b for b in self.book["bets"] if b["status"] == "open" and b["close"] <= now]
            due_snaps = [s for s in self.pending if s["close"] <= now - 60][:1500]
            due_wins = [w for w in self.windows if w["result"] is None and w["close"] <= now - 30]
            due_lab = self.lab.due(now)
        tickers = set(s["ticker"] for s in due_snaps) | set(w["ticker"] for w in due_wins) | {b["ticker"] for b in due_lab}
        for b in due_bets:
            tickers |= {l["ticker"] for l in b["legs"]} if b["legs"] else {b["ticker"]}
        if not tickers:
            return
        res = self._results(sorted(tickers))
        with self.lock:
            for b in due_bets:
                self._settle_bet(b, res)
            for b in due_lab:
                r = self._settled(res.get(b["ticker"]))
                if r is None and b["close"] < now - 3 * 86400:
                    r = "void"  # never resolved: refund rather than leave it open forever
                self.lab.settle(b, r)
            for w in due_wins:
                r = self._settled(res.get(w["ticker"]))
                if r in ("yes", "no"):
                    w["result"], w["final"] = r, res[w["ticker"]].get("expiration_value")
                    if w["p_mid"] is not None:
                        self.learn["pairs"]["15m"].append([w["p_mid"], int(r == "yes")])
                elif r == "void" or w["close"] < now - 86400:
                    w["result"] = "void"
            keep = []
            for s in self.pending:
                if s["close"] > now - 60:
                    keep.append(s)
                    continue
                r = self._settled(res.get(s["ticker"]))
                if r in ("yes", "no"):
                    yes = r == "yes"
                    self.calib.add(s["category"], s["mid"], yes)
                    self.learn["calib"].append([s["category"], s["mid"], int(yes)])
                    if s.get("p") is not None and s.get("family"):
                        self.learn["pairs"].setdefault(s["family"], []).append([s["p"], int(yes)])
                elif r is None and s["close"] > now - 3 * 86400 and s["ticker"] not in res:
                    keep.append(s)  # not looked up yet
                elif r is None and s["close"] > now - 3 * 86400:
                    keep.append(s)  # not settled yet
            self.pending = keep
            self.platt = {k: Platt().fit([tuple(x) for x in v]) for k, v in self.learn["pairs"].items()}

    def _settle_bet(self, b: dict, res: dict) -> None:
        if b["legs"]:
            for l in b["legs"]:
                if l["result"] is None:
                    l["result"] = self._settled(res.get(l["ticker"]))
            if any(l["result"] is None for l in b["legs"]):
                return
            payout = sum(b["count"] for l in b["legs"] if l["result"] in ("no", "void"))
            # a voided leg refunds its price instead of paying $1
            payout -= sum(b["count"] * (1 - l["price"]) for l in b["legs"] if l["result"] == "void")
        else:
            r = self._settled(res.get(b["ticker"]))
            if r is None:
                return
            if r == "void":
                payout = b["cost"]
            else:
                payout = b["count"] if r == b["side"] else 0.0
        b["payout"] = round(payout, 2)
        b["pnl"] = round(payout - b["cost"], 2)
        b["status"] = "won" if b["pnl"] > 0 else ("void" if payout == b["cost"] else "lost")
        b["settled_at"] = self.clock()
        self.book["cash"] = round(self.book["cash"] + payout, 2)

    # -- report ------------------------------------------------------------------------------------------
    def scorecard(self) -> dict:
        done = [b for b in self.book["bets"] if b["status"] in ("won", "lost")]
        n = len(done)
        pnl = sum(b["pnl"] for b in done)
        staked = sum(b["cost"] for b in done)
        mean = pnl / n if n else 0.0
        sd = math.sqrt(sum((b["pnl"] - mean) ** 2 for b in done) / (n - 1)) if n > 1 else 0.0
        low = mean - 1.96 * sd / math.sqrt(n) if n > 1 else None
        by_kind = {}
        for b in done:
            k = by_kind.setdefault(b["kind"], {"bets": 0, "won": 0, "pnl": 0.0})
            k["bets"] += 1
            k["won"] += b["status"] == "won"
            k["pnl"] = round(k["pnl"] + b["pnl"], 2)
        if n < 200:
            verdict = f"learning: {n} of 200 settled bets needed before judging"
            proven = False
        elif low is not None and low > 0:
            verdict, proven = "edge looks real: profit per bet is above zero even at the cautious end", True
        elif pnl > 0:
            verdict, proven = "ahead, but not yet clearly more than luck", False
        else:
            verdict, proven = "no edge so far after fees: keep it on paper", False
        return {"settled": n, "won": sum(1 for b in done if b["status"] == "won"),
                "win_rate": round(100 * sum(1 for b in done if b["status"] == "won") / n, 1) if n else None,
                "pnl": round(pnl, 2), "staked": round(staked, 2), "roi_pct": round(100 * pnl / staked, 2) if staked else None,
                "avg_per_bet": round(mean, 3), "cautious_avg": round(low, 3) if low is not None else None,
                "by_kind": by_kind, "verdict": verdict, "proven": proven}

    def state(self) -> dict:
        with self.lock:
            now = self.clock()
            bets = self.book["bets"]
            wins = [w for w in self.windows if w["result"] in ("yes", "no")][-96:]
            grid = [{"ticker": w["ticker"], "result": w["result"],
                     "called": None if w["p_mid"] is None else (w["p_mid"] >= 0.5) == (w["result"] == "yes"),
                     "bet": w["bet"], "p": w["p_mid"], "close": w["close"]} for w in wins]
            called = [g for g in grid if g["called"] is not None]
            pairs15 = [tuple(x) for x in self.learn["pairs"].get("15m", [])]
            return {
                "status": self.status, "error": self.error, "mode": "paper",
                "bankroll": {"start": self.book["start"], "cash": self.book["cash"], "equity": round(self.equity(), 2),
                             "pnl": round(self.equity() - self.book["start"], 2),
                             "today": round(self.equity() - (self.book.get("day_start") or self.book["start"]), 2)},
                "limits": self.limits, "scorecard": self.scorecard(), "live15": self.live15,
                "btc15_report": self._btc15_report_locked(),
                "windows": grid, "window_hit_rate": round(100 * sum(g["called"] for g in called) / len(called), 1)
                if called else None,
                "opportunities": self.opps[:25], "scan": self.scan_stats, "next_scan_in": max(0, round(self.last_scan + self.scan_minutes * 60 - now)),
                "by_category": self.by_category(),
                "open_bets": [b for b in bets if b["status"] == "open"][-30:][::-1],
                "settled_bets": [b for b in bets if b["status"] != "open"][-40:][::-1],
                "lab": self.lab.state(),
                "learning": {"model": {k: v.state() for k, v in self.platt.items()},
                             "brier_15m": round(brier(pairs15), 4) if pairs15 else None,
                             "snapshots_waiting": len(self.pending), "markets_measured": len(self.learn["calib"]),
                             "calibration_ready": [c for c in self.calib.table() if c["ready"]][:30],
                             "mispriced": [c for c in self.calib.table() if c["ready"] and c["edge"]][:30],
                             "categories": len({c["category"] for c in self.calib.table()}),
                             "study": self.learn["study"], "studying": self._studying, "study_progress": self.study_progress},
            }
