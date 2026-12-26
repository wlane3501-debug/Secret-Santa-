"""The test lab: small paper bets on EVERY kind of Kalshi market, to find out what works.

The main bot only bets where it already has a measured edge. The lab is where new ideas get
tried live, across every category Kalshi lists (politics, elections, sports, economics,
financials, crypto, commodities, weather, culture, science, companies, world, health, ...).

It runs a few simple strategies side by side in each category, $5 a bet from its own $500 paper
bankroll (separate from the main bot's money), and keeps a scorecard per category x strategy:

* favorite  - buy whichever side the market makes the big favorite (80-94c)
* longshot  - buy the underdog side (6-20c): are long shots underpriced?
* tossup    - buy YES on near 50/50 markets (40-60c): the control group, should lose about the fee

A category x strategy only counts as "promising" after 60+ settled bets with a positive
95%-confidence result after fees; the main bot's history study then has a live check to match.
"""

from __future__ import annotations

import math
import uuid

from .api import market_view
from .models import fee, fee_each

STRATEGIES = {
    "favorite": "buys the big favorite (80-94c)",
    "longshot": "buys the underdog (6-20c)",
    "tossup": "buys YES on near 50/50 markets (control group)",
}
STAKE = 5.0
MAX_OPEN = 60
PER_CELL_HOURS = 6        # at most one new bet per category x strategy every 6 hours


def pick_side(strategy: str, v: dict) -> tuple[str, float] | None:
    ya, na = v["yes_ask"], v["no_ask"]
    if strategy == "favorite":
        cands = [(s, p) for s, p in (("yes", ya), ("no", na)) if 0.80 <= p <= 0.94]
    elif strategy == "longshot":
        cands = [(s, p) for s, p in (("yes", ya), ("no", na)) if 0.06 <= p <= 0.20]
    else:
        cands = [("yes", ya)] if 0.40 <= ya <= 0.60 else []
    return cands[0] if cands else None


class Lab:
    def __init__(self, state: dict | None = None, bankroll: float = 500.0):
        self.s = state or {"start": bankroll, "cash": bankroll, "bets": [], "last": {}}

    def equity(self) -> float:
        return self.s["cash"] + sum(b["cost"] for b in self.s["bets"] if b["status"] == "open")

    def run(self, events: list[dict], now: float) -> int:
        """Place at most one new test bet per category x strategy (busiest eligible market)."""
        bets = self.s["bets"]
        open_events = {b["event"] for b in bets if b["status"] == "open"}
        if sum(1 for b in bets if b["status"] == "open") >= MAX_OPEN:
            return 0
        cands: dict[tuple[str, str], list] = {}
        for ev in events:
            et = ev.get("event_ticker") or ""
            if et.startswith("KXMVE") or et in open_events:
                continue
            cat = ev.get("category") or "Other"
            series = ev.get("series_ticker") or et.split("-")[0]
            for mk in ev.get("markets") or []:
                v = market_view(mk)
                if v["status"] not in ("active", "open") or not v["close"] or not 3600 <= v["close"] - now <= 48 * 3600:
                    continue
                if v["yes_bid"] <= 0 or v["yes_ask"] - v["yes_bid"] > 0.06 or (v["volume"] or 0) < 200:
                    continue
                for strat in STRATEGIES:
                    pick = pick_side(strat, v)
                    if not pick:
                        continue
                    key = (cat, strat)
                    if now - self.s["last"].get(f"{cat}|{strat}", 0) < PER_CELL_HOURS * 3600:
                        continue
                    cands.setdefault(key, []).append((v, ev, series, pick))
        placed = 0
        for (cat, strat), opts in sorted(cands.items()):
            if sum(1 for b in bets if b["status"] == "open") >= MAX_OPEN:
                break
            # busiest market whose event isn't already used (a favorite on one side is a long shot on the other)
            opts = [o for o in sorted(opts, key=lambda o: -(o[0]["volume"] or 0)) if o[1]["event_ticker"] not in open_events]
            if not opts:
                continue
            v, ev, series, (side, price) = opts[0]
            mult = 0.5 if series.startswith(("KXINX", "KXNASDAQ100", "INX", "NASDAQ100")) else 1.0
            count = max(1, int(STAKE // (price + fee_each(price, mult))))
            cost = round(price * count + fee(price, count, mult), 2)
            if cost > self.s["cash"]:
                break
            self.s["cash"] = round(self.s["cash"] - cost, 2)
            bets.append({"id": uuid.uuid4().hex[:10], "time": now, "category": cat, "strategy": strat,
                         "ticker": v["ticker"], "event": ev["event_ticker"],
                         "title": f"{ev.get('title') or v['title']}: {v['yes_sub'] or v['title']}",
                         "side": side, "price": price, "count": count, "cost": cost, "close": v["close"],
                         "status": "open", "payout": None, "pnl": None})
            self.s["last"][f"{cat}|{strat}"] = now
            open_events.add(ev["event_ticker"])
            placed += 1
        return placed

    def due(self, now: float) -> list[dict]:
        return [b for b in self.s["bets"] if b["status"] == "open" and b["close"] <= now]

    def settle(self, b: dict, result: str | None) -> None:
        if result is None:
            return
        payout = b["cost"] if result == "void" else (b["count"] if result == b["side"] else 0.0)
        b["payout"], b["pnl"] = round(payout, 2), round(payout - b["cost"], 2)
        b["status"] = "void" if result == "void" else ("won" if result == b["side"] else "lost")
        self.s["cash"] = round(self.s["cash"] + payout, 2)

    def scorecard(self) -> list[dict]:
        cells: dict[tuple[str, str], list] = {}
        for b in self.s["bets"]:
            cells.setdefault((b["category"], b["strategy"]), []).append(b)
        out = []
        for (cat, strat), bs in sorted(cells.items()):
            done = [b for b in bs if b["status"] in ("won", "lost")]
            n = len(done)
            r = [b["pnl"] / b["cost"] for b in done]
            mean = sum(r) / n if n else 0.0
            sd = math.sqrt(sum((x - mean) ** 2 for x in r) / (n - 1)) if n > 1 else 0.0
            low = mean - 1.96 * sd / math.sqrt(n) if n > 1 else None
            out.append({"category": cat, "strategy": strat, "open": len(bs) - len([b for b in bs if b["status"] != "open"]),
                        "settled": n, "won": sum(1 for b in done if b["status"] == "won"),
                        "pnl": round(sum(b["pnl"] for b in done), 2), "roi_pct": round(100 * mean, 1) if n else None,
                        "promising": n >= 60 and low is not None and low > 0})
        return out

    def state(self) -> dict:
        bets = self.s["bets"]
        done = [b for b in bets if b["status"] in ("won", "lost")]
        return {"start": self.s["start"], "equity": round(self.equity(), 2),
                "pnl": round(self.equity() - self.s["start"], 2), "open": sum(1 for b in bets if b["status"] == "open"),
                "settled": len(done), "categories": len({b["category"] for b in bets}),
                "strategies": STRATEGIES, "cells": self.scorecard(),
                "recent": [b for b in bets if b["status"] != "open"][-15:][::-1],
                "open_bets": [b for b in bets if b["status"] == "open"][-15:][::-1]}
