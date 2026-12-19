"""The Proving Ground tournament: every method, every amount, 90 days at a time.

How it "learns the best ones" without fooling itself:

* Each round runs every surviving method over FRESH 90-day markets it has never
  seen (bull, bear, choppy and mixed backdrops, two stocks each).
* After round 1 and round 2, the bottom half of the methods is eliminated, per
  amount.
* The finalists then face a held-out final round that adds a crash. Only that
  round's numbers are reported as the result, because picking the best of many
  on the same data always flatters the winner.

90 calendar days is about 63 trading days. The markets are simulated: they test
the machinery and the relative behaviour of methods, not real-world profits.
"""

from __future__ import annotations

import logging
import math
import os
import statistics
import threading
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd

from ..backtest import run_backtest
from ..data import synthetic_market
from ..orchestrator import Desk
from .methods import AMOUNTS, BY_ID, METHODS, build

log = logging.getLogger(__name__)

TRADING_DAYS = 63  # ~90 calendar days
SCENARIOS = {
    "bull": dict(drift_bias=0.00002, trend_strength=1.2),
    "bear": dict(drift_bias=-0.00002, trend_strength=1.2),
    "choppy": dict(drift_bias=0.0, trend_strength=0.3),
    "mixed": dict(drift_bias=0.0, trend_strength=1.5),
    "crash": dict(drift_bias=-0.00006, trend_strength=1.5, vol_mult=1.8),
}
ROUNDS = [
    ("Round 1", ["bull", "bear", "choppy", "mixed"], 100),
    ("Round 2", ["bull", "bear", "choppy", "mixed"], 200),
    ("Final (held out)", ["bull", "bear", "choppy", "mixed", "crash"], 300),
]
SCENARIO_LABELS = {"bull": "Rising market", "bear": "Falling market", "choppy": "Sideways chop",
                   "mixed": "Mixed moods", "crash": "Crash"}


def scenario_data(kind: str, seed: int, days: int = TRADING_DAYS, symbols: int = 2) -> dict[str, pd.DataFrame]:
    kw = SCENARIOS[kind]
    return {f"SIM{i + 1}": synthetic_market(days=days, seed=seed * 10 + i, start_price=[38.0, 145.0, 72.0][i % 3],
                                            **kw) for i in range(symbols)}


def _daily(eq: pd.Series) -> list[float]:
    return [round(float(v), 4) for v in eq.groupby(eq.index.normalize()).last().values]


def run_one(method_id: str, amount: float, kind: str, seed: int, days: int = TRADING_DAYS) -> dict:
    """One method, one amount, one 90-day market. Top-level so worker processes can run it."""
    m = BY_ID[method_id]
    data = scenario_data(kind, seed, days)
    if m.baseline == "cash":
        n = len(next(iter(data.values())).index.normalize().unique())
        return {"ret": 0.0, "dd": 0.0, "trades": 0, "end": float(amount), "curve": [float(amount)] * n,
                "costs": 0.0, "win_rate": None}
    if m.baseline == "buy_hold":
        slip = 3 / 1e4
        legs = []
        for df in data.values():
            daily = df["close"].groupby(df.index.normalize()).last()
            legs.append(daily / (df["open"].iloc[0] * (1 + slip)))
        curve = (sum(legs) / len(legs)) * amount * (1 - slip)
        peak = curve.cummax()
        return {"ret": round(float(100 * (curve.iloc[-1] / amount - 1)), 3),
                "dd": round(100 * float((1 - curve / peak).max()), 3),
                "trades": len(legs), "end": round(float(curve.iloc[-1]), 2), "curve": [round(float(v), 4) for v in curve],
                "costs": round(2 * slip * amount, 4), "win_rate": None}
    cfg, analysts = build(m, amount)
    r = run_backtest(data, cfg, Desk(cfg, analysts=analysts))
    mm = r.metrics
    return {"ret": mm["total_return_pct"], "dd": mm["max_drawdown_pct"], "trades": mm["trades"],
            "end": mm["end_equity"], "curve": _daily(r.equity), "costs": mm["total_costs"],
            "win_rate": mm.get("win_rate_pct")}


def score(results: list[dict]) -> float:
    """Typical return, penalised by typical pain. Medians so one lucky market can't carry a method."""
    return statistics.median(r["ret"] for r in results) - 0.5 * statistics.mean(r["dd"] for r in results)


