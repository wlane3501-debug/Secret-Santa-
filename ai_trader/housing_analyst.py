"""Your housing-market analyst: a once-a-day read on crash risk, on the cheapest Claude model.

Every day it gathers the Housing Watch numbers (the 0-100 stress gauge, what's driving it, home
builders, mortgage lenders, REITs, rates, the paper "bet against housing" replay) plus any
housing-related Kalshi markets the Kalshi bot saw, and hands that one compact fact sheet to
Claude Haiku 5.5 (Anthropic's lowest-cost model, about $0.10 per million input tokens) at low
effort, with a fixed JSON answer format. One read costs well under a tenth of a cent.

The numbers always come from the data, never from the model: the model only explains them,
lists what to watch and how to prepare. If no Anthropic key is set (or the call fails) it falls
back to a free rules-based read from the same numbers, so the tab always has an answer.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"          # the lowest-cost Claude model
PRICE_IN, PRICE_OUT = 0.10, 0.50    # USD per million tokens
PATH = Path.home() / ".ai_trader" / "housing_analyst.json"
HOUSING_WORDS = ("home", "housing", "mortgage", "case-shiller", "case shiller", "rent", "real estate",
                 "existing home", "new home", "housing starts", "building permits")

SYSTEM = (
    "You are a careful personal housing-market analyst for one retail investor. You get a daily fact "
    "sheet computed from market data. Explain what it means in plain words for someone who is not a "
    "finance professional. Use only the numbers given; never invent data, dates or prices. Be honest "
    "that crashes are hard to time and that betting against housing has often lost money on this "
    "history. Bet-against ideas are for paper practice or careful small positions, each with its risk."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "risk_level": {"type": "string", "enum": ["calm", "watch", "warning", "crash_risk"]},
        "summary": {"type": "string"},
        "warning_signs": {"type": "array", "items": {"type": "string"}},
        "reassuring_signs": {"type": "array", "items": {"type": "string"}},
        "prepare_steps": {"type": "array", "items": {"type": "string"}},
        "bet_against_ideas": {"type": "array", "items": {
            "type": "object",
            "properties": {"idea": {"type": "string"}, "when": {"type": "string"}, "risk": {"type": "string"}},
            "required": ["idea", "when", "risk"], "additionalProperties": False}},
        "watch_next": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["headline", "risk_level", "summary", "warning_signs", "reassuring_signs", "prepare_steps",
                 "bet_against_ideas", "watch_next"],
    "additionalProperties": False,
}

LEVEL = {"Calm": "calm", "Watch": "watch", "Warning": "warning", "Crash risk": "crash_risk"}


def housing_markets(events: list[dict], limit: int = 12) -> list[dict]:
    """Open Kalshi markets about housing (prices, mortgage rates, sales, starts...)."""
    from .kalshi.api import market_view
    out = []
    for ev in events:
        title = (ev.get("title") or "").lower()
        if not any(w in title for w in HOUSING_WORDS) or (ev.get("event_ticker") or "").startswith("KXMVE"):
            continue
        for mk in ev.get("markets") or []:
            v = market_view(mk)
            if v["yes_bid"] > 0 and v["yes_ask"] > 0:
                out.append({"title": f"{ev.get('title')}: {v['yes_sub'] or v['title']}", "ticker": v["ticker"],
                            "yes": round((v["yes_bid"] + v["yes_ask"]) / 2, 3), "close": v["close"],
                            "volume": v["volume"]})
    out.sort(key=lambda m: -(m["volume"] or 0))
    return out[:limit]


def fact_sheet(h: dict, kalshi: list[dict] | None = None) -> dict:
    rp = h.get("replay") or {}
    return {
        "as_of": h.get("as_of"), "stress_gauge_0_100": h.get("index"), "gauge_level": h.get("level"),
        "gauge_change_past_week": h.get("week_change"), "paper_bet_opens_at": h.get("enter_at"),
        "drivers_0_100": [{"signal": d["label"], "score": d["score"]} for d in (h.get("drivers") or [])[:10]],
        "prices": {k: {"name": v["name"], "last": v["last"], "change_1m_pct": v["chg_1m"], "change_1y_pct": v["chg_1y"]}
                   for k, v in (h.get("market") or {}).items()},
        "paper_bet_against_housing_replay": {v["label"]: {"return_pct": v.get("return_pct"), "trades": v.get("n_trades"),
                                                          "win_rate_pct": v.get("win_rate"), "open_now": bool(v.get("open"))}
                                             for k, v in rp.items() if isinstance(v, dict) and "n_trades" in v},
        "kalshi_housing_markets": [{"market": m["title"], "yes_price": m["yes"]} for m in (kalshi or [])[:8]],
        "official_data_included": bool(h.get("official_data")), "sample_data": bool(h.get("sample")),
    }


def rules_read(facts: dict) -> dict:
    """Free fallback: the same structure, from simple rules on the numbers."""
    g = facts.get("stress_gauge_0_100") or 0
    level = LEVEL.get(facts.get("gauge_level"), "watch")
    hot = [d for d in facts["drivers_0_100"] if d["score"] >= 70]
    cool = [d for d in facts["drivers_0_100"] if d["score"] <= 30]
    itb = facts["prices"].get("ITB", {})
    steps = {"calm": ["Nothing to do: keep watching the gauge weekly."],
             "watch": ["Avoid adding new housing-sensitive stocks.", "Know which of your holdings depend on housing."],
             "warning": ["Trim housing-sensitive stocks.", "Keep cash ready.", "Practice the bet-against plan on paper."],
             "crash_risk": ["Cut housing exposure.", "Hold more cash.", "Only small, defined-risk bets against housing."]}[level]
    return {
        "headline": f"Housing stress {g:.0f}/100: {facts.get('gauge_level')}",
        "risk_level": level,
        "summary": (f"The gauge is {g:.0f} ({facts.get('gauge_level')}), "
                    f"{'up' if (facts.get('gauge_change_past_week') or 0) >= 0 else 'down'} "
                    f"{abs(facts.get('gauge_change_past_week') or 0):.1f} this week. Home builders (ITB) are "
                    f"{itb.get('change_1m_pct', 0):+.1f}% this month and {itb.get('change_1y_pct', 0):+.1f}% this year."),
        "warning_signs": [f"{d['signal']} is at {d['score']:.0f}/100" for d in hot] or ["No signal is in its stressed zone."],
        "reassuring_signs": [f"{d['signal']} is calm at {d['score']:.0f}/100" for d in cool],
        "prepare_steps": steps,
        "bet_against_ideas": [
            {"idea": "Buy put options on home builders (ITB)", "when": f"Only after the gauge holds above {facts.get('paper_bet_opens_at')} for 5 days",
             "risk": "Puts can expire worthless if the drop comes late."},
            {"idea": "Inverse real-estate ETF (SRS)", "when": "Short holding periods during a confirmed slide",
             "risk": "2x daily reset: loses value in choppy markets."},
        ],
        "watch_next": ["The stress gauge crossing 60 (Warning) and 75 (Crash risk)", "Home-builder stocks vs the S&P 500",
                       "Mortgage lenders (REM)", "The 10-year yield"],
    }


def _client():
    """An Anthropic client if credentials and the SDK are present, else None."""
    try:
        import anthropic
    except ImportError:
        return None
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
            or os.environ.get("ANTHROPIC_PROFILE") or (Path.home() / ".config" / "anthropic").exists()):
        return None
    return anthropic.Anthropic(timeout=60.0, max_retries=2)


def ai_read(facts: dict, client) -> tuple[dict, dict]:
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": "Today's housing fact sheet (JSON):\n" + json.dumps(facts, default=str)}],
    )
    if response.stop_reason != "end_turn":  # max_tokens, refusal, schema_enforcement_failed: don't use it
        raise RuntimeError(f"no usable answer ({response.stop_reason})")
    text = next(b.text for b in reversed(response.content) if b.type == "text")
    u = response.usage
    cost = (u.input_tokens * PRICE_IN + u.output_tokens * PRICE_OUT) / 1e6
    return json.loads(text), {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                              "cost_usd": round(cost, 5)}


def analyze(housing: dict, kalshi_markets: list[dict] | None = None, force: bool = False,
            path: Path = PATH, client=None, now: float | None = None) -> dict:
    """Today's read (cached for 20 hours). Uses Claude Haiku if available, else the free rules."""
    now = now or time.time()
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    if not force and old.get("time") and now - old["time"] < 20 * 3600 and old.get("as_of") == housing.get("as_of"):
        return old
    facts = fact_sheet(housing, kalshi_markets)
    out = {"time": now, "as_of": housing.get("as_of"), "facts": facts, "kalshi": kalshi_markets or [],
           "spend_total_usd": old.get("spend_total_usd", 0.0), "runs": old.get("runs", 0)}
    client = client if client is not None else _client()
    if housing.get("sample"):
        out.update(source="rules", note="Price data unavailable: showing a rules read of sample data.", read=rules_read(facts))
    elif client is None:
        out.update(source="rules", read=rules_read(facts),
                   note="Free rules-based read. Add an Anthropic API key to get the Claude Haiku analyst (about $0.03 a month).")
    else:
        try:
            read, usage = ai_read(facts, client)
            read["risk_level"] = LEVEL.get(housing.get("level"), read.get("risk_level"))  # the gauge decides the level
            out.update(source="claude", model=MODEL, read=read, usage=usage,
                       spend_total_usd=round(out["spend_total_usd"] + usage["cost_usd"], 5), runs=out["runs"] + 1)
        except Exception as e:
            log.warning("housing analyst: Claude call failed: %s", e)
            out.update(source="rules", read=rules_read(facts), note=f"Claude call failed ({type(e).__name__}); showing the rules read.")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, default=str))
    except OSError:
        pass
    return out
