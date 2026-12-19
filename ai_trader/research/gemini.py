"""The heroes' second brain: market research from Google Gemini, free tier only.

Cost: $0, by construction.
* Use a key from a Google AI Studio project with billing DISABLED. Such a key
  cannot be charged; when the free quota runs out Google answers 429 and this
  module simply waits.
* A local limiter (persisted per day in ~/.ai_trader/gemini_usage.json) keeps
  requests under the most conservative free-tier reports (default 20/day).
* One request researches every symbol for every hero at once.

Safety:
* Only ticker symbols and public price context are sent (no account data).
  Free-tier prompts may be used by Google to improve its products.
* Research can only REDUCE risk: "avoid" blocks new entries in a symbol,
  "elevated" shrinks size. It never creates or enlarges a trade.
* It is never used in backtests: a model that has read the news after a
  historical date would leak the future into the test.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import requests

from ..config import ResearchConfig

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta"
RISK_FLAGS = ("none", "elevated", "avoid")


@dataclass
class ResearchNote:
    symbol: str
    sentiment: float = 0.0  # -1 bearish .. +1 bullish
    risk_flag: str = "none"  # none | elevated | avoid
    summary: str = ""
    catalysts: list[str] = field(default_factory=list)
    hero_insights: dict[str, str] = field(default_factory=dict)  # hero id -> one-liner
    grounded: bool = False
    fetched_at: float = 0.0


class DailyBudget:
    """Requests per day (persisted) and per minute (in memory)."""

    def __init__(self, per_day: int, per_minute: int, path: Path | None = None):
        self.per_day, self.per_minute = per_day, per_minute
        self.path = path or Path.home() / ".ai_trader" / "gemini_usage.json"
        self._recent: list[float] = []
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        if data.get("day") != str(date.today()):
            data = {"day": str(date.today()), "count": 0}
        return data

    def used_today(self) -> int:
        return self._load()["count"]

    def try_spend(self) -> bool:
        with self._lock:
            now = time.time()
            self._recent = [t for t in self._recent if now - t < 60]
            data = self._load()
            if data["count"] >= self.per_day or len(self._recent) >= self.per_minute:
                return False
            data["count"] += 1
            self._recent.append(now)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data))
            return True


class GeminiResearcher:
    def __init__(self, cfg: ResearchConfig, api_key: str | None = None, session: requests.Session | None = None,
                 budget: DailyBudget | None = None):
        self.cfg = cfg
        self.key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        self.http = session or requests.Session()
        self.budget = budget or DailyBudget(cfg.max_per_day, cfg.max_per_minute)
        self.model = cfg.model or os.environ.get("GEMINI_MODEL", "")
        self.notes: dict[str, ResearchNote] = {}
        self.status = "standing by" if self.available else "not connected (no GEMINI_API_KEY)"
        self.last_error: str | None = None
        self.search_ok = cfg.use_search
        self.backoff_until = 0.0
        self.calls = 0
        self.briefs: dict[str, dict] = {}

    @property
    def available(self) -> bool:
        return self.cfg.enabled and bool(self.key)

    # -- HTTP ----------------------------------------------------------------
    def _headers(self) -> dict:
        return {"x-goog-api-key": self.key, "Content-Type": "application/json"}

    def pick_model(self) -> str:
        """Choose a Flash model this key can call (free tier serves Flash models)."""
        if self.model:
            return self.model
        r = self.http.get(f"{API}/models", headers=self._headers(), params={"pageSize": 200}, timeout=20)
        r.raise_for_status()
        names = [m["name"].split("/", 1)[-1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        flash = [n for n in names if "flash" in n and "image" not in n and "tts" not in n and "live" not in n]
        stable = [n for n in flash if "preview" not in n and "exp" not in n] or flash
        if not stable:
            raise RuntimeError("no Flash model available for this key")

        def version(n: str) -> tuple:
            return tuple(int(x) for x in re.findall(r"\d+", n)[:2]) + (0 if "lite" in n else 1,)

        self.model = max(stable, key=version)
        log.info("Gemini research model: %s", self.model)
        return self.model

    def _generate(self, prompt: str) -> tuple[str, bool]:
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.4, "maxOutputTokens": 4096}}
        if self.search_ok:
            body["tools"] = [{"google_search": {}}]
        url = f"{API}/models/{self.pick_model()}:generateContent"
        r = self.http.post(url, headers=self._headers(), json=body, timeout=90)
        if r.status_code == 400 and self.search_ok:
            # Search grounding refused for this model/tier: carry on without it.
            self.search_ok = False
            body.pop("tools")
            r = self.http.post(url, headers=self._headers(), json=body, timeout=90)
        if r.status_code == 429:
            raise QuotaExhausted(r.text[:200])
        r.raise_for_status()
        data = r.json()
        cand = (data.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        return text, bool(cand.get("groundingMetadata"))

    # -- research ------------------------------------------------------------
    def research(self, context: dict[str, dict], heroes: dict[str, str]) -> dict[str, ResearchNote]:
        """context: symbol -> public price facts. heroes: hero id -> what that hero wants to know."""
        if not self.available or time.time() < self.backoff_until:
            return self.notes
        if not self.budget.try_spend():
            self.status = f"free daily budget used ({self.budget.used_today()}/{self.cfg.max_per_day})"
            return self.notes
        self.calls += 1
        try:
            text, grounded = self._generate(build_prompt(context, heroes))
            parsed = parse_notes(text, list(context), list(heroes))
            now = time.time()
            for n in parsed.values():
                n.grounded, n.fetched_at = grounded, now
            self.notes.update(parsed)
            self.status = f"briefed on {len(parsed)} symbols" + (" with live search" if grounded else "")
            self.last_error = None
        except QuotaExhausted as e:
            self.backoff_until = time.time() + 15 * 60
            self.status, self.last_error = "free quota reached, resting 15 min", str(e)
        except (requests.RequestException, RuntimeError, ValueError) as e:
            self.backoff_until = time.time() + 5 * 60
            self.status, self.last_error = "research unavailable, retrying later", f"{type(e).__name__}: {e}"
            log.warning("Gemini research failed: %s", e)
        return self.notes

    def brief(self, topic: str, prompt: str, max_age_hours: float = 20) -> dict | None:
        """A short free-tier briefing on a topic (consumer trends, housing), at most once a day each.

        Returns {"text", "grounded", "fetched_at"} or the cached briefing; None if unavailable.
        Uses the same daily budget as the ticker research, so the free limits still hold.
        """
        cached = self.briefs.get(topic)
        if cached and time.time() - cached["fetched_at"] < max_age_hours * 3600:
            return cached
        if not self.available or time.time() < self.backoff_until or not self.budget.try_spend():
            return cached
        self.calls += 1
        try:
            text, grounded = self._generate(prompt)
            self.briefs[topic] = {"text": text.strip()[:4000], "grounded": grounded, "fetched_at": time.time()}
        except QuotaExhausted as e:
            self.backoff_until = time.time() + 15 * 60
            self.status, self.last_error = "free quota reached, resting 15 min", str(e)
        except (requests.RequestException, RuntimeError, ValueError) as e:
            self.backoff_until = time.time() + 5 * 60
            self.last_error = f"{type(e).__name__}: {e}"
            log.warning("Gemini briefing failed: %s", e)
        return self.briefs.get(topic)

    def risk_flags(self) -> dict[str, str]:
        stale = time.time() - 3 * 3600
        return {s: n.risk_flag for s, n in self.notes.items() if n.fetched_at >= stale}


class QuotaExhausted(Exception):
    pass


def build_prompt(context: dict[str, dict], heroes: dict[str, str]) -> str:
    lines = "\n".join(f"- {s}: {json.dumps(c)}" for s, c in context.items())
    asks = "\n".join(f'- "{h}": {q}' for h, q in heroes.items())
    return f"""You are the research analyst supporting an intraday trading desk. For each US-listed \
