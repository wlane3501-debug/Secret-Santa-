import pandas as pd

from ai_trader.performance import closes_from_fills, summarize


def fill(sym, qty, price, t):
    return {"symbol": sym, "qty": qty, "price": price, "time": t}


def test_fills_match_first_in_first_out_longs_and_shorts():
    fills = [
        fill("AAA", 10, 100, "2026-12-21 10:30"), fill("AAA", -4, 105, "2026-12-21 11:00"),
        fill("AAA", -6, 98, "2026-12-21 12:00"),               # long closed in two pieces
        fill("BBB", -5, 50, "2026-12-22 10:35"), fill("BBB", 5, 48, "2026-12-22 11:00"),  # short win
        fill("CCC", 3, 20, "2026-12-22 10:40"), fill("CCC", -5, 21, "2026-12-22 11:00"),  # flip to short 2
        fill("CCC", 2, 22, "2026-12-22 12:00"),
    ]
    c = closes_from_fills(fills)
    pnl = [(x["symbol"], round(x["pnl"], 2)) for x in c]
    assert pnl == [("AAA", 20.0), ("AAA", -12.0), ("BBB", 10.0), ("CCC", 3.0), ("CCC", -2.0)]


def test_summary_ranks_earners_and_losers_per_period():
    now = pd.Timestamp("2026-12-22 16:00")
    closes = [
        {"symbol": "OLD", "time": pd.Timestamp("2026-12-01 11:00"), "pnl": 500.0, "side": "long"},  # month only
        {"symbol": "WK", "time": pd.Timestamp("2026-12-18 11:00"), "pnl": -80.0, "side": "long"},   # week + month
        {"symbol": "AAA", "time": pd.Timestamp("2026-12-22 11:00"), "pnl": 40.0, "side": "long"},
        {"symbol": "AAA", "time": pd.Timestamp("2026-12-22 12:00"), "pnl": -10.0, "side": "long"},
        {"symbol": "BBB", "time": pd.Timestamp("2026-12-22 13:00"), "pnl": -25.0, "side": "short"},
        {"symbol": "ANCIENT", "time": pd.Timestamp("2026-10-01 11:00"), "pnl": 999.0, "side": "long"},  # outside
    ]
    s = summarize(closes, now)
    day, week, month = (s["periods"][k] for k in ("day", "week", "month"))
    assert [(r["symbol"], r["pnl"]) for r in day["earners"]] == [("AAA", 30.0)]
    assert [(r["symbol"], r["pnl"]) for r in day["losers"]] == [("BBB", -25.0)]
    assert [r["symbol"] for r in week["losers"]] == ["WK", "BBB"]           # biggest loser first
    assert [r["symbol"] for r in month["earners"]] == ["OLD", "AAA"]
    assert month["total"] == 425.0 and day["trades"] == 3
    assert "Tue Dec 22" in day["label"]
    assert s["curve"][-1][1] == 425.0 and len(s["curve"]) == 5


def test_performance_endpoint_in_demo(tmp_path):
    from starlette.testclient import TestClient

    from ai_trader.app.runner import DeskRunner
    from ai_trader.app.server import create_app

    r = DeskRunner(mode="demo")
    c = TestClient(create_app(r, "tok"))
    assert c.get("/api/performance").status_code == 401
    body = c.get("/api/performance", headers={"Authorization": "Bearer tok"}).json()
    assert set(body["periods"]) == {"day", "week", "month"} and body["source"] == "simulated demo trades"


def test_a_trade_that_began_before_the_window_is_not_a_phantom():
    from ai_trader.performance import closes_from_fills
    fills = [{"symbol": "A", "qty": -10, "price": 110, "time": "2026-12-01T15:00:00Z"},  # closes a buy from before
             {"symbol": "A", "qty": 10, "price": 100, "time": "2026-12-02T15:00:00Z"},
             {"symbol": "A", "qty": -10, "price": 101, "time": "2026-12-02T16:00:00Z"},
             {"symbol": "A", "qty": 10, "price": 100, "time": "2026-12-03T15:00:00Z"},
             {"symbol": "A", "qty": -10, "price": 101, "time": "2026-12-03T16:00:00Z"}]
    out = closes_from_fills(fills, {"A": 10})
    assert [round(c["pnl"], 2) for c in out] == [10.0, 10.0]
