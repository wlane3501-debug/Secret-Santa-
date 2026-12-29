"""Tier 4: the desk supervisor.

Runs the chain of command on every bar:

    RegimeAnalyst + 5 specialist analysts   (tier 1: observe)
        -> Strategist                       (tier 2: fuse + learn)
        -> RiskManager                      (tier 3: size + veto)
        -> ClaudeReviewer (optional)        (tier 3b: judgment veto)
        -> PerformanceMonitor               (tier 4: live capital or shadow/paper?)
        -> Execution                        (tier 4: fills, stops, exits)

Timing is strictly causal: decisions are made on a bar's close and filled at
the NEXT bar's open, with slippage. Stops and targets are checked against each
later bar's high/low; when both could have been hit in one bar, the stop is
assumed to have hit first. Every position is flat by the session close.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass

import pandas as pd

from .agents.analysts import default_analysts
from .agents.base import Order
from .agents.llm_reviewer import ClaudeReviewer
from .agents.monitor import PerformanceMonitor
from .agents.risk import RiskManager, commission, round_qty
from .agents.strategist import Strategist
from .config import TraderConfig
from .portfolio import Portfolio, Position

log = logging.getLogger(__name__)


def _f(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


@dataclass
class PendingExit:
    symbol: str
    reason: str


class Desk:
    def __init__(self, cfg: TraderConfig | None = None, reviewer: ClaudeReviewer | None = None,
                 analysts: list | None = None):
        self.cfg = cfg or TraderConfig()
        if self.cfg.zero_cost and self.cfg.llm.enabled:
            raise ValueError("Zero-cost mode is on: the Claude reviewer bills per call. "
                             "Set TraderConfig.zero_cost = False (CLI: --allow-paid) to use it.")
        self.portfolio = Portfolio(self.cfg.risk.starting_equity)
        self.strategist = Strategist(analysts or default_analysts(), self.cfg.strategy)
        self.risk = RiskManager(self.cfg.risk, self.cfg.strategy, self.cfg.costs)
        self.reviewer = reviewer or ClaudeReviewer(self.cfg.llm)
        self.monitor = PerformanceMonitor(self.cfg.monitor)
        self.pending_entries: dict[str, Order] = {}
        self.pending_exits: dict[str, PendingExit] = {}
        self.equity_curve: list[tuple[pd.Timestamp, float]] = []
        self.journal: list[dict] = []
        self._bar_index: dict[str, int] = {}
        # Recent bars with the indicators the desk saw, for candlestick charts.
        self.bar_log: dict[str, deque] = {}
        self._day = None
        # Operator controls (e.g. from the phone app). They can only reduce risk.
        self.paused = False  # no new entries; open positions are still managed
        self.closing = False  # set by the live session near the real close: no new entries until tomorrow
        self.force_paper = False  # new entries go to the shadow book regardless of the monitor
        # Extra checks before a new trade (market weather, price sanity): each returns None, or
        # {"block": True, "why": ...} to skip the trade, or {"size": 0.5, "why": ...} to shrink it.
        self.gates: list = []
        self.watchers: list = []  # called with (symbol, row) on every bar, before any decision
        self._last_block: dict = {}

    @property
    def trading_live(self) -> bool:
        """New entries use real capital only if the monitor allows AND the operator hasn't forced paper."""
        return self.monitor.live and not self.force_paper

    # -- fills ------------------------------------------------------------
    def _slip(self, price: float, side: int) -> float:
        return price * (1 + side * self.cfg.costs.slippage_bps / 1e4)

    def _fill_entry(self, o: Order, row: pd.Series) -> None:
        side = 1 if o.qty > 0 else -1
        px = self._slip(row.open, side)
        shift = px - o.proposal.entry_ref  # keep the planned stop/target distances
        stop, target = o.stop + shift, o.target + shift
        comm = commission(o.qty, self.cfg.costs)
        agents = {s.agent: round(s.score, 3) for s in o.proposal.signals} if o.proposal else {}
        shadow = not self.trading_live
        pos = Position(o.symbol, o.qty, px, stop, target, abs(px - stop), row.name, comm, px, agents, shadow)
        self.portfolio.open(pos, px, comm, abs(px - row.open) * abs(o.qty))
        self._log(row.name, o.symbol, "SHADOW ENTRY" if shadow else "ENTRY", qty=o.qty, price=round(px, 4), stop=round(stop, 4),
                  target=round(target, 4), why=o.reason)

    def _exit(self, symbol: str, raw_px: float, row: pd.Series, reason: str, slip: bool = True) -> None:
        p = self.portfolio.get(symbol)
        side = -p.direction
        px = self._slip(raw_px, side) if slip else raw_px
        comm = commission(p.qty, self.cfg.costs)
        t = self.portfolio.close(symbol, px, comm, abs(px - raw_px) * abs(p.qty), row.name, reason)
        self.risk.on_trade_closed(t.net_pnl, symbol, p.direction)
        self.monitor.record(t.r_multiple, row.name)
        self._log(row.name, symbol, "SHADOW EXIT" if t.shadow else "EXIT", price=round(px, 4), reason=reason,
                  net_pnl=round(t.net_pnl, 2), r=round(t.r_multiple, 2))

    def _manage(self, symbol: str, row: pd.Series) -> None:
        p = self.portfolio.get(symbol)
        if p is None:
            return
        d = p.direction
        # Gap through the stop or target at the open.
        if (d > 0 and row.open <= p.stop) or (d < 0 and row.open >= p.stop):
            return self._exit(symbol, row.open, row, "stop (gap)")
        if (d > 0 and row.open >= p.target) or (d < 0 and row.open <= p.target):
            return self._exit(symbol, row.open, row, "target (gap)")
        hit_stop = row.low <= p.stop if d > 0 else row.high >= p.stop
        hit_target = row.high > p.target if d > 0 else row.low < p.target
        if hit_stop:  # conservative: stop wins ties
            return self._exit(symbol, p.stop, row, "stop")
        if hit_target:
            return self._exit(symbol, p.target, row, "target", slip=False)  # resting limit order
        # Trail the stop using this bar's extremes (applies from the next bar).
        p.best_price = max(p.best_price, row.high) if d > 0 else min(p.best_price, row.low)
        s = self.cfg.strategy
        if (p.best_price - p.entry_price) * d >= s.breakeven_at_r * p.initial_risk:
            trail_dist = s.trail_atr * row.atr
            if s.stop_swing:  # a stop sized to the 30-minute swing gets a trail of the same scale
                trail_dist = max(trail_dist, p.initial_risk * s.trail_atr / s.stop_atr)
            trail = p.best_price - d * trail_dist
            new_stop = max(p.stop, p.entry_price, trail) if d > 0 else min(p.stop, p.entry_price, trail)
            p.stop = new_stop

    # -- main loop --------------------------------------------------------
    def on_bar(self, symbol: str, row: pd.Series) -> None:
        """Process one closed bar for one symbol (call in timestamp order)."""
        day = row.session
        if day != self._day:
            self._day = day
            self.risk.on_new_day(day, self.portfolio.equity())
        bar = self._bar_index.get(symbol, -1) + 1
        self._bar_index[symbol] = bar
        for w in self.watchers:
            try:
                w(symbol, row)
            except Exception as e:
                log.debug("watcher failed: %s", e)
        self.bar_log.setdefault(symbol, deque(maxlen=400)).append(
            (row.name, *(_f(row.get(k)) for k in ("open", "high", "low", "close", "volume", "vwap", "ema_fast",
                                                    "ema_slow"))))

        # 1. Orders decided last bar fill at this bar's open.
        if symbol in self.pending_exits:
            ex = self.pending_exits.pop(symbol)
            if self.portfolio.get(symbol) is not None:
                self._exit(symbol, row.open, row, ex.reason)
        if symbol in self.pending_entries:
            o = self.pending_entries.pop(symbol)
            if self.risk.can_trade and self.portfolio.get(symbol) is None:
                self._fill_entry(o, row)

        # 2. Manage open risk through the bar, then mark to market.
        self._manage(symbol, row)
        self.portfolio.marks[symbol] = row.close
        last_bar = int(row.bar_of_day) >= int(row.bars_in_day) - 1

        # 3. Agents deliberate on the close (strategist learns every bar).
        proposal, consensus = self.strategist.propose(symbol, bar, row)

        p = self.portfolio.get(symbol)
        if p is not None:
            if last_bar:
                self._exit(symbol, row.close, row, "end of day flat")
            elif -p.direction * consensus >= self.cfg.strategy.exit_threshold:
                self.pending_exits[symbol] = PendingExit(symbol, "consensus reversed")
        elif proposal is not None and not last_bar:
            self._consider(proposal, row)

        self.risk.on_mark(self.portfolio.equity())
        if self.risk.killed and not getattr(self, "_kill_logged", False):
            self._kill_logged = True
            self._log(row.name, symbol, "KILL SWITCH", reason=f"kill switch: {self.risk.kill_reason}")
        if self.risk.killed and self.portfolio.all_positions():
            for s in list(self.portfolio.all_positions()):
                self._exit(s, self.portfolio.marks[s], row, f"kill switch: {self.risk.kill_reason}")
            self.pending_entries.clear()

    def _consider(self, proposal, row: pd.Series) -> None:
        if self.paused or self.closing:
            return
        size = 1.0
        for gate in self.gates:
            try:
                g = gate(proposal, row)
            except Exception as e:  # a broken check must never stop the desk
                log.warning("gate failed: %s", e)
                continue
            if not g:
                continue
            if g.get("block"):
                key = g["why"].split(":")[0]
                self.risk.rejections[key] = self.risk.rejections.get(key, 0) + 1
                if self._last_block.get(proposal.symbol) != (row.session, key):
                    self._last_block[proposal.symbol] = (row.session, key)
                    self._log(row.name, proposal.symbol, "SKIPPED", why=g["why"])
                return
            size = min(size, float(g.get("size", 1.0)))
        decision = self.risk.review(proposal, row, self.portfolio, size_multiplier=size, pending=self.pending_entries)
        if not decision.approved:
            return
        order = decision.order
        # Never pay for an LLM opinion on a paper (shadow) trade.
        if self.trading_live and self.reviewer.wants(proposal):
            today = {"trades_closed_today": sum(1 for t in self.portfolio.trades if t.exit_time.normalize() == row.session),
                     "equity": round(self.portfolio.equity(), 2), "loss_streak": self.risk.loss_streak}
            rv = self.reviewer.review(proposal, row, today)
            self.portfolio.llm_spend += rv.cost_usd
            if not rv.approved:
                self.risk.trades_today[proposal.symbol] -= 1
                self._log(row.name, proposal.symbol, "VETO", why=rv.reasoning)
                return
            if rv.size_multiplier < 1.0:
                order.qty = round_qty(order.qty * rv.size_multiplier, self.cfg.risk.fractional)
                if order.qty == 0:
                    return
            order.reason += f" | CRO: {rv.reasoning}"
        self.pending_entries[order.symbol] = order

    def close_all(self, ts: pd.Timestamp, reason: str) -> int:
        """Close every position (live and shadow) at its last mark and cancel pending orders,
        without pausing: used by the closing-bell guard."""
        self.pending_entries.clear()
        self.pending_exits.clear()
        positions = list(self.portfolio.all_positions())
        row = pd.Series(dtype=float, name=ts)
        for s in positions:
            self._exit(s, self.portfolio.marks.get(s, self.portfolio.get(s).entry_price), row, reason)
        return len(positions)

    def flatten_all(self, ts: pd.Timestamp, reason: str = "operator flatten") -> int:
        """Close every position at its last mark, cancel pending orders, and pause new entries."""
        self.pending_entries.clear()
        self.pending_exits.clear()
        self.paused = True
        positions = list(self.portfolio.all_positions())
        row = pd.Series(dtype=float, name=ts)
        for s in positions:
            self._exit(s, self.portfolio.marks[s], row, reason)
        self._log(ts, "*", "OPERATOR", action="flatten", closed=len(positions))
        return len(positions)

    def mark_equity(self, ts: pd.Timestamp) -> None:
        self.equity_curve.append((ts, self.portfolio.equity()))

    def _log(self, ts, symbol, event, **kw) -> None:
        entry = {"time": str(ts), "symbol": symbol, "event": event, **kw}
        self.journal.append(entry)
        log.info("%s", entry)