class Tournament:
    """Runs the whole tournament in the background and exposes progress for the app."""

    def __init__(self, amounts: list[float] | None = None, workers: int | None = None):
        self.amounts = amounts or AMOUNTS
        self.workers = workers if workers is not None else max(1, (os.cpu_count() or 2) - 2)
        self.lock = threading.Lock()
        self.state: dict = {"status": "idle"}

    def get(self) -> dict:
        with self.lock:
            return dict(self.state)

    def start(self, days: int = TRADING_DAYS) -> dict:
        with self.lock:
            if self.state.get("status") == "running":
                raise RuntimeError("the tournament is already running")
            self.state = {"status": "running", "round": ROUNDS[0][0], "done": 0, "total": self._total(),
                          "started": time.time()}
        threading.Thread(target=self._run, args=(days,), daemon=True, name="tournament").start()
        return self.get()

    def _total(self) -> int:
        n, b, total = len([m for m in METHODS if not m.baseline]), len([m for m in METHODS if m.baseline]), 0
        for _, kinds, _ in ROUNDS:
            total += (n + b) * len(kinds) * len(self.amounts)
            n = max(3, math.ceil(n / 2))
        return total

    def _execute(self, jobs: list[tuple]) -> dict[tuple, dict]:
        out: dict[tuple, dict] = {}

        def tick():
            with self.lock:
                self.state["done"] += 1

        if self.workers > 1:
            try:
                with ProcessPoolExecutor(max_workers=self.workers) as ex:
                    futs = {ex.submit(run_one, *j): j for j in jobs}
                    for f in as_completed(futs):
                        out[futs[f]] = f.result()
                        tick()
                return out
            except Exception as e:  # e.g. a sandbox without process support: fall back to one core
                log.warning("process pool unavailable (%s); running on one core", e)
                out.clear()
        for j in jobs:
            if j not in out:
                out[j] = run_one(*j)
                tick()
        return out

    def _run(self, days: int) -> None:
        try:
            result = {"amounts": {}, "rounds": [], "days": days, "methods": [
                {"id": m.id, "name": m.name, "hero": m.hero, "blurb": m.blurb, "baseline": bool(m.baseline)}
                for m in METHODS]}
            alive = {a: [m.id for m in METHODS] for a in self.amounts}
            history = {a: [] for a in self.amounts}
            final: dict = {}
            for ri, (rname, kinds, seed0) in enumerate(ROUNDS):
                with self.lock:
                    self.state["round"] = rname
                jobs = [(mid, a, k, seed0 + ki, days) for a in self.amounts for mid in alive[a]
                        for ki, k in enumerate(kinds)]
                res = self._execute(jobs)
                result["rounds"].append({"name": rname, "scenarios": [SCENARIO_LABELS[k] for k in kinds]})
                for a in self.amounts:
                    rows = []
                    for mid in alive[a]:
                        rs = [res[(mid, a, k, seed0 + ki, days)] for ki, k in enumerate(kinds)]
                        rows.append({"method": mid, "score": round(score(rs), 3),
                                     "median_ret": round(statistics.median(r["ret"] for r in rs), 3),
                                     "avg_dd": round(statistics.mean(r["dd"] for r in rs), 3),
                                     "trades": int(sum(r["trades"] for r in rs)),
                                     "per_scenario": {SCENARIO_LABELS[k]: r["ret"] for k, r in zip(kinds, rs)},
                                     "curves": {SCENARIO_LABELS[k]: r["curve"] for k, r in zip(kinds, rs)},
                                     "end": {SCENARIO_LABELS[k]: r["end"] for k, r in zip(kinds, rs)}})
                    rows.sort(key=lambda r: -r["score"])
                    last = ri == len(ROUNDS) - 1
                    # Benchmarks are never eliminated: every round must show what they did.
                    contenders = [r for r in rows if not BY_ID[r["method"]].baseline]
                    keep = len(contenders) if last else max(3, math.ceil(len(contenders) / 2))
                    kept = {r["method"] for r in contenders[:keep]}
                    for r in rows:
                        r["survived"] = r["method"] in kept or bool(BY_ID[r["method"]].baseline)
                        r["benchmark"] = bool(BY_ID[r["method"]].baseline)
                    history[a].append({"round": rname, "rows": [{k: v for k, v in r.items() if k != "curves"}
                                                                for r in rows]})
                    alive[a] = [r["method"] for r in rows if r["survived"]]
                    if last:
                        final[a] = rows
            for a in self.amounts:
                rows = final[a]
                desks = [r for r in rows if not BY_ID[r["method"]].baseline]
                champ = desks[0] if desks else rows[0]
                bench = {r["method"]: r for r in rows if BY_ID[r["method"]].baseline}
                bh, cash = bench.get("buy_hold"), bench.get("cash")
                result["amounts"][str(a)] = {
                    "amount": a,
                    "champion": {"method": champ["method"], "score": champ["score"],
                                 "median_ret": champ["median_ret"], "avg_dd": champ["avg_dd"],
                                 "per_scenario": champ["per_scenario"], "end": champ["end"],
                                 "median_end": round(float(np.median(list(champ["end"].values()))), 2),
                                 "curves": champ["curves"],
                                 "beat_buy_hold": bh is not None and champ["score"] > bh["score"],
                                 "beat_cash": cash is not None and champ["score"] > cash["score"]},
                    "benchmarks": {k: {"median_ret": v["median_ret"], "avg_dd": v["avg_dd"],
                                       "curves": v["curves"]} for k, v in bench.items()},
                    "rounds": history[a],
                }
            result["finished"] = time.time()
            with self.lock:
                self.state = {"status": "done", "result": result, "done": self.state["done"],
                              "total": self.state["total"], "elapsed": round(time.time() - self.state["started"], 1)}
        except Exception as e:
            log.exception("tournament failed")
            with self.lock:
                self.state = {"status": "error", "error": f"{type(e).__name__}: {e}"}
