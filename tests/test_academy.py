import numpy as np
import pandas as pd
import pytest

from ai_trader import academy as A


def random_market(n_sym=4, days=60, seed=0):
    rng = np.random.default_rng(seed)
    out = {}
    for s in range(n_sym):
        idx = pd.DatetimeIndex([d + pd.Timedelta(minutes=570 + 5 * b) for d in pd.bdate_range("2026-01-05", periods=days)
                                for b in range(78)])
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, len(idx))))
        o = np.r_[c[0], c[:-1]]
        out[f"R{s}"] = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.0007, "low": np.minimum(o, c) * 0.9993,
                                     "close": c, "volume": rng.integers(100, 1000, len(c)).astype(float)}, index=idx)
    return out


@pytest.fixture
def tmp_academy(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "ACADEMY_DIR", tmp_path)
    return tmp_path


def test_every_catalog_method_runs_and_trades_stay_inside_one_day():
    m = A.Market("stocks", random_market())
    for key in A.CATALOG:
        r, d = A.simulate(m, {"signals": [key], **A.DEFAULT_EXIT})
        assert np.isfinite(r).all()
    assert m.mid > m.first_day


def test_random_trades_on_a_random_market_average_zero_without_costs(monkeypatch):
    monkeypatch.setitem(A.COST_BPS, "stocks", 0.0)
    m = A.Market("stocks", random_market(8, 100, 1))
    rng = np.random.default_rng(2)
    m.F["rnd"] = rng.choice([-1, 0, 0, 0, 1], m.n)
    monkeypatch.setitem(A.CATALOG, "rnd", ("random", "", lambda mm, p: mm.F["rnd"].to_numpy().astype(np.int8), "x"))
    r, _ = A.simulate(m, {"signals": ["rnd"], "stop_atr": 1.5, "rr": 2.0, "hold": 24, "start": 0, "stop_before": 1})
    assert len(r) > 2000 and abs(r.mean()) < 4 * r.std() / np.sqrt(len(r))   # no built-in bias


def test_crypto_students_only_buy():
    m = A.Market("crypto", {k: v.tz_localize(None) for k, v in random_market(2, 30).items()})
    s = A.signal_for(m, {"signals": ["ema_cross"], "side": "both"})
    assert (s >= 0).all()


def test_master_scorer_needs_a_real_exam_record():
    good = {"trades": 120, "t": 2.6, "pf": 1.3, "avg_r": 0.1}
    assert A.grade({"trades": 100, "t": 1.0}, good)[:2] == ("A", "Use")
    assert A.grade({"trades": 100, "t": 1.0}, {**good, "trades": 15})[1] == "Too few trades to judge"
    assert A.grade({"trades": 100, "t": 1.0}, {**good, "t": -2.5})[1] == "Avoid"
    # brilliant on the study months but merely fine on the exam: ranked below an honest method
    memorised = A.grade({"trades": 100, "t": 6.0}, {**good, "t": 1.5})[2]
    honest = A.grade({"trades": 100, "t": 1.4}, {**good, "t": 1.5})[2]
    assert memorised < honest


def test_session_runs_classrooms_and_remembers_students(tmp_academy):
    data = {"stocks": random_market(4, 60, 3)}
    rep = A.run_academy(data, generations=2, seed=1)
    assert rep["status"] == "done"
    names = [c["key"] for c in rep["classrooms"]]
    assert names == [k for k, *_ in A.CLASSROOMS if k != "crypto_swing"]  # no crypto data: its class skips
    assert all(len(c["students"]) == A.STUDENTS_PER_CLASS for c in rep["classrooms"])
    assert rep["leaderboard"][0]["rank"] == 1 and len(rep["methods"]) == len(A.CATALOG)
    rep2 = A.run_academy(data, generations=2, seed=2)
    assert rep2["classrooms"][0]["generation"] == 4                          # kept learning from last time
    assert A.latest()["status"] == "done"


