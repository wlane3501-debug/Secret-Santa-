"""Runs the desk in a background thread and exposes thread-safe state + controls.

Modes:
* demo   - replays an endless simulated market at a watchable speed (no broker).
* alpaca - drives a LiveSession against an Alpaca paper (or, explicitly, live) account.
"""

from __future__ import annotations

import logging
import math
import threading
import time

import numpy as np
import pandas as pd

from ..backtest import run_backtest
from ..config import TraderConfig
from ..data import synthetic_market
from ..features import compute_features
from ..heroes import comms, hero_states, research_asks
from ..orchestrator import Desk
from ..research.gemini import GeminiResearcher

log = logging.getLogger(__name__)

CONTROL_ACTIONS = {"pause", "resume", "paper", "allow_live", "flatten"}


def _num(x, nd=2):
    """JSON-safe rounding (NaN/inf -> None, numpy -> python)."""
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if math.isfinite(x) else None


def downsample(points: list, n: int = 400) -> list:
    if len(points) <= n:
        return points
    step = len(points) / n
    out = [points[int(i * step)] for i in range(n)]
    out[-1] = points[-1]
    return out


class DeskRunner:
    def __init__(self, mode: str = "demo", symbols: list[str] | None = None, cfg: TraderConfig | None = None,
                 speed: float = 8.0, trend_strength: float = 2.5, live: bool = False):
        self.mode = mode
        self.cfg = cfg or TraderConfig()
        self.speed = speed  # demo: timestamps per second
        self.trend_strength = trend_strength
        self.lock = threading.RLock()
        self.clock: pd.Timestamp | None = None
        self.error: str | None = None
        self.session = None
        self._stop = threading.Event()
        if mode == "alpaca":
            from ..live import LiveSession

            self.session = LiveSession(symbols or ["SPY"], self.cfg, live=live)
            self.desk = self.session.desk
            self.account = "live" if live else "paper"
        else:
            self.desk = Desk(self.cfg)
            self.account = "demo"
        self.symbols = symbols or [f"SYN{i}" for i in range(3)]
        self.research = GeminiResearcher(self.cfg.research)
        if mode == "demo":
            self.research.status = ("standing by: research needs real tickers, the demo market is simulated"
                                    if self.research.available else "not connected (no GEMINI_API_KEY)")
        self._last_research = 0.0
        self._research_thread: threading.Thread | None = None
        self.thread = threading.Thread(target=self._run, daemon=True, name="desk")

    # -- lifecycle --------------------------------------------------------
    def start(self) -> "DeskRunner":
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        try:
            self._run_demo() if self.mode == "demo" else self._run_alpaca()
        except Exception as e:  # surface to the app instead of dying silently
            log.exception("desk thread crashed")
            self.error = f"{type(e).__name__}: {e}"

    def _run_alpaca(self) -> None:
        with self.lock:
            self.session.warm_start()
        while not self._stop.is_set():
            try:
                with self.lock:
                    if self.session.step():
                        self.clock = pd.Timestamp.now(tz="America/New_York").tz_localize(None)
                self.error = None
            except Exception as e:  # network blips shouldn't kill the desk
                log.warning("step failed: %s", e)
                self.error = f"{type(e).__name__}: {e}"
            if self.session.market_open:
                self._maybe_research()
            self._stop.wait(20 if self.session.market_open else 60)

    def _maybe_research(self) -> None:
        """Brief the heroes' second brain on a schedule, in its own thread (Gemini can be slow)."""
        due = time.time() - self._last_research >= self.cfg.research.refresh_minutes * 60
        busy = self._research_thread is not None and self._research_thread.is_alive()
        if not self.research.available or not due or busy:
            return
        self._last_research = time.time()
        with self.lock:
            ctx = {}
            for sym, last in self.desk.strategist.last.items():
                ctx[sym] = {"last_price": round(last["close"], 2), "regime": last["regime"],
                            "desk_consensus": round(last["consensus"], 2)}
        if not ctx:
            return

        def work():
            self.research.research(ctx, research_asks())
            with self.lock:
                self.desk.risk.research_flags = self.research.risk_flags()
                self.desk.risk.elevated_multiplier = self.cfg.research.elevated_size_multiplier
        self._research_thread = threading.Thread(target=work, daemon=True, name="research")
        self._research_thread.start()

    def _run_demo(self) -> None:
        start, chunk, history = pd.Timestamp("2026-01-05"), 0, {}
        prices = {s: 50 + 30 * i for i, s in enumerate(self.symbols)}
        while not self._stop.is_set():
            data = {}
            for i, s in enumerate(self.symbols):
                new = synthetic_market(days=10, seed=1000 * chunk + i, start=str(start.date()),
                                       start_price=prices[s], trend_strength=self.trend_strength)
                # Keep a few days of history so indicators are warm across chunks.
                data[s] = (pd.concat([history[s], new]) if s in history else new, new.index[0])
            feats = {s: compute_features(df, self.cfg.strategy.no_entry_first_bars) for s, (df, _) in data.items()}
            rows = {s: f[f.index >= data[s][1]].to_dict("index") for s, f in feats.items()}
            timeline = sorted(set().union(*(r.keys() for r in rows.values())))
            for ts in timeline:
                if self._stop.is_set():
                    return
                with self.lock:
                    for s in self.symbols:
                        r = rows[s].get(ts)
                        if r is not None:
                            self.desk.on_bar(s, pd.Series(r, name=ts))
                    self.desk.mark_equity(ts)
                    self.clock = ts
                time.sleep(1.0 / self.speed)
            for s, (df, _) in data.items():
                history[s] = df.iloc[-5 * self.cfg.bars_per_day:]
                prices[s] = float(df["close"].iloc[-1])
            start = pd.bdate_range(timeline[-1].normalize() + pd.Timedelta(days=1), periods=1)[0]
            chunk += 1

    # -- operator controls (risk-reducing only) ----------------------------
    def command(self, action: str) -> dict:
        if action not in CONTROL_ACTIONS:
            raise ValueError(f"unknown action {action!r}")
        with self.lock:
            d = self.desk
            ts = self.clock or pd.Timestamp.now()
            if action == "pause":
                d.paused = True
            elif action == "resume":
                d.paused = False
            elif action == "paper":
                d.force_paper = True
            elif action == "allow_live":
                d.force_paper = False  # the performance monitor still decides
            elif action == "flatten":
                d.flatten_all(ts)
            if action != "flatten":
                d._log(ts, "*", "OPERATOR", action=action)
            if self.session is not None:
                self.session.reconcile()
            return self.snapshot()

    # -- read model for the app ---------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            d = self.desk
            pf, risk, mon = d.portfolio, d.risk, d.monitor
            equity = pf.equity()
            start = d.cfg.risk.starting_equity
            curve = [(str(t), v) for t, v in d.equity_curve]
            peak = max([v for _, v in d.equity_curve] + [start])
            friction = pf.total_commission + pf.total_slippage + pf.llm_spend
            day = self.clock.normalize() if self.clock is not None else None
            today = [t for t in pf.trades if day is not None and t.exit_time.normalize() == day]

            positions = []
            for s, p in pf.all_positions().items():
                mark = pf.marks.get(s, p.entry_price)
                upnl = p.qty * (mark - p.entry_price)
                positions.append({
                    "symbol": s, "side": "long" if p.qty > 0 else "short", "qty": abs(p.qty),
                    "entry": _num(p.entry_price, 4), "mark": _num(mark, 4), "stop": _num(p.stop, 4),
                    "target": _num(p.target, 4), "upnl": _num(upnl),
                    "r": _num((mark - p.entry_price) * p.direction / p.initial_risk if p.initial_risk else 0),
                    "paper": p.shadow, "since": str(p.entry_time),
                })

            if d.force_paper:
                capital_reason = "You switched the desk to shadow mode"
            elif mon.live and mon.t_stat >= mon.cfg.resume_t:
                capital_reason = f"Edge confirmed (t = {mon.t_stat:.2f})"
            elif mon.live:
                capital_reason = (f"Edge still positive (t = {mon.t_stat:.2f}); "
                                  f"returns to paper at {mon.cfg.pause_t}")
            elif len(mon.window) < mon.cfg.min_trades:
                capital_reason = f"Proving itself on paper: {len(mon.window)} of {mon.cfg.min_trades} trades"
            else:
                capital_reason = f"Edge not proven (t = {mon.t_stat:.2f}, needs {mon.cfg.resume_t})"

            skill = d.strategist.skill_report()
            return {
                "mode": self.mode, "account": self.account, "clock": str(self.clock) if self.clock is not None else None,
                "error": self.error,
                "status": {
                    "capital": "live" if d.trading_live else "paper",
                    "capital_reason": capital_reason,
                    "paused": d.paused, "force_paper": d.force_paper,
                    "killed": risk.killed, "kill_reason": risk.kill_reason,
                    "halted_today": risk.halted_for_day,
                },
                "equity": _num(equity), "start_equity": _num(start),
                "day_pnl": _num(equity - risk.day_start_equity),
                "day_pnl_pct": _num(100 * (equity / risk.day_start_equity - 1), 3),
                "total_return_pct": _num(100 * (equity / start - 1), 3),
                "drawdown_pct": _num(100 * (1 - equity / peak), 3),
                "costs": _num(friction), "llm_spend": _num(pf.llm_spend, 4),
                "profit_per_cost": _num((equity - start - pf.llm_spend) / friction) if friction > 0 else None,
                "trades_total": len(pf.trades), "paper_trades_total": len(pf.shadow_trades),
                "trades_today": len(today), "wins_today": sum(1 for t in today if t.net_pnl > 0),
                "positions": positions,
                "monitor": {"t": _num(mon.t_stat), "expectancy_r": _num(mon.expectancy, 3),
                            "n": len(mon.window), "min_trades": mon.cfg.min_trades,
                            "resume_t": mon.cfg.resume_t, "pause_t": mon.cfg.pause_t,
                            "switches": mon.switches[-5:]},
                "analysts": [{"name": k, "weight": v["weight"], "edge": v["avg_edge"], "n": v["graded_signals"]}
                             for k, v in skill.items()],
                "weight_range": [d.cfg.strategy.min_weight, d.cfg.strategy.max_weight],
                "rejections": dict(sorted(risk.rejections.items(), key=lambda kv: -kv[1])[:6]),
                "reviewer": {"enabled": d.cfg.llm.enabled, "calls": d.reviewer.calls, "vetoes": d.reviewer.vetoes,
                             "spent": _num(d.reviewer.spent, 4), "budget": d.cfg.llm.budget_usd},
                "journal": list(reversed(d.journal[-60:])),
                "team": hero_states(d, self.research),
                "comms": comms(d),
                "zero_cost": d.cfg.zero_cost,
                "research": {
                    "available": self.research.available, "status": self.research.status,
                    "model": self.research.model or None, "calls": self.research.calls,
                    "used_today": self.research.budget.used_today(), "max_per_day": self.cfg.research.max_per_day,
                    "flags": d.risk.research_flags,
                    "notes": [{"symbol": n.symbol, "sentiment": n.sentiment, "risk_flag": n.risk_flag,
                               "summary": n.summary, "catalysts": n.catalysts, "grounded": n.grounded}
                              for n in self.research.notes.values()],
                },
                "equity_curve": downsample(curve),
            }


