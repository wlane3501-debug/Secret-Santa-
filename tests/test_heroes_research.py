"""Hero personas and the Gemini second brain (fake HTTP: no network, no key, no cost)."""

import json
from types import SimpleNamespace

import pytest

from ai_trader import Desk, TraderConfig
from ai_trader.agents.analysts import default_analysts
from ai_trader.agents.base import TradeProposal
from ai_trader.agents.risk import RiskManager
from ai_trader.config import ResearchConfig
from ai_trader.data import synthetic_market
from ai_trader.features import compute_features
from ai_trader.heroes import BY_AGENT, HEROES, comms, hero_states, research_asks
from ai_trader.portfolio import Portfolio
from ai_trader.research.gemini import DailyBudget, GeminiResearcher, parse_notes

import pandas as pd


# --- heroes -----------------------------------------------------------------

def test_every_agent_has_a_hero():
    for a in default_analysts():
        assert a.name in BY_AGENT
    for agent in ["regime", "strategist", "risk", "reviewer", "monitor", "execution"]:
        assert agent in BY_AGENT
    assert len({h["id"] for h in HEROES}) == len(HEROES)


def _desk():
    d = Desk()
    for ts, row in compute_features(synthetic_market(days=6, seed=2, trend_strength=3)).iterrows():
        d.on_bar("SYN0", row)
    return d


def test_hero_states_and_comms():
    d = _desk()
    st = hero_states(d)
    assert len(st["heroes"]) == len(HEROES) and st["scene"]["symbol"] == "SYN0"
    for h in st["heroes"]:
        assert h["thought"] and 0 <= h["energy"] <= 1 and "{" not in h["thought"]
    c = comms(d)
    assert c and [m["time"] for m in c] == sorted((m["time"] for m in c), reverse=True)


# --- Gemini research ---------------------------------------------------------

REPLY = {"notes": [
    {"symbol": "AAPL", "sentiment": 0.4, "risk_flag": "none", "summary": "Quiet day.", "catalysts": [],
     "hero_insights": {"forge": "Trend intact after product news.", "intruder": "ignored"}},
    {"symbol": "NVDA", "sentiment": -2, "risk_flag": "avoid", "summary": "Earnings after the close.",
     "catalysts": ["Earnings 4pm"], "hero_insights": {}},
    {"symbol": "FAKE", "risk_flag": "avoid"},
]}


class FakeHTTP:
    """Simulates the Gemini REST API: model list, search refusal, quota exhaustion."""

    def __init__(self, refuse_search=False, quota=False):
        self.refuse_search, self.quota, self.posts = refuse_search, quota, []

    def get(self, url, headers=None, params=None, timeout=None):
        assert headers["x-goog-api-key"] == "k"
        models = [{"name": "models/gemini-9-flash", "supportedGenerationMethods": ["generateContent"]},
                  {"name": "models/gemini-9-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                  {"name": "models/gemini-9-pro", "supportedGenerationMethods": ["generateContent"]},
                  {"name": "models/gemini-10-flash-preview", "supportedGenerationMethods": ["generateContent"]}]
        return SimpleNamespace(status_code=200, json=lambda: {"models": models}, raise_for_status=lambda: None)

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append((url, json))
        if self.quota:
            return SimpleNamespace(status_code=429, text="quota", raise_for_status=lambda: None)
        if self.refuse_search and "tools" in json:
            return SimpleNamespace(status_code=400, text="no search", raise_for_status=lambda: None)
        body = {"candidates": [{"content": {"parts": [{"text": "Here you go:\n```json\n" + _json(REPLY) + "\n```"}]},
                                **({"groundingMetadata": {"webSearchQueries": ["x"]}} if "tools" in json else {})}]}
        return SimpleNamespace(status_code=200, json=lambda: body, raise_for_status=lambda: None)


def _json(x):
    return json.dumps(x)


def researcher(tmp_path, http, per_day=20):
    cfg = ResearchConfig(max_per_day=per_day, max_per_minute=5)
    return GeminiResearcher(cfg, api_key="k", session=http, budget=DailyBudget(per_day, 5, tmp_path / "u.json"))


CTX = {"AAPL": {"last_price": 200.0}, "NVDA": {"last_price": 900.0}}


def test_research_parses_picks_stable_flash_and_grounds(tmp_path):
    http = FakeHTTP()
    r = researcher(tmp_path, http)
    notes = r.research(CTX, research_asks())
    assert r.model == "gemini-9-flash"  # stable Flash, not lite/pro/preview
    assert notes["NVDA"].risk_flag == "avoid" and notes["NVDA"].sentiment == -1.0
    assert notes["AAPL"].hero_insights == {"forge": "Trend intact after product news."}
    assert "FAKE" not in notes and notes["AAPL"].grounded
    sent = http.posts[0][1]["contents"][0]["parts"][0]["text"]
    assert "AAPL" in sent and "equity" not in sent.lower()  # no account data leaves the machine


def test_search_refusal_falls_back_without_search(tmp_path):
    http = FakeHTTP(refuse_search=True)
    r = researcher(tmp_path, http)
    notes = r.research(CTX, research_asks())
    assert notes and not r.search_ok and "tools" not in http.posts[-1][1]


def test_quota_exhaustion_backs_off(tmp_path):
    r = researcher(tmp_path, FakeHTTP(quota=True))
    r.research(CTX, research_asks())
    assert "quota" in r.status and r.backoff_until > 0


def test_daily_budget_is_enforced_and_persisted(tmp_path):
    http = FakeHTTP()
    r = researcher(tmp_path, http, per_day=2)
    for _ in range(5):
        r.backoff_until = 0
        r.research(CTX, research_asks())
    assert len(http.posts) == 2
    assert DailyBudget(2, 5, tmp_path / "u.json").used_today() == 2  # survives a restart
    assert "budget" in r.status


def test_no_key_means_no_calls(tmp_path):
    http = FakeHTTP()
    r = GeminiResearcher(ResearchConfig(), api_key="", session=http)
    assert not r.available and r.research(CTX, research_asks()) == {} and http.posts == []


def test_parse_rejects_garbage():
    with pytest.raises(ValueError):
        parse_notes("sorry, no idea", ["AAPL"], ["forge"])


# --- research can only reduce risk ------------------------------------------------

def _row():
    return pd.Series(dict(bar_of_day=20, bars_in_day=78, vol_ratio=1.0, close=100.0, atr=0.5),
                     name=pd.Timestamp("2026-01-05 11:10"))


def test_research_flags_only_reduce_risk():
    cfg = TraderConfig()
    p = TradeProposal("NVDA", 1, 1.0, 100.0, 99.25, 101.5, "trending", [])
    base = RiskManager(cfg.risk, cfg.strategy, cfg.costs).review(p, _row(), Portfolio(100_000)).order.qty
    rm = RiskManager(cfg.risk, cfg.strategy, cfg.costs)
    rm.research_flags = {"NVDA": "avoid"}
    assert rm.review(p, _row(), Portfolio(100_000)).reason == "research: event risk today"
    rm.research_flags = {"NVDA": "elevated"}
    assert rm.review(p, _row(), Portfolio(100_000)).order.qty == pytest.approx(base / 2, abs=1)