def test_students_never_see_the_exam(tmp_academy, monkeypatch):
    data = {"stocks": random_market(3, 40, 4)}
    seen = []
    real = A.fitness
    monkeypatch.setattr(A, "fitness", lambda st: seen.append(st) or real(st))
    m = A.Market("stocks", data["stocks"])
    state = {}
    A.run_class(m, "trend", "T", A.CLASSROOMS[0][4], "all", state, 2, 0)
    exams = [A.evaluate(m, s["recipe"])["exam"] for s in state["trend"]["students"]]
    assert seen and all(st is not ex for st in seen for ex in exams)


def test_peer_switch_endpoint(tmp_path):
    from starlette.testclient import TestClient

    from ai_trader.app.runner import DeskRunner
    from ai_trader.app.server import create_app

    r = DeskRunner(mode="demo")
    c = TestClient(create_app(r, "tok"))
    h = {"Authorization": "Bearer tok"}
    assert c.get("/api/peer", headers=h).json()["port"] is None               # demo: nothing to switch to
    assert c.post("/api/peer", headers=h).status_code == 409
    r.peer.port = 1   # nothing listens there
    st = c.get("/api/peer", headers=h).json()
    assert st == {**st, "market": "stocks", "other": "crypto", "up": False}


def test_cli_builds_the_other_desks_command():
    import argparse

    from ai_trader.__main__ import _peer
    from ai_trader.config import TraderConfig, crypto_config

    args = argparse.Namespace(peer_port=None, port=8000, host="127.0.0.1", no_monitor=True, live=False, symbols_file=None)
    port, cmd = _peer(args, TraderConfig())
    assert port == 8001 and "--crypto" in cmd and "--no-monitor" in cmd
    args.port = 8001
    port, cmd = _peer(args, crypto_config())
    assert port == 8000 and "--crypto" not in cmd and "--max-positions" in cmd
    args.live = True
    assert _peer(args, crypto_config())[1] is None                          # never starts a real-money desk


def test_every_stock_method_can_trade_inside_the_window():
    from ai_trader.data import synthetic_market
    m = A.Market("stocks", {f"S{i}": synthetic_market(days=60, seed=i) for i in range(4)})
    silent = [k for k in A.CATALOG if len(A.simulate(m, {"signals": [k], **A.DEFAULT_EXIT})[0]) == 0]
    assert silent == []


def test_crypto_class_uses_wide_stops_and_restarts_when_the_space_changes():
    import random
    m = A.Market("crypto", {k: v.tz_localize(None) for k, v in random_market(2, 30).items()})
    state = {"crypto": {"students": [{"name": "Old", "recipe": {"signals": ["ema_cross"], "stop_atr": 1.0}}],
                        "generation": 9, "history": []}}
    out = A.run_class(m, "crypto", "C", ["ema_cross", "donchian"], "all", state, 2, 0)
    assert out["generation"] == 2 and state["crypto"]["wide"] == A.WIDE["crypto"]
    assert all(s["recipe"]["stop_atr"] >= 2.5 for s in state["crypto"]["students"])
    assert A.random_recipe(random.Random(0), ["orb"])["stop_atr"] <= 3.0


def test_master_scorer_merges_students_who_found_the_same_recipe():
    ex = {"trades": 100, "t": 2.5, "pf": 1.3, "avg_r": 0.1}
    e = lambda n: {"name": f"{n}'s method", "market": "stocks", "by": "Free Thinkers", "what": "same",
                   "study": {"trades": 100, "t": 2.0}, "exam": dict(ex)}
    out = A.master_score([e("Ann"), e("Bo"), e("Cy")])
    assert len(out) == 1 and out[0]["also"] == ["Bo", "Cy"]


def test_each_desk_reports_its_own_result():
    from starlette.testclient import TestClient

    from ai_trader.app.runner import DeskRunner
    from ai_trader.app.server import create_app

    r = DeskRunner(mode="demo")
    c = TestClient(create_app(r, "tok"))
    h = {"Authorization": "Bearer tok"}
    res = c.get("/api/result", headers=h).json()
    assert res["market"] == "stocks"
    assert {"today", "banked_today", "open", "week", "month"} <= set(res)
    assert c.get("/api/result").status_code == 401
    assert c.get("/api/peer", headers=h).json()["result"] is None  # no other desk in demo mode


