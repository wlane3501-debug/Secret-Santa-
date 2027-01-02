from datetime import datetime, timezone

import numpy as np
import pandas as pd

from ai_trader import swing_battle as S

from test_battle import FakeBroker


def days(closes, spread=0.5):
    idx = pd.bdate_range("2024-01-01", periods=len(closes))
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + spread, "low": np.minimum(o, c) - spread,
                         "close": c, "volume": 1e6}, index=idx)


def test_trade_enters_at_the_next_open_and_is_stopped():
    f = S.features(days([100.0] * 30 + [99.0] * 5))
    f["atr"] = 1.0
    sig = np.zeros(len(f), int)
    sig[29] = 1
    m = {"name": "t", "sig": lambda ff: sig, "exit": {"stop": 1.0, "rr": None, "hold": 3, "line": None}}
    r, d, g = S.simulate(f, m, cost_bps=0.0)
    # entry at day 30's open (100), low 98.5 on day 30 hits the stop at 99: -1R
    assert len(r) == 1 and d[0] == str(f.index[29].date()) and g[0] == -1.0


def test_target_and_costs():
    f = S.features(days([100.0] * 30 + [101, 102, 103, 104]))
    f["atr"] = 1.0
    sig = np.zeros(len(f), int)
    sig[29] = 1
    m = {"name": "t", "sig": lambda ff: sig, "exit": {"stop": 1.0, "rr": 2.0, "hold": 10, "line": None}}
    r, _, g = S.simulate(f, m, cost_bps=5.0)
    assert g[0] == 2.0  # target at 102 reached on day 31
    assert abs((g[0] - r[0]) - 2 * 5 / 1e4 * 100 / 1.0) < 1e-9  # costs: 0.1R on a 1-dollar stop at 100


def test_exit_line_fills_at_the_next_open():
    closes = [100.0] * 30 + [101, 102, 100.5, 100.4, 100.3]
    f = S.features(days(closes, spread=0.2))
    f["atr"] = 5.0
    f["sma5"] = 100.8  # pretend the 5-day average is here
    sig = np.zeros(len(f), int)
    sig[29] = 1
    m = {"name": "t", "sig": lambda ff: sig, "exit": {"stop": 1.0, "rr": None, "hold": 10, "line": "sma5"}}
    r, _, g = S.simulate(f, m, cost_bps=0.0)
    # day 31 closes at 102 > 100.8 (the bounce): out at day 32's open, 102
    assert abs(g[0] - (102 - 100) / 5.0) < 1e-9


def test_every_swing_method_runs_and_the_round_finishes(tmp_path):
    now = datetime(2026, 12, 31, 20, tzinfo=timezone.utc)
    rep = S.run_swing(["SPY", "QQQ"], broker=FakeBroker(), folder=tmp_path, years=2, now=now)
    assert rep["status"] == "done", rep.get("error")
    b = rep["board"]
    assert len(b["fighters"]) == len(S.METHODS) >= 18
    assert sum(f["result"]["trades"] for f in b["fighters"]) > 0
    assert all("gross_avg_r" in f["result"] for f in b["fighters"] if f["result"]["trades"])
    assert "insights" in b
