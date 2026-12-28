"""Proving Ground, small cash accounts, Consumer Pulse, Housing Watch and the new API routes."""

import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from ai_trader.backtest import run_backtest
from ai_trader.data import synthetic_market
from ai_trader.lab.methods import AMOUNTS, BY_ID, METHODS, account_config, build
from ai_trader.lab.tournament import Tournament, run_one
from ai_trader.orchestrator import Desk


# ---------------------------------------------------------------- small cash accounts
def test_test_amounts_are_cash_accounts_with_fractional_shares():
    assert AMOUNTS == [100, 250, 500, 750, 1000]
    for a in AMOUNTS:
        cfg = account_config(a)
        assert cfg.risk.cash_account and cfg.risk.fractional
        assert cfg.costs.commission_per_share == 0 or getattr(cfg.costs, "commission_per_share", 0) == 0


def test_every_method_builds():
    ids = {m.id for m in METHODS}
    assert {"buy_hold", "cash", "team"} <= ids and len(ids) == len(METHODS)
    for m in METHODS:
        if not m.baseline:
            cfg, analysts = build(m, 100)
            assert analysts


def test_cash_account_never_shorts_and_uses_fractional_shares():
    m = BY_ID["team"]
    cfg, analysts = build(m, 100)
    data = {"BEAR": synthetic_market(days=12, seed=5, drift_bias=-0.0006)}
    desk = Desk(cfg, analysts=analysts)
    run_backtest(data, cfg, desk)
    entries = [j for j in desk.journal if j["event"] in ("ENTRY", "SHADOW ENTRY")]
    assert all(j["qty"] > 0 for j in entries)
    shorts = desk.risk.rejections.get("cash account: no shorting", 0)
    assert shorts > 0 or not entries  # a falling market produces sell ideas, which must be refused
    if entries:
        assert any(abs(j["qty"] - round(j["qty"])) > 1e-9 for j in entries)  # $100 buys slices


def test_cash_account_only_spends_settled_cash():
    cfg, analysts = build(BY_ID["aggressive"], 100)
    desk = Desk(cfg, analysts=analysts)
    run_backtest({"UP": synthetic_market(days=8, seed=2, trend_strength=3)}, cfg, desk)
    assert desk.risk.bought_today <= desk.risk.settled_cash * (1 + 1e-6) + 1e-6


# ---------------------------------------------------------------- tournament
def test_run_one_baselines_and_method():
    cash = run_one("cash", 250, "bull", 1, days=5)
    assert cash["ret"] == 0 and cash["end"] == 250
    bh = run_one("buy_hold", 250, "bull", 1, days=5)
    assert len(bh["curve"]) == 5 and bh["end"] > 0
    team = run_one("team", 250, "bull", 1, days=5)
    assert math.isfinite(team["ret"]) and team["end"] > 0


def test_tournament_smoke():
    t = Tournament(amounts=[100], workers=1)
    t.start(days=4)
    t._thread.join(timeout=300) if getattr(t, "_thread", None) else None
    st = t.get()
    for _ in range(600):
        if st["status"] in ("done", "error"):
            break
        import time
        time.sleep(0.5)
        st = t.get()
    assert st["status"] == "done", st.get("error")
    res = st["result"]["amounts"]["100"]
    assert res["champion"]["method"] not in ("buy_hold", "cash")
    final = res["rounds"][-1]
    assert any(r["benchmark"] for r in final["rows"])  # benchmarks are never cut


# ---------------------------------------------------------------- forward 90-day test
def test_forward_tournament_saves_and_resumes(tmp_path):
    from ai_trader.lab.forward import ForwardTournament

    df = synthetic_market(days=3, seed=4, start_price=50.0)
    days = sorted({d.date() for d in df.index.normalize()})
    path = tmp_path / "fwd.pkl"
    ft = ForwardTournament("test", ["SYN0"], start=days[0], days=90, amounts=[100], path=path)
    ft.process_day(days[0], {"SYN0": df})
    ft.save()
    again = ForwardTournament.load_or_new(path, source="test", symbols=["SYN0"], start=days[0], amounts=[100])
    assert again.processed == [str(days[0])]
    again.process_day(days[0], {"SYN0": df})  # the same day twice is ignored
    again.process_day(days[1], {"SYN0": df})
    snap = again.snapshot()
    assert snap["sessions"] == 2 and snap["amounts"]["100"]["rows"]


