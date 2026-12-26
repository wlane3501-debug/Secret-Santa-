"""Three low-cost analysts next to the housing analyst, each on Claude Haiku 5.5 (the cheapest
Claude model) at low effort, once a day, with a free rules-based fallback:

* Trend analyst: which sectors and watchlist stocks are rising or falling, and how strongly.
* Market & money analyst: the big picture (stocks, small caps, fear gauge, rates, dollar, gold,
  bitcoin, credit) and how the desk's own money is doing.
* Investment analyst: short-term (days to weeks) and long-term (months to years) candidates
  from the watchlist, graded on strength, trend and how far they have fallen.

The numbers always come from price data; the model only explains them. Ideas are for paper
practice and research, not orders: nothing here places a trade.
"""

from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path

from .housing_analyst import MODEL, PRICE_IN, PRICE_OUT, _client

log = logging.getLogger(__name__)
DIR = Path.home() / ".ai_trader"

SECTORS = {"XLK": "Technology", "XLF": "Banks and finance", "XLE": "Energy", "XLV": "Health care",
           "XLY": "Shopping and travel", "XLP": "Everyday goods", "XLI": "Industry", "XLU": "Utilities",
           "XLB": "Materials", "XLRE": "Real estate", "XLC": "Media and telecom"}
MARKET = {"SPY": "S&P 500", "QQQ": "Nasdaq 100", "IWM": "Small companies", "^VIX": "Fear gauge (VIX)",
          "^TNX": "10-year Treasury yield", "UUP": "US dollar", "GLD": "Gold", "BTC-USD": "Bitcoin",
          "HYG": "Riskier company bonds"}

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "highlights": {"type": "array", "items": {"type": "string"}},
        "ideas": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "horizon": {"type": "string"}, "why": {"type": "string"},
                           "risk": {"type": "string"}},
            "required": ["name", "horizon", "why", "risk"], "additionalProperties": False}},
        "watch_next": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["headline", "summary", "highlights", "ideas", "watch_next"],
    "additionalProperties": False,
}

BASE = ("Explain in plain words for someone who is not a finance professional. Use only the numbers given; "
        "never invent data, prices or news. Be honest about uncertainty: past moves don't promise future ones. "
        "Ideas are for paper practice and research, each with its risk. Keep it short.")
ROLES = {
    "trend": ("Trend analyst", "You are a trend analyst. Say which sectors and stocks are trending up or down, "
              "how strong and how steady the trends are, and which ones are turning. " + BASE),
    "market": ("Market & money analyst", "You are a market and money analyst. Describe the overall market mood "
               "(risk-on or risk-off) from the numbers, and how the trading desk's own money is doing. " + BASE),
    "invest": ("Investment analyst", "You are an investment analyst. From the graded watchlist, give short-term "
               "ideas (days to weeks) and long-term ideas (months to years), and say which stocks to avoid "
               "because they are falling hard. Set each idea's horizon to 'short term', 'long term' or 'avoid'. " + BASE),
}


def _r(x, d=1):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), d)


def stats(df) -> dict | None:
    """Return and trend numbers from daily closes."""
    c = df["close"].dropna() if df is not None and len(df) else None
    if c is None or len(c) < 70:
        return None
    last = float(c.iloc[-1])
    ch = lambda n: 100 * (last / float(c.iloc[-n - 1]) - 1) if len(c) > n else None
    hi = float(c.iloc[-252:].max())
    vol = float(c.pct_change().iloc[-60:].std() * (252 ** 0.5) * 100)
    return {"last": _r(last, 2), "chg_1w": _r(ch(5)), "chg_1m": _r(ch(21)), "chg_3m": _r(ch(63)), "chg_1y": _r(ch(252)),
            "above_50d_avg": last > float(c.iloc[-50:].mean()), "above_200d_avg": last > float(c.iloc[-200:].mean()) if len(c) >= 200 else None,
            "off_1y_high_pct": _r(100 * (1 - last / hi)), "yearly_swing_pct": _r(vol)}


