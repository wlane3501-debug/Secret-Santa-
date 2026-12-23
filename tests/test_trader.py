from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ai_trader import Desk, TraderConfig, run_backtest
from ai_trader.agents.base import Signal, TradeProposal
from ai_trader.agents.llm_reviewer import ClaudeReviewer
from ai_trader.agents.monitor import PerformanceMonitor
from ai_trader.agents.risk import RiskManager
from ai_trader.agents.strategist import Strategist
from ai_trader.config import LLMConfig, MonitorConfig
from ai_trader.data import synthetic_market
from ai_trader.features import compute_features
from ai_trader.portfolio import Portfolio


@pytest.fixture(scope="module")
def market():
    return {"A": synthetic_market(days=25, seed=1), "B": synthetic_market(days=25, seed=2, start_price=60)}


def live_cfg():
    """Monitor off, so every approved trade uses real capital (exercises the live book)."""
    c = TraderConfig()
    c.monitor.enabled = False
    return c


# --- causality ---------------------------------------------------------------

def test_features_do_not_look_ahead():
    df = synthetic_market(days=6, seed=3)
    full = compute_features(df)
    for i in [10, 77, 78, 150, 300, len(df) - 1]:
        part = compute_features(df.iloc[: i + 1])
        cols = [c for c in full.columns if c != "bars_in_day"]  # session length is a known schedule
        pd.testing.assert_series_equal(full[cols].iloc[i], part[cols].iloc[i], check_names=False)


def test_decisions_unchanged_when_future_is_rewritten():
    df = synthetic_market(days=12, seed=4)
    cut = df.index[len(df) // 2]
    alt = df.copy()
    rng = np.random.default_rng(99)
    future = alt.index > cut
    alt.loc[future, ["open", "high", "low", "close"]] *= rng.uniform(0.9, 1.1, (future.sum(), 1))
    alt["high"] = alt[["open", "high", "close"]].max(axis=1)
    alt["low"] = alt[["open", "low", "close"]].min(axis=1)
    a = run_backtest({"X": df}, live_cfg()).journal
    b = run_backtest({"X": alt}, live_cfg()).journal
    before = lambda j: [e for e in j if pd.Timestamp(e["time"]) <= cut]
    assert before(a) == before(b)
    assert len(before(a)) > 0


# --- risk & accounting --------------------------------------------------------

def test_accounting_reconciles(market):
    r = run_backtest(market, live_cfg())
    assert len(r.trades) > 0
    start = r.metrics["start_equity"]
    assert r.metrics["end_equity"] == pytest.approx(start + r.trades.net_pnl.sum(), abs=0.05)


def test_always_flat_overnight(market):
    r = run_backtest(market, live_cfg())
    t = r.trades
    assert (pd.to_datetime(t.entry_time).dt.normalize() == pd.to_datetime(t.exit_time).dt.normalize()).all()


def test_loss_per_trade_is_bounded(market):
    cfg = live_cfg()
    r = run_backtest(market, cfg)
    stop_exits = r.trades[r.trades.exit_reason == "stop"]
    worst = -stop_exits.net_pnl.min() / cfg.risk.starting_equity
    # One trade's stop-out should cost about risk_per_trade (plus slippage/commission).
    assert worst < cfg.risk.risk_per_trade * 1.6


def test_kill_switch_stops_trading(market):
    cfg = live_cfg()
    cfg.risk.max_drawdown = 0.002
    cfg.risk.daily_loss_limit = 1.0
    r = run_backtest(market, cfg)
    assert r.metrics["kill_switch"] != "not triggered"
    kill = next(e for e in r.journal if "kill switch" in str(e.get("reason", "")))
    later = [e for e in r.journal if e["event"] == "ENTRY" and e["time"] > kill["time"]]
    assert later == []


def _row(**kw):
    base = dict(bar_of_day=20, bars_in_day=78, vol_ratio=1.0, close=100.0, atr=0.5)
    base.update(kw)
    return pd.Series(base, name=pd.Timestamp("2026-01-05 11:10"))


def _proposal(d=1, conviction=1.0, stop_dist=0.75):
    return TradeProposal("A", d, conviction, 100.0, 100 - d * stop_dist, 100 + d * 2 * stop_dist, "trending", [])


def test_risk_sizing_and_limits():
    cfg = TraderConfig()
    rm = RiskManager(cfg.risk, cfg.strategy, cfg.costs)
    pf = Portfolio(100_000)
    d = rm.review(_proposal(), _row(), pf)
    assert d.approved
    assert d.order.qty * 0.75 <= 100_000 * cfg.risk.risk_per_trade + 1e-6
    assert not rm.review(_proposal(), _row(bar_of_day=2), pf).approved  # opening range forming
    assert not rm.review(_proposal(), _row(bar_of_day=75), pf).approved  # too late in the day
    assert not rm.review(_proposal(stop_dist=0.0), _row(), pf).approved
    rm.halted_for_day = True
    assert rm.review(_proposal(), _row(), pf).reason == "daily loss limit hit"


def test_cost_hurdle_rejects_tiny_edges():
    cfg = TraderConfig()
    rm = RiskManager(cfg.risk, cfg.strategy, cfg.costs)
    d = rm.review(_proposal(stop_dist=0.01), _row(), Portfolio(100_000))
    assert not d.approved and d.reason in ("edge does not clear costs", "size rounds to zero")


# --- learning & supervision ---------------------------------------------------

class Oracle:
    """Cheating analyst for tests: knows the next 6 bars. Should earn weight."""

    name = "oracle"

    def __init__(self, closes):
        self.closes = closes

    def analyze(self, r):
        i = self.closes.index.get_loc(r.name)
        fut = self.closes.iloc[min(i + 6, len(self.closes) - 1)]
        return Signal(self.name, float(np.sign(fut - r.close)), 1.0)


class Contrarian(Oracle):
    name = "contrarian"

    def analyze(self, r):
        s = super().analyze(r)
        return Signal(self.name, -s.direction, 1.0)


def test_strategist_learns_who_is_right():
    f = compute_features(synthetic_market(days=5, seed=5))
    st = Strategist([Oracle(f.close), Contrarian(f.close)], TraderConfig().strategy)
    for i, (ts, row) in enumerate(f.iterrows()):
        st.evaluate("X", i, row)
    assert st.weights["oracle"] > 2.0 > 0.5 > st.weights["contrarian"]


def test_monitor_requires_evidence_and_pauses_on_losses():
    m = PerformanceMonitor(MonitorConfig(window=40, min_trades=20, resume_t=1.5, pause_t=0.0))
    assert not m.live
    rng = np.random.default_rng(0)
    for _ in range(40):
        m.record(0.4 + rng.normal(0, 1), "t")
    assert m.live
    for _ in range(40):
        m.record(-0.4 + rng.normal(0, 1), "t")
    assert not m.live


def test_monitor_protects_capital_on_random_walk():
    idx = synthetic_market(days=60, seed=0).index
    rng = np.random.default_rng(7)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.0012, len(idx))))
    o = np.r_[100, c[:-1]]
    df = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.0004, "low": np.minimum(o, c) * 0.9996,
                       "close": c, "volume": 50_000.0}, index=idx)
    with_monitor = run_backtest({"RW": df}).metrics
    without = run_backtest({"RW": df}, live_cfg()).metrics
    assert with_monitor["total_costs"] < 0.5 * without["total_costs"]
    # On pure noise any one run's profit or loss is luck (the monitor can go live on a lucky
    # streak), so only check that it doesn't do much worse than trading without it.
    assert with_monitor["total_return_pct"] > without["total_return_pct"] - 1.0