# ---------------------------------------------------------------- intel (offline)
class _Offline:
    """A Sources stand-in whose every fetch fails, as on a machine with no internet."""
    offline = True
    has_fred = False
    errors: dict = {}

    def daily(self, *a, **k):
        from ai_trader.sources import SourceError
        raise SourceError("offline")

    pageviews = fred = daily


def test_housing_watch_falls_back_to_sample():
    from ai_trader.housing import housing_watch

    h = housing_watch(_Offline())
    assert h["sample"] is True and 0 <= h["index"] <= 100
    assert h["level"] in {"Calm", "Watch", "Warning", "Crash risk"}
    assert h["history"] and h["drivers"] and h["playbook"]
    assert "inverse_etf" in h["replay"]


def test_housing_index_is_causal():
    from ai_trader.housing import causal_pct

    s = pd.Series(np.random.default_rng(0).normal(size=400).cumsum(), index=pd.bdate_range("2020-01-01", periods=400))
    full = causal_pct(s)
    cut = causal_pct(s.iloc[:300])
    pd.testing.assert_series_equal(full.iloc[:300], cut, check_names=False)  # the future never changes the past


def test_consumer_pulse_offline_is_honest():
    from ai_trader.consumer import consumer_pulse, gemini_prompt

    c = consumer_pulse(_Offline())
    assert c["offline"] is True and c["themes"] == [] and c["headline"]
    assert "shopp" in gemini_prompt(c).lower() or "spend" in gemini_prompt(c).lower()


# ---------------------------------------------------------------- API routes
pytest.importorskip("starlette")
pytest.importorskip("httpx")


def test_new_routes_need_token_and_answer():
    from starlette.testclient import TestClient

    from ai_trader.app.runner import DeskRunner, clean
    from ai_trader.app.server import create_app

    r = DeskRunner("demo", symbols=["SYN0"])
    c = TestClient(create_app(r, "tk"))
    for path in ("/api/bars?symbol=SYN0", "/api/lab", "/api/forward", "/api/intel"):
        assert c.get(path).status_code == 401
    h = {"Authorization": "Bearer tk"}
    assert c.get("/api/lab", headers=h).json()["status"] == "idle"
    assert c.get("/api/forward", headers=h).json()["status"] == "waiting"
    from ai_trader.features import compute_features
    for ts, row in compute_features(synthetic_market(days=2, seed=3)).iterrows():
        with r.lock:
            r.desk.on_bar("SYN0", row)
    b = c.get("/api/bars?symbol=SYN0&n=5000", headers=h).json()
    assert 20 <= len(b["bars"]) <= 400 and "markers" in b
    assert "error" in c.get("/api/bars?symbol=NOPE", headers=h).json()
    assert clean({"a": np.float64(1.5), "b": float("nan"), "c": [np.int64(2)]}) == {"a": 1.5, "b": None, "c": [2]}
    assert date  # imported for the forward test


def test_two_vs_five_position_test_runs_both_on_the_same_days(tmp_path):
    from ai_trader.config import stock_config
    from ai_trader.lab.positions import PositionTest

    df = synthetic_market(days=4, seed=7, start_price=50.0)
    days = sorted({d.date() for d in df.index.normalize()})
    path = tmp_path / "pos.pkl"
    pt = PositionTest(stock_config(), ["SYN0"], start=days[0], path=path)
    assert pt.desks["2"].cfg.risk.max_open_positions == 2 and pt.desks["5"].cfg.risk.max_open_positions == 5
    assert pt.sizes["5"] == 0.10 and pt.sizes["2"] > pt.sizes["5"]
    pt.process_day(days[0], {"SYN0": df})
    again = PositionTest.load_or_new(path, stock_config(), ["SYN0"], days[0])
    again.process_day(days[0], {"SYN0": df})  # the same day twice is ignored
    again.process_day(days[1], {"SYN0": df})
    snap = again.snapshot()
    assert snap["days"] == 2 and {r["positions"] for r in snap["rows"]} == {2, 5}
    assert all(len(r["curve"]) == 2 for r in snap["rows"]) and "Too early" in snap["note"]
