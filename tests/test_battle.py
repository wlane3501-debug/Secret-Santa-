from datetime import datetime, timezone

import numpy as np
import pandas as pd

from ai_trader import battle as B

RECIPES = {
    "Zed": {"start": 6, "stop_before": 24, "need": 2, "stop_atr": 3.4, "min_rel_volume": 0, "with_trend": False,
            "side": "short", "rr": 2.45, "signals": ["trend_adx", "rsi_momentum", "day_trend"], "hold": 999},
    "Lux": {"start": 24, "stop_before": 24, "need": 1, "stop_atr": 2.81, "min_rel_volume": 1.5, "with_trend": True,
            "side": "short", "rr": 2.57, "signals": ["vwap_pullback", "orb"], "hold": 48},
    "Pia": {"need": 1, "signals": ["opening_drive"], "hold": 999, "with_trend": False, "stop_atr": 1.36, "rr": 4.0,
            "start": 0, "stop_before": 6, "min_rel_volume": 1.5, "side": "short"},
}


def board():
    rows = [{"id": "stocks:gap_go", "name": "Gap and go", "market": "stocks", "recipe": {"signals": ["gap_go"]},
             "exam": {"trades": 300, "win_rate": 47, "avg_r": 0.1, "t": 2}}]
    for n, r in RECIPES.items():
        rows.append({"id": f"x:{n}", "name": n, "market": "stocks", "by": "Class", "what": n, "grade": "B",
                     "recipe": r, "exam": {"trades": 70, "win_rate": 50, "avg_r": 0.2, "t": 1.2}})
        rows.append({"id": f"c:{n}", "name": n, "market": "crypto", "recipe": r, "exam": {}})
    return rows


class FakeBroker:
    """Random-walk 5-minute bars for any date range, regular session only, like AlpacaBroker.bars."""
    feed = "sip"

    def __init__(self):
        self.calls = []

    def bars(self, symbols, start, end):
        self.calls.append((tuple(symbols), start, end))
        out = {}
        for s in symbols:
            days = pd.bdate_range(pd.Timestamp(start).tz_convert(None).normalize(), pd.Timestamp(end).tz_convert(None))
            days = [d for d in days if pd.Timestamp(start).tz_convert(None) <= d < pd.Timestamp(end).tz_convert(None)]
            if not days:
                continue
            rng = np.random.default_rng(abs(hash((s, str(days[0])))) % 2**32)
            idx = pd.DatetimeIndex([d + pd.Timedelta(minutes=570 + 5 * b) for d in days for b in range(78)])
            c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, len(idx))))
            o = np.r_[c[0], c[:-1]]
            out[s] = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.001, "low": np.minimum(o, c) * 0.999,
                                   "close": c, "volume": rng.integers(100, 3000, len(c)).astype(float)}, index=idx)
        return out


def test_default_lineup_adds_james_from_the_video():
    f = B.pick_fighters(board())
    assert [x["name"] for x in f] == ["Zed", "Lux", "Pia", "James"]
    assert f[-1]["recipe"]["signals"] == ["level_break"] and f[-1]["recipe"]["scale"] == [1.0, 2.0]


def test_pick_fighters_takes_the_named_stock_methods_in_order():
    f = B.pick_fighters(board(), ("Zed", "Lux", "Pia"), n=3)
    assert [x["name"] for x in f] == ["Zed", "Lux", "Pia"]
    assert all(x["id"].startswith("x:") for x in f)  # the stock versions, never crypto
    f2 = B.pick_fighters(board(), ("Nobody", "Pia"), n=3)
    assert [x["name"] for x in f2][:1] == ["Pia"] and len(f2) == 3  # filled up from the top of the board


def test_summary_curve_years_and_drop():
    months = ["2024-01", "2024-02", "2024-03"]
    s = B.summary([("2024-01-05", 1.0, "QQQ"), ("2024-02-02", -2.0, "AAA"), ("2024-03-01", 0.5, "QQQ")], months)
    assert s["qqq"]["trades"] == 2 and s["qqq"]["dollars"] == 750.0
    assert s["curve"] == [500.0, -500.0, -250.0]  # $500 per R
    assert s["years"]["2024"]["trades"] == 3 and s["dollars"] == -250.0
    assert s["worst_drop"] == 1000.0
    assert (s["winning_months"], s["losing_months"]) == (2, 1)