def test_fitness_never_prefers_a_tiny_sample():
    from ai_trader.academy import fitness
    lucky = {"trades": 2, "t": 120.0}
    real = {"trades": 80, "t": 1.2}
    assert fitness(real) > fitness(lucky) and fitness({"trades": 19, "t": 9.0}) < fitness({"trades": 25, "t": 0.1})


def test_champion_locker_admits_duels_and_keeps_a_season(tmp_path):
    import numpy as np
    import pandas as pd
    from ai_trader import academy as A
    from ai_trader.data import synthetic_market

    data = {f"S{i}": synthetic_market(days=30, seed=i, start_price=40 + 10 * i) for i in range(3)}
    m = A.Market("stocks", data)
    board = []
    for k in ("orb", "ema_cross", "vwap_reversion", "momentum"):
        recipe = {"signals": [k], "need": 1, **A.DEFAULT_EXIT}
        ev = A.evaluate(m, recipe)
        board.append({"id": f"stocks:{k}", "name": k, "what": k, "market": "stocks", "by": "Methods classroom",
                      "grade": "B", "score": 1.0, "recipe": recipe,
                      "study": ev["study"], "exam": {**ev["exam"], "trades": 50, "avg_r": 0.1, "t": 1.0}})
    out = A.run_locker({"stocks": m}, board, folder=tmp_path)["stocks"]
    assert len(out["champions"]) == 4 and out["ranked_by"] == "warm-up" and out["title_holder"]
    assert all(c["warmup"]["days"] == A.WARMUP_DAYS for c in out["champions"])
    w = sum(c["warmup"]["record"][0] for c in out["champions"])
    l = sum(c["warmup"]["record"][1] for c in out["champions"])
    assert w == l  # every duel has one winner and one loser
    assert abs(sum(c["warmup"]["rating"] for c in out["champions"]) - 4 * 1500) <= 4  # ratings are zero-sum
    # next run: they are already in, nobody is re-admitted; and a champion that entered earlier gets a season
    saved = __import__("json").loads((tmp_path / "locker.json").read_text())
    for c in saved["stocks"]["champions"]:
        c["entered"] = "2000-01-01"
    (tmp_path / "locker.json").write_text(__import__("json").dumps(saved))
    again = A.run_locker({"stocks": m}, board, folder=tmp_path)["stocks"]
    assert len(again["champions"]) == 4 and again["ranked_by"] == "season" and again["season_days"] >= 20
    top = again["champions"][0]
    assert top["season"]["rating"] >= again["champions"][-1]["season"]["rating"]


def test_locker_refuses_weak_methods():
    from ai_trader.academy import qualifies
    good = {"recipe": {}, "grade": "B", "exam": {"trades": 60, "avg_r": 0.1, "t": 1.2}}
    assert qualifies(good)
    assert not qualifies({**good, "grade": "D"}) and not qualifies({**good, "exam": {"trades": 10, "avg_r": 0.5, "t": 3}})


def crypto_market(n_sym=3, days=50, seed=0, drift=0.0):
    rng = np.random.default_rng(seed)
    out = {}
    idx = pd.date_range("2026-08-01", periods=days * 288, freq="5min")
    for s in range(n_sym):
        c = 100 * np.exp(np.cumsum(rng.normal(drift, 0.002, len(idx))))
        o = np.r_[c[0], c[:-1]]
        out[f"C{s}/USD"] = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.001, "low": np.minimum(o, c) * 0.999,
                                         "close": c, "volume": rng.integers(100, 1000, len(c)).astype(float)}, index=idx)
    return out