def grade(s: dict) -> str:
    """A: strong and healthy, B: mixed, C: weak, D: falling hard."""
    if (s["chg_1m"] or 0) <= -10 or (s["off_1y_high_pct"] or 0) >= 30:
        return "D"
    pts = sum([(s["chg_3m"] or 0) > 0, (s["chg_1m"] or 0) > 0, bool(s["above_50d_avg"]), bool(s["above_200d_avg"]),
               (s["off_1y_high_pct"] or 99) < 10])
    return "A" if pts >= 4 else "B" if pts >= 2 else "C"


def gather(src, symbols: list[str]) -> dict:
    def pull(syms):
        out = {}
        for s in syms:
            try:
                st = stats(src.daily(s, years=2))
            except Exception as e:  # missing symbols are skipped
                log.info("advisors: %s unavailable (%s)", s, e)
                st = None
            if st:
                out[s] = st
        return out
    stocks = pull([s for s in symbols if "/" not in s])
    for s in stocks.values():
        s["grade"] = grade(s)
    return {"sectors": pull(SECTORS), "market": pull(MARKET), "watchlist": stocks}


def facts_for(kind: str, data: dict, money: dict | None) -> dict:
    if kind == "trend":
        sec = sorted(((SECTORS[k], v) for k, v in data["sectors"].items()), key=lambda kv: -(kv[1]["chg_1m"] or 0))
        wl = sorted(data["watchlist"].items(), key=lambda kv: -(kv[1]["chg_1m"] or 0))
        return {"sectors_by_1_month_change": [{"sector": n, **{k: v[k] for k in ("chg_1w", "chg_1m", "chg_3m", "above_50d_avg")}} for n, v in sec],
                "watchlist_by_1_month_change": [{"symbol": s, **{k: v[k] for k in ("chg_1w", "chg_1m", "chg_3m", "above_50d_avg", "grade")}} for s, v in wl]}
    if kind == "market":
        return {"markets": {MARKET[k]: {x: v[x] for x in ("last", "chg_1w", "chg_1m", "chg_1y", "above_50d_avg")}
                            for k, v in data["market"].items()},
                "desk_money": money or {}}
    return {"watchlist_graded": [{"symbol": s, **v} for s, v in sorted(data["watchlist"].items(), key=lambda kv: kv[1]["grade"])],
            "grades": "A strong and healthy, B mixed, C weak, D falling hard (down 10%+ in a month or 30%+ off its high)"}