# --- Claude reviewer (fake client: no network, no spend) ----------------------

class FakeClient:
    def __init__(self, payload: str, stop_reason="end_turn"):
        self.calls = []
        self.payload, self.stop_reason = payload, stop_reason
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="text", text=self.payload)],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
        )


def _review_row():
    return pd.Series(dict(bar_of_day=20, bars_in_day=78, rsi=60, adx=30, vwap_dev=0.5, vol_ratio=1.0,
                          rel_volume=1.2), name=pd.Timestamp("2026-01-05 11:10"))


def test_reviewer_can_only_shrink_and_tracks_cost():
    pytest.importorskip("anthropic")
    fc = FakeClient('{"decision": "approve", "size_multiplier": 3.0, "reasoning": "fine"}')
    rv = ClaudeReviewer(LLMConfig(enabled=True), client=fc)
    out = rv.review(_proposal(), _review_row(), {})
    assert out.approved and out.size_multiplier == 1.0  # capped: can never enlarge a trade
    assert out.cost_usd == pytest.approx((1000 * 4 + 500 * 20) / 1e6)
    assert fc.calls[0]["model"] == "claude-opus-5-5"


def test_reviewer_fails_closed_and_respects_budget():
    pytest.importorskip("anthropic")
    rv = ClaudeReviewer(LLMConfig(enabled=True), client=FakeClient("", stop_reason="refusal"))
    assert not rv.review(_proposal(), _review_row(), {}).approved
    rv = ClaudeReviewer(LLMConfig(enabled=True, budget_usd=0.01), client=FakeClient("not json"))
    assert not rv.review(_proposal(), _review_row(), {}).approved
    rv.spent = 0.02
    assert not rv.wants(_proposal())  # budget exhausted: desk continues on rules alone


def test_desk_skips_llm_while_in_shadow_mode(market):
    cfg = TraderConfig()
    cfg.zero_cost = False
    cfg.llm.enabled = True
    cfg.llm.min_conviction = 0.0
    fc = FakeClient('{"decision": "approve", "size_multiplier": 1.0, "reasoning": "ok"}')
    desk = Desk(cfg, reviewer=ClaudeReviewer(cfg.llm, client=fc))
    desk.monitor.cfg.resume_t = 1e9  # never goes live
    run_backtest(market, cfg, desk=desk)
    assert fc.calls == []


def test_zero_cost_mode_refuses_paid_llm():
    cfg = TraderConfig()
    cfg.llm.enabled = True
    with pytest.raises(ValueError, match="Zero-cost"):
        Desk(cfg)
