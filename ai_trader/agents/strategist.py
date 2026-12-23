"""Tier 2: the strategist.

Combines analyst signals into one consensus using two kinds of weight:

* a regime prior (which styles tend to work in trending vs ranging markets), and
* a learned skill weight per analyst, updated online with a multiplicative-weights
  (Hedge) rule: every signal is graded `learning_horizon` bars later against what
  the price actually did, so analysts that keep being right gain influence and
  those that keep being wrong lose it. Grading only uses bars that have already
  happened, so this never peeks into the future.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque

import numpy as np
import pandas as pd

from ..config import StrategyConfig
from .analysts import REGIME_PRIORS, RegimeAnalyst
from .base import Signal, TradeProposal


class Strategist:
    def __init__(self, analysts: list, cfg: StrategyConfig):
        self.analysts = analysts
        self.cfg = cfg
        self.regime_agent = RegimeAnalyst()
        self.weights: dict[str, float] = {a.name: 1.0 for a in analysts}
        self._pending: dict[str, deque] = defaultdict(deque)  # symbol -> (bar, session, close, rv, scores)
        self.grades: dict[str, list[float]] = defaultdict(list)
        self.last: dict[str, dict] = {}  # symbol -> latest regime/consensus/signals (for the app)

    # -- learning ---------------------------------------------------------
    def _learn(self, symbol: str, bar: int, row: pd.Series) -> None:
        q = self._pending[symbol]
        h = self.cfg.learning_horizon
        eta = self.cfg.learning_rate * 0.02
        while q and q[0][0] <= bar - h:
            then_bar, session, then_close, rv, scores = q.popleft()
            if then_bar != bar - h or session != row.session or not rv or math.isnan(rv):
                continue  # don't grade across the overnight gap
            z = float(np.clip((row.close / then_close - 1) / (rv * math.sqrt(h)), -2, 2))
            for name, s in scores.items():
                if s == 0:
                    continue
                self.grades[name].append(s * z)
                w = self.weights[name] * math.exp(eta * s * z)
                self.weights[name] = w
        # Slow forgetting toward 1.0 keeps the desk adaptive to regime change.
        for name, w in self.weights.items():
            w = w ** 0.998
            self.weights[name] = float(np.clip(w, self.cfg.min_weight, self.cfg.max_weight))

    # -- decision ---------------------------------------------------------
    def evaluate(self, symbol: str, bar: int, row: pd.Series) -> tuple[float, float, str, list[Signal]]:
        """Return (consensus in [-1,1], agreement in [0,1], regime, signals)."""
        self._learn(symbol, bar, row)
        regime = self.regime_agent.classify(row)
        signals = [a.analyze(row) for a in self.analysts]
        self._pending[symbol].append((bar, row.session, row.close, row.rv, {s.agent: s.score for s in signals}))

        priors = REGIME_PRIORS[regime]
        num = den = agree_pos = agree_neg = 0.0
        for s in signals:
            w = self.weights[s.agent] * priors.get(s.agent, 1.0)
            num += w * s.score
            den += w
            if s.score > 0:
                agree_pos += w * s.score
            elif s.score < 0:
                agree_neg += -w * s.score
        consensus = num / den if den else 0.0
        total = agree_pos + agree_neg
        agreement = (max(agree_pos, agree_neg) / total) if total else 0.0
        self.last[symbol] = {
            "time": row.name, "regime": regime, "consensus": float(consensus), "agreement": float(agreement),
            "close": float(row.close),
            "signals": {s.agent: (s.direction, s.confidence, s.rationale) for s in signals},
        }
        return float(consensus), float(agreement), regime, signals

    def propose(self, symbol: str, bar: int, row: pd.Series) -> tuple[TradeProposal | None, float]:
        consensus, agreement, regime, signals = self.evaluate(symbol, bar, row)
        c = self.cfg
        if abs(consensus) < c.entry_threshold or agreement < c.min_agreement:
            return None, consensus
        if not row.atr or math.isnan(row.atr) or row.atr <= 0:
            return None, consensus
        d = 1 if consensus > 0 else -1
        dist = c.stop_atr * row.atr
        swing = getattr(row, "swing30", float("nan"))
        if c.stop_swing and swing == swing and swing > 0:
            dist = max(dist, c.stop_swing * swing)
        stop = row.close - d * dist
        target = row.close + d * dist * c.target_atr / c.stop_atr  # keep the same reward:risk
        conviction = float(min(1.0, abs(consensus) * agreement / 0.6))
        return TradeProposal(symbol, d, conviction, float(row.close), float(stop), float(target), regime, signals), consensus

    def skill_report(self) -> dict[str, dict[str, float]]:
        out = {}
        for name, w in self.weights.items():
            g = self.grades.get(name, [])
            out[name] = {
                "weight": round(w, 3),
                "graded_signals": len(g),
                "avg_edge": round(float(np.mean(g)), 4) if g else 0.0,
            }
        return out