def rules_read(kind: str, data: dict, money: dict | None) -> dict:
    wl = data["watchlist"]
    up = sorted(wl.items(), key=lambda kv: -(kv[1]["chg_1m"] or 0))
    if kind == "trend":
        sec = sorted(data["sectors"].items(), key=lambda kv: -(kv[1]["chg_1m"] or 0))
        top, low = sec[:3], sec[-3:]
        return {"headline": f"Leading: {', '.join(SECTORS[k] for k, _ in top[:2]) or 'n/a'}",
                "summary": "Sectors and stocks ranked by their move over the past month.",
                "highlights": [f"{SECTORS[k]} {v['chg_1m']:+.1f}% this month" for k, v in top]
                + [f"Lagging: {SECTORS[k]} {v['chg_1m']:+.1f}%" for k, v in low],
                "ideas": [{"name": s, "horizon": "trend", "why": f"{v['chg_1m']:+.1f}% in a month, grade {v['grade']}",
                           "risk": "Strong runs can reverse quickly."} for s, v in up[:3]],
                "watch_next": [f"{s} turning: {v['chg_1w']:+.1f}% this week vs {v['chg_1m']:+.1f}% this month"
                               for s, v in up if (v["chg_1w"] or 0) * (v["chg_1m"] or 0) < 0][:4]}
    if kind == "market":
        m = data["market"]
        spy, vix = m.get("SPY", {}), m.get("^VIX", {})
        mood = "risk-on" if spy.get("above_50d_avg") and (vix.get("last") or 30) < 20 else "risk-off" if (vix.get("last") or 0) > 25 else "mixed"
        hl = [f"{MARKET[k]}: {v['chg_1m']:+.1f}% this month" for k, v in m.items()]
        if money:
            hl.insert(0, f"Desk: ${money.get('equity', 0):,.0f}, {money.get('total_return_pct', 0):+.2f}% since start, "
                         f"today {money.get('day_pnl', 0):+,.0f}")
        return {"headline": f"Market mood: {mood}", "summary": f"S&P 500 {spy.get('chg_1m', 0):+.1f}% this month; "
                f"fear gauge at {vix.get('last', '?')}.", "highlights": hl, "ideas": [],
                "watch_next": ["Fear gauge above 25", "S&P 500 dropping under its 50-day average", "10-year yield jumps"]}
    good = [(s, v) for s, v in wl.items() if v["grade"] == "A"]
    longs = sorted(good, key=lambda kv: -(kv[1]["chg_1y"] or 0))[:3]
    shorts = sorted(good, key=lambda kv: -(kv[1]["chg_1m"] or 0))[:3]
    avoid = [(s, v) for s, v in wl.items() if v["grade"] == "D"]
    return {"headline": f"{len(good)} strong stocks, {len(avoid)} falling hard",
            "summary": "Graded on 1-, 3- and 12-month moves, the 50- and 200-day averages and distance from the yearly high.",
            "highlights": [f"Grade {g}: {sum(1 for v in wl.values() if v['grade'] == g)} stocks" for g in "ABCD"],
            "ideas": [{"name": s, "horizon": "short term", "why": f"{v['chg_1m']:+.1f}% this month, above its 50-day average",
                       "risk": "Short-term moves are noisy."} for s, v in shorts]
            + [{"name": s, "horizon": "long term", "why": f"{v['chg_1y']:+.1f}% over a year, near its high",
                "risk": "Even strong companies can fall 30%+ in a bad market."} for s, v in longs]
            + [{"name": s, "horizon": "avoid", "why": f"{v['chg_1m']:+.1f}% this month, {v['off_1y_high_pct']:.0f}% off its high",
                "risk": "Could bounce, but the trend is down."} for s, v in avoid[:3]],
            "watch_next": ["Grades update daily", "A stock dropping from A to C is a warning"]}


def ask_haiku(system: str, facts: dict, client) -> tuple[dict, dict]:
    response = client.messages.create(
        model=MODEL, max_tokens=2000,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=system,
        messages=[{"role": "user", "content": "Today's data (JSON):\n" + json.dumps(facts, default=str)}],
    )
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"no usable answer ({response.stop_reason})")
    text = next(b.text for b in reversed(response.content) if b.type == "text")
    u = response.usage
    return json.loads(text), {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                              "cost_usd": round((u.input_tokens * PRICE_IN + u.output_tokens * PRICE_OUT) / 1e6, 5)}


def run_all(src, symbols: list[str], money: dict | None = None, force: bool = False, client=None,
            folder: Path = DIR, now: float | None = None) -> dict:
    """All three reads, each cached for 20 hours."""
    now = now or time.time()
    path = folder / "advisors.json"
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    if not force and old.get("time") and now - old["time"] < 20 * 3600:
        return old
    data = gather(src, symbols)
    if not data["market"] and not data["watchlist"]:
        return old or {"time": now, "reads": {}, "note": "price data unavailable"}
    client = client if client is not None else _client()
    out = {"time": now, "reads": {}, "grades": {s: v["grade"] for s, v in data["watchlist"].items()},
           "spend_total_usd": old.get("spend_total_usd", 0.0)}
    for kind, (title, system) in ROLES.items():
        facts = facts_for(kind, data, money)
        entry = {"title": title, "source": "rules", "read": rules_read(kind, data, money)}
        if client is not None:
            try:
                read, usage = ask_haiku(system, facts, client)
                entry.update(source="claude", model=MODEL, read=read, usage=usage)
                out["spend_total_usd"] = round(out["spend_total_usd"] + usage["cost_usd"], 5)
            except Exception as e:
                log.warning("advisor %s: Claude call failed: %s", kind, e)
                entry["note"] = f"Claude call failed ({type(e).__name__}); showing the rules read."
        out["reads"][kind] = entry
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, default=str))
    except OSError:
        pass
    return out