def test_hourly_crypto_methods_run_and_cost_little_next_to_their_risk():
    from ai_trader import swing_crypto as SW
    m = SW.SwingMarket(crypto_market())
    assert m.n_symbols == 3 and m.n < 3 * 50 * 24 + 10  # hourly bars
    for key in SW.SWING:
        r, d = m.simulate(dict(SW.DEFAULT, signals=[key], need=1))
        assert np.isfinite(r).all() and len(r) == len(d)
    r, _ = m.simulate(dict(SW.DEFAULT, signals=["breakout_24h"], need=1, trend_filter=False))
    assert len(r) > 10
    # with a 3-ATR hourly stop the fee is a small part of each trade (5-minute crypto paid ~0.3R)
    fee_r = SW.COST_SIDE * 2 / (3.0 * float(np.median(m.atr[m.atr > 0] / m.c[m.atr > 0])))
    assert fee_r < 0.15


def test_stay_out_when_falling_keeps_a_crashing_coin_in_cash():
    from ai_trader import swing_crypto as SW
    m = SW.SwingMarket(crypto_market(2, 50, 1, drift=-0.00015))  # falls hard all the way
    with_filter, _ = m.simulate(dict(SW.DEFAULT, signals=["breakout_24h"], need=1))
    without, _ = m.simulate(dict(SW.DEFAULT, signals=["breakout_24h"], need=1, trend_filter=False))
    assert len(with_filter) < len(without) / 3


def test_academy_runs_the_hourly_crypto_class(tmp_academy):
    rep = A.run_academy({"crypto": crypto_market(3, 50, 2)}, generations=2, seed=1)
    assert rep["status"] == "done"
    c = next(c for c in rep["classrooms"] if c["key"] == "crypto_swing")
    assert c["market"] == "crypto" and all(s["recipe"].get("swing") for s in c["students"])
    assert "hourly chart" in c["students"][0]["describe"]
    assert any(m["id"].startswith("crypto:hourly_") for m in rep["methods"])
    assert "crypto" in rep.get("locker", {})


def test_scaled_exit_sells_in_pieces_and_moves_the_stop_to_breakeven():
    # entry 100 at bar 1, 1R = 1.0. Bar 2 reaches 1R, bar 3 reaches 2R, bar 4 comes back to 100.
    o = np.array([100, 100, 100.5, 101.5, 101.0])
    h = np.array([100, 100.2, 101.1, 102.1, 101.2])
    l = np.array([100, 99.5, 100.4, 101.2, 99.9])
    c = np.array([100, 100.1, 101.0, 101.8, 100.0])
    r, j = A._scaled_exit(o, h, l, c, 0, 4, 1, 100.0, 1.0, [1.0, 2.0], 4.0)
    # a third at +1R, a third at +2R, the last third stopped at break-even: (1 + 2 + 0) / 3
    assert r == pytest.approx(1.0) and j == 3
    # never reaching 1R: the whole position is stopped at -1R
    r2, _ = A._scaled_exit(o, np.full(5, 100.3), np.array([100, 99.5, 98.9, 99, 99]), c, 0, 4, 1, 100.0, 1.0, [1.0, 2.0], 4.0)
    assert r2 == pytest.approx(-1.0)
    # short: the mirror image
    r3, _ = A._scaled_exit(200 - o, 200 - l, 200 - h, 200 - c, 0, 4, -1, 100.0, 1.0, [1.0, 2.0], 4.0)
    assert r3 == pytest.approx(1.0)


def test_a_scaled_recipe_runs_in_the_simulator():
    m = A.Market("stocks", random_market(3, 60, 4))
    r, d = A.simulate(m, {"signals": ["level_break"], "scale": [1.0, 2.0], "rr": 4.0, "stop_atr": 1.5,
                          "start": 1, "stop_before": 30, "hold": 999})
    assert np.isfinite(r).all() and (r <= 4.0).all() and (r >= -1.5).all()


def test_once_a_day_takes_only_the_first_signal_of_each_stock_day():
    m = A.Market("stocks", random_market(2, 40, 5))
    rec = {"signals": ["ema_cross"], "stop_atr": 1.0, "rr": 1.0, "hold": 3, "start": 1, "stop_before": 3}
    r_all, d_all = A.simulate(m, rec)
    r_one, d_one = A.simulate(m, {**rec, "once_a_day": True})
    assert 0 < len(r_one) < len(r_all)
    assert len(r_one) <= 2 * 40  # at most one per stock per day
