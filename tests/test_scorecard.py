import numpy as np
import pandas as pd

from ai_trader import scorecard as S
from ai_trader.data import synthetic_market
from ai_trader.performance import summarize, weekly_review


def test_scorecard_scores_every_symbol_out_of_fifty():
    rows = S.score({f"S{i}": synthetic_market(days=60, seed=i) for i in range(4)})
    assert len(rows) == 4 and rows[0]["total"] >= rows[-1]["total"]
    for r in rows:
        assert set(r["scores"]) == {k for k, _ in S.FACTORS}
        assert all(1 <= v <= 10 for v in r["scores"].values()) and r["total"] == sum(r["scores"].values())
        assert r["verdict"] and r["weakness"]
        if r["floor"]:
            assert r["floor"]["price"] < r["last"]


def test_key_level_counts_days_that_turned_there():
    idx = pd.bdate_range("2026-01-05", periods=30)
    hi = np.where(np.arange(30) % 3 == 0, 110.0, 105.0)   # a ceiling at 110 hit every third day
    d = pd.DataFrame({"open": 102.0, "high": hi, "low": 100.0, "close": 103.0, "volume": 1.0}, index=idx)
    lv = S.key_levels(d)
    top = next(x for x in lv if abs(x["price"] - 110) < 0.5)
    assert top["touches"] == 10 and "ceiling" in top["kind"]


def test_levels_by_day_only_uses_earlier_days():
    d = S.daily_bars(synthetic_market(days=40, seed=2))
    a = S.levels_by_day(d)
    b = S.levels_by_day(pd.concat([d.iloc[:30], d.iloc[30:] * 3]))  # the future changes; the past must not
    pd.testing.assert_frame_equal(a.iloc[:30], b.iloc[:30])


def test_weekly_review_names_best_day_and_what_to_sharpen():
    t = pd.Timestamp("2026-12-21 10:45")
    closes = [{"symbol": "AAPL", "time": t, "pnl": 30.0, "side": "long"},
              {"symbol": "AAPL", "time": t + pd.Timedelta(minutes=30), "pnl": 20.0, "side": "long"},
              {"symbol": "AMD", "time": t + pd.Timedelta(days=1, hours=4), "pnl": -40.0, "side": "short"},
              {"symbol": "AMD", "time": t + pd.Timedelta(days=1, hours=5), "pnl": -15.0, "side": "short"}]
    r = summarize(closes, pd.Timestamp("2026-12-23 16:00"))["review"]
    assert r["best_day"]["pnl"] == 50.0 and r["best_day"]["date"] == "2026-12-21"
    assert "+$50.00" in r["well"] and "−$55.00" in r["sharpen"]
    assert weekly_review(closes[:2]) is None