ticker below, check today's news and scheduled events (earnings, guidance, FDA/regulatory \
decisions, trading halts, major macro releases) and summarise what matters for the next few hours.

Tickers with public intraday context:
{lines}

Each specialist on the desk wants one short insight (max 20 words) from their angle:
{asks}

Set risk_flag to "avoid" only for event risk that makes intraday trading reckless today \
(e.g. earnings or a binary decision within the session, a halt). Use "elevated" for unusual \
news-driven volatility. Otherwise "none". Do not invent news; if you found nothing, say so.

Reply with ONLY a JSON object, no prose, in exactly this shape:
{{"notes": [{{"symbol": "TICKER", "sentiment": 0.0, "risk_flag": "none", "summary": "...", \
"catalysts": ["..."], "hero_insights": {{"hero_id": "..."}}}}]}}
sentiment is a number from -1 (bearish) to 1 (bullish)."""


def parse_notes(text: str, symbols: list[str], hero_ids: list[str]) -> dict[str, ResearchNote]:
    """Lenient parse: grounded replies can't use JSON mode, so extract the JSON object."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in research reply")
    data = json.loads(m.group(0))
    out: dict[str, ResearchNote] = {}
    for item in data.get("notes", []):
        sym = str(item.get("symbol", "")).upper()
        if sym not in symbols:
            continue
        flag = str(item.get("risk_flag", "none")).lower()
        try:
            sentiment = max(-1.0, min(1.0, float(item.get("sentiment", 0))))
        except (TypeError, ValueError):
            sentiment = 0.0
        insights = item.get("hero_insights") or {}
        out[sym] = ResearchNote(
            symbol=sym, sentiment=sentiment,
            risk_flag=flag if flag in RISK_FLAGS else "none",
            summary=str(item.get("summary", ""))[:400],
            catalysts=[str(c)[:120] for c in (item.get("catalysts") or [])][:4],
            hero_insights={h: str(v)[:160] for h, v in insights.items() if h in hero_ids},
        )
    return out
