"""Tier 3b (optional): a Claude reviewer acting as chief risk officer.

Design rules, chosen to protect return-on-spend:
* It is only consulted for high-conviction proposals that already passed the
  rule-based risk manager, so most bars cost nothing.
* It can veto a trade or shrink it (size multiplier 0..1). It can never enlarge
  a trade or bypass a risk limit.
* A hard dollar budget caps total API spend; once spent, the desk keeps running
  on rules alone. Spend is booked against P&L in the report.

Requires `pip install anthropic` and credentials (`ant auth login`, or set
ANTHROPIC_API_KEY).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import pandas as pd

from ..config import LLMConfig
from .base import TradeProposal

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the chief risk officer on an intraday trading desk. Analyst \
agents and a strategist have proposed a trade that already passed the desk's hard risk \
limits. Your job is to catch what rules miss: conflicting evidence, a regime that does \
not suit the setup, a stop placed where noise will hit it, or a setup that looks late.

Approve only when the evidence is coherent. You may approve at reduced size when the \
case is reasonable but not clean. Reject when the signals contradict each other or the \
setup does not fit the regime. Be brief and specific in your reasoning."""

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["approve", "reject"]},
        "size_multiplier": {"type": "number"},
        "reasoning": {"type": "string"},
    },
    "required": ["decision", "size_multiplier", "reasoning"],
    "additionalProperties": False,
}


@dataclass
class Review:
    approved: bool
    size_multiplier: float
    reasoning: str
    cost_usd: float = 0.0


class ClaudeReviewer:
    def __init__(self, cfg: LLMConfig, client=None):
        self.cfg = cfg
        self.spent = 0.0
        self.calls = 0
        self.vetoes = 0
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic()
        return self._client

    def wants(self, p: TradeProposal) -> bool:
        return self.cfg.enabled and p.conviction >= self.cfg.min_conviction and self.spent < self.cfg.budget_usd

    def _brief(self, p: TradeProposal, row: pd.Series, recent: dict) -> str:
        sigs = "\n".join(
            f"- {s.agent}: direction {s.direction:+.0f}, confidence {s.confidence:.2f} ({s.rationale})"
            for s in p.signals
        )
        return (
            f"Proposal: {'LONG' if p.direction > 0 else 'SHORT'} {p.symbol} at ~{p.entry_ref:.2f}\n"
            f"Stop {p.stop:.2f}, target {p.target:.2f} (reward:risk {p.reward_risk:.1f})\n"
            f"Regime: {p.regime}; strategist conviction {p.conviction:.2f}\n"
            f"Time: {row.name}, bar {int(row.bar_of_day)} of {int(row.bars_in_day)}\n"
            f"Market: RSI {row.rsi:.0f}, ADX {row.adx:.0f}, VWAP deviation {row.vwap_dev:+.2f} ATR, "
            f"vol ratio {row.vol_ratio:.2f}, relative volume {row.rel_volume:.2f}\n"
            f"Analyst signals:\n{sigs}\n"
            f"Desk today: {json.dumps(recent)}\n\n"
            "Return your decision. size_multiplier must be between 0 and 1."
        )

    def review(self, p: TradeProposal, row: pd.Series, recent: dict) -> Review:
        import anthropic

        self.calls += 1
        try:
            resp = self.client.beta.messages.create(
                model=self.cfg.model,
                max_tokens=4000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                system=SYSTEM_PROMPT,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": DECISION_SCHEMA}},
                messages=[{"role": "user", "content": self._brief(p, row, recent)}],
            )
        except anthropic.RateLimitError as e:
            return self._failed(f"rate limited: {e}")
        except anthropic.APIStatusError as e:
            return self._failed(f"API error {e.status_code}: {e}")
        except anthropic.APIConnectionError as e:
            return self._failed(f"connection error: {e}")

        cost = (resp.usage.input_tokens * self.cfg.input_cost_per_mtok
                + resp.usage.output_tokens * self.cfg.output_cost_per_mtok) / 1e6
        self.spent += cost
        if resp.stop_reason == "refusal":
            return self._failed("model declined", cost)
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            data = json.loads(text)
            mult = float(min(1.0, max(0.0, data["size_multiplier"])))
            approved = data["decision"] == "approve" and mult > 0
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return self._failed("unparseable response", cost)
        if not approved:
            self.vetoes += 1
        return Review(approved, mult if approved else 0.0, data.get("reasoning", ""), cost)

    def _failed(self, why: str, cost: float = 0.0) -> Review:
        log.warning("Claude reviewer unavailable (%s); fail_open=%s", why, self.cfg.fail_open)
        return Review(self.cfg.fail_open, 1.0 if self.cfg.fail_open else 0.0, f"reviewer failed: {why}", cost)