def test_full_battle_on_fake_prices(tmp_path):
    broker = FakeBroker()
    now = datetime(2027, 1, 1, 17, tzinfo=timezone.utc)
    fighters = B.pick_fighters(board())
    rep = B.run_battle(["SPY", "QQQ"], fighters, broker=broker, folder=tmp_path, years=2, now=now)
    assert rep["status"] == "done", rep.get("error")
    b = rep["board"]
    assert {f["name"] for f in b["fighters"]} == {"Zed", "Lux", "Pia", "James"}
    assert all(f["result"]["qqq"] for f in b["fighters"])
    assert len(b["months"]) == 25 and b["months"][0] == "2025-01" and b["months"][-1] == "2027-01"
    for f in b["fighters"]:
        assert len(f["result"]["curve"]) == 25
        assert f["result"]["trades"] > 0
    # 100+ trades first, by money; too few trades to judge after them, by money
    key = [(f["result"]["trades"] < B.MIN_TRADES, -f["result"]["dollars"]) for f in b["fighters"]]
    assert key == sorted(key) and b["leader"] == b["fighters"][0]["name"]
    assert [r["year"] for r in b["rounds"]][:2] == ["2025", "2026"]
    assert b["spy"] and b["spy"][0] is not None
    assert B.latest(tmp_path)["status"] == "done"
    # Finished years are cached on disk; a second run downloads only the current year.
    n = len(broker.calls)
    B.run_battle(["SPY", "QQQ"], fighters, broker=broker, folder=tmp_path, years=2, now=now)
    again = broker.calls[n:]
    assert all(pd.Timestamp(a).year == 2027 for _, a, _ in again)


def test_battle_records_an_error_instead_of_crashing(tmp_path):
    class Broken(FakeBroker):
        def bars(self, *a, **k):
            raise RuntimeError("no data")

    rep = B.run_battle(["SPY"], B.pick_fighters(board()), broker=Broken(), folder=tmp_path, years=1,
                       now=datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert rep["status"] == "error" and "no data" in rep["error"]
    assert B.latest(tmp_path)["status"] == "error"


def test_fetch_waits_and_retries_on_too_many_requests():
    class Busy(FakeBroker):
        n = 0

        def bars(self, symbols, start, end):
            Busy.n += 1
            if Busy.n < 3:
                raise RuntimeError("429 Client Error: Too Many Requests")
            return super().bars(symbols, start, end)

    waits = []
    a, b = datetime(2025, 1, 1, tzinfo=timezone.utc), datetime(2025, 2, 1, tzinfo=timezone.utc)
    df = B._fetch(Busy(), "AAA", a, b, sleep=waits.append)
    assert df is not None and len(df) and waits[:2] == [10, 20]


def test_grand_lineup_has_every_classic_the_ai_methods_the_academy_and_james():
    f = B.grand_lineup(board())
    from ai_trader import academy as A
    groups = [x["group"] for x in f]
    assert groups.count("Classic") == len(A.CATALOG) >= 45
    assert groups.count("AI") == len(B.AI_METHODS) == 13
    assert [x["name"] for x in f if x["group"] == "Academy"] == ["Zed", "Lux", "Pia"]
    assert f[-1]["name"] == "James"
    assert len({x["id"] for x in f}) == len(f)  # every fighter distinct
    for x in f:  # every recipe only uses signals the Academy knows
        assert all(k in A.CATALOG for k in x["recipe"]["signals"])


def test_verdict_needs_money_steadiness_and_a_real_edge():
    base = {"trades": 500, "dollars": 5000.0, "t": 2.5, "up_years": 4}
    assert B.verdict(base, 5) == "Passed"
    assert B.verdict({**base, "up_years": 3}, 5) == "Close"
    assert B.verdict({**base, "t": 1.2}, 5) == "Close"
    assert B.verdict({**base, "dollars": -1.0}, 5) == "Failed"
    assert B.verdict({**base, "trades": 40}, 5) == "Too few trades"


def test_grand_battle_runs_on_fake_prices(tmp_path):
    now = datetime(2026, 12, 31, 20, tzinfo=timezone.utc)
    rep = B.run_battle(["SPY", "QQQ"], B.grand_lineup(board()), broker=FakeBroker(), folder=tmp_path, years=1, now=now)
    assert rep["status"] == "done", rep.get("error")
    b = rep["board"]
    assert len(b["fighters"]) == len(B.grand_lineup(board()))
    assert set(b["best_of_group"]) == {"Classic", "AI", "Academy", "Guest"}
    assert all("verdict" in f["result"] and "recipe" not in f for f in b["fighters"])
    assert isinstance(b["passed"], list)


def test_board_shows_the_edge_before_costs_and_what_costs_take(tmp_path):
    from datetime import datetime, timezone
    rep = B.run_battle(["SPY", "QQQ"], B.pick_fighters(board(), ("Zed", "Lux")), broker=FakeBroker(),
                       folder=tmp_path, years=1, now=datetime(2026, 12, 31, 20, tzinfo=timezone.utc))
    assert rep["status"] == "done", rep.get("error")
    for f in rep["board"]["fighters"]:
        s = f["result"]
        if s["trades"]:
            assert s["cost_r"] > 0 and abs(s["gross_avg_r"] - s["cost_r"] - s["avg_r"]) < 0.002
    from ai_trader import academy as A
    assert A.COST_BPS["stocks"] > 0  # costs are put back after the before-costs pass