class BacktestJobs:
    """One backtest at a time, run in a thread so the phone UI stays responsive."""

    LIMITS = {"days": (5, 250), "symbols": (1, 5), "trend_strength": (0.0, 5.0), "seed": (0, 10_000)}

    def __init__(self):
        self.lock = threading.Lock()
        self.state: dict = {"status": "idle"}

    def start(self, params: dict) -> dict:
        p = {}
        for k, (lo, hi) in self.LIMITS.items():
            v = params.get(k, {"days": 60, "symbols": 3, "trend_strength": 1.0, "seed": 0}[k])
            v = type(lo)(v)
            if not lo <= v <= hi:
                raise ValueError(f"{k} must be between {lo} and {hi}")
            p[k] = v
        p["monitor"] = bool(params.get("monitor", True))
        with self.lock:
            if self.state["status"] == "running":
                raise RuntimeError("a backtest is already running")
            self.state = {"status": "running", "params": p}
        threading.Thread(target=self._run, args=(p,), daemon=True).start()
        return self.state

    def _run(self, p: dict) -> None:
        try:
            cfg = TraderConfig()
            cfg.monitor.enabled = p["monitor"]
            data = {f"SYN{i}": synthetic_market(days=p["days"], seed=p["seed"] + i, start_price=50 + 30 * i,
                                                trend_strength=p["trend_strength"]) for i in range(p["symbols"])}
            r = run_backtest(data, cfg)
            m = {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in r.metrics.items()}
            m = {k: (float(v) if isinstance(v, np.floating) else v) for k, v in m.items()}
            daily = r.equity.groupby(r.equity.index.normalize()).last()
            result = {"metrics": m, "equity_curve": downsample([(str(t), float(v)) for t, v in r.equity.items()]),
                      "daily": [(str(t.date()), float(v)) for t, v in daily.items()],
                      "agents": r.agent_skill}
            with self.lock:
                self.state = {"status": "done", "params": p, "result": result}
        except Exception as e:
            log.exception("backtest failed")
            with self.lock:
                self.state = {"status": "error", "params": p, "error": str(e)}

    def get(self) -> dict:
        with self.lock:
            return dict(self.state)
