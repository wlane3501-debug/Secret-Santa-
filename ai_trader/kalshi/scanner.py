"""Scan every open Kalshi event and rank the bets worth making, after fees.

Three kinds of edge, from most to least trustworthy:

1. "no-bundle": in an event whose outcomes are mutually exclusive, at most one market can resolve
   YES, so buying NO on every market pays at least (n - 1) dollars. If all those NOs together cost
   less than that after fees, the profit is locked in whatever happens.
2. "crypto": Bitcoin/Ethereum/... price markets, priced from the live 3-exchange price and recent
   volatility. The model's view is blended with the market's own price (the crowd is often right),
   and recalibrated from the bot's own track record once it has one.
3. "calibration": ANY other market on Kalshi (sports, politics, weather, economics, culture, ...),
   but only once the bot has measured, from thousands of settled Kalshi markets, that markets in
   that category and price band resolve YES more (or less) often than their price says, by more
   than the fee. Every category is scanned every time; it bets where the numbers say there's edge.
"""

from __future__ import annotations

from .api import market_view
from .models import MarketCalibration, Platt, crypto_fair, fee_each, underlying_of

MIN_EDGE = 0.03          # dollars per contract after fees
MAX_SPREAD = 0.06
MIN_PRICE, MAX_PRICE = 0.03, 0.97
MAX_DISAGREE = 0.25      # model vs market gap beyond which we assume the model is missing something


def family(series: str) -> str:
    s = series.upper()
    return "15m" if s.endswith("15M") else "crypto"


def _sides(p: float, v: dict, mult: float = 1.0) -> list[tuple[str, float, float, float]]:
    """(side, price, edge after fee, contracts available) for buying YES and buying NO."""
    out = []
    ya, na = v["yes_ask"], v["no_ask"]
    if MIN_PRICE <= ya <= MAX_PRICE:
        out.append(("yes", ya, p - ya - fee_each(ya, mult), v.get("yes_ask_size") or 0.0))
    if MIN_PRICE <= na <= MAX_PRICE:
        out.append(("no", na, (1 - p) - na - fee_each(na, mult), v.get("no_ask_size") or 0.0))
    return out


def scan(events: list[dict], now: float, spots: dict[str, float], vols: dict[str, float],
         platt: dict[str, Platt], calib: MarketCalibration, fee_mult: dict[str, float] | None = None,
         min_edge: float = MIN_EDGE) -> tuple[list[dict], dict]:
    fee_mult = fee_mult or {}
    opps, stats = [], {"events": len(events), "markets": 0, "priced": 0, "crypto": 0, "bundles_checked": 0}
    for ev in events:
        et = ev.get("event_ticker") or ""
        if et.startswith("KXMVE"):  # multi-leg parlays: not modelled
            continue
        series = ev.get("series_ticker") or et.split("-")[0]
        category = ev.get("category") or "Other"
        mult = fee_mult.get(series, 0.5 if series.startswith(("KXINX", "KXNASDAQ100", "INX", "NASDAQ100")) else 1.0)
        views = [market_view(m) for m in ev.get("markets") or []]
        views = [v for v in views if v["status"] in ("active", "open") and v["close"] and v["close"] > now + 60]
        stats["markets"] += len(views)
        base = underlying_of(series)

        # 1. locked-in NO bundles
        if ev.get("mutually_exclusive") and len(views) >= 2 and len(views) == len(ev.get("markets") or []):
            stats["bundles_checked"] += 1
            if all(0 < v["no_ask"] < 1 for v in views):
                cost = sum(v["no_ask"] + fee_each(v["no_ask"], mult) for v in views)
                edge = (len(views) - 1) - cost
                avail = min((v.get("no_ask_size") or 0.0) for v in views)
                if edge >= 0.02 and avail >= 1:
                    opps.append({"kind": "no-bundle", "event": et, "series": series, "category": category,
                                 "title": ev.get("title") or et, "side": "no", "legs": [{"ticker": v["ticker"], "price": v["no_ask"]} for v in views],
                                 "price": round(cost, 4), "fair": len(views) - 1, "edge": round(edge, 4),
                                 "roi": round(edge / cost, 4), "available": avail,
                                 "close": max(v["close"] for v in views),
                                 "why": f"NO on all {len(views)} outcomes costs ${cost:.2f} with fees and pays at least "
                                        f"${len(views) - 1} (only one can win): +${edge:.2f} locked in per set"})

        for v in views:
            spread = v["yes_ask"] - v["yes_bid"]
            if spread > MAX_SPREAD or v["yes_bid"] <= 0:
                continue
            mid = (v["yes_ask"] + v["yes_bid"]) / 2
            fam, p, why = None, None, ""
            # 2. crypto price markets
            if base and base in spots and vols.get(base):
                fam = family(series)
                raw = crypto_fair(v, spots[base], vols[base], now, averaging_minutes=1.0)
                if raw is None:
                    continue
                stats["crypto"] += 1
                cal = platt.get(fam)
                pm = cal(raw) if cal else raw
                if abs(pm - mid) > MAX_DISAGREE:
                    stats["too_far"] = stats.get("too_far", 0) + 1
                    continue  # a huge gap usually means stale data or news the model can't see
                w = 0.75 if cal and cal.state()["active"] else 0.5
                p = mid + w * (pm - mid)
                why = (f"{base} ${spots[base]:,.0f} vs strike; model {pm:.0%} (raw {raw:.0%}), market {mid:.0%}, "
                       f"blended {p:.0%}")
            # 3. measured mispricing for this category and price band
            elif 3600 <= v["close"] - now <= 24 * 3600 and (v["volume"] or 0) >= 100:  # the window it measured
                est, n = calib.estimate(category, mid)
                if est is None:
                    continue
                fam, p = "calibration", est
                why = f"{category} markets near {mid:.0%} resolved YES {est:.0%} of the time ({n} measured)"
            if p is None:
                continue
            stats["priced"] += 1
            for side, price, edge, avail in _sides(p, v, mult):
                if edge >= min_edge and avail >= 1:
                    fair = p if side == "yes" else 1 - p
                    opps.append({"kind": "crypto" if base else "calibration", "family": fam, "ticker": v["ticker"],
                                 "event": et, "series": series, "category": category,
                                 "title": f"{ev.get('title') or v['title']}: {v['yes_sub'] or v['title']}",
                                 "side": side, "price": price, "fair": round(fair, 4), "edge": round(edge, 4),
                                 "roi": round(edge / price, 4), "available": avail, "close": v["close"],
                                 "fee_mult": mult, "mid": round(mid, 4), "why": why})
    # Best first: dollars of expected profit on a typical $20 stake, then return on money.
    for o in opps:
        o["score"] = round(o["edge"] * min(o["available"], 20 / max(o["price"], 0.01)), 4)
    opps.sort(key=lambda o: (o["kind"] != "no-bundle", -o["score"], -o["roi"]))
    return opps, stats
