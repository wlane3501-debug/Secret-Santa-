import json

import numpy as np
import pandas as pd
import pytest

from ai_trader import nightly
from ai_trader.backtest import run_backtest
from ai_trader.config import crypto_config
from ai_trader.features import compute_features
from ai_trader.live import LiveSession


def crypto_frame(days=3, seed=0, start="2026-12-01"):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=288 * days, freq="5min")  # UTC, around the clock
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.003, len(idx))))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.001, "low": np.minimum(open_, close) * 0.999,
                         "close": close, "volume": rng.integers(10, 100, len(idx)).astype(float)}, index=idx)


def test_crypto_days_run_midnight_to_midnight():
    f = compute_features(crypto_frame(2), crypto=True)
    assert f["bars_in_day"].eq(288).all()
    assert f.loc["2026-12-01 00:00", "bar_of_day"] == 0 and f.loc["2026-12-01 23:55", "bar_of_day"] == 287
    assert f.loc["2026-12-02 00:00", "bar_of_day"] == 0


def test_crypto_desk_is_long_only_and_flat_each_day():
    cfg = crypto_config()
    cfg.monitor.enabled = False
    r = run_backtest({"BTC/USD": crypto_frame(6, 1), "ETH/USD": crypto_frame(6, 2)}, cfg)
    t = r.trades
    if len(t):
        assert (t.direction > 0).all()                      # Alpaca can't short crypto
        assert (t.exit_time.dt.normalize() == t.entry_time.dt.normalize()).all()  # flat by 00:00 UTC
    assert cfg.costs.slippage_bps == 30.0 and cfg.risk.fractional


class FakeCryptoBroker:
    crypto = True

    def __init__(self):
        self.orders = []
        self.held = {"BTC/USD": 0.0998}   # fee came out of the coins bought

    def equity(self):
        return 100_000.0

    def positions(self):
        return dict(self.held)

    def market_order(self, s, q):
        self.orders.append((s, q))


def test_crypto_fee_shortfall_is_not_bought_again():
    s = LiveSession(["BTC/USD"], crypto_config(), broker=FakeCryptoBroker())
    from ai_trader.portfolio import Position
    s.desk.portfolio.positions["BTC/USD"] = Position("BTC/USD", 0.1, 90000, 89000, 92000, 1000,
                                                    pd.Timestamp("2026-12-01"), 0, 90000, {}, False)
    s.reconcile()
    assert s.broker.orders == []
    assert s.tz == "UTC"


def test_lab_reports_both_halves_and_verdicts(tmp_path, monkeypatch):
    monkeypatch.setattr(nightly, "LAB_DIR", tmp_path)
    data = {"BTC/USD": crypto_frame(8, 3), "ETH/USD": crypto_frame(8, 4)}
    monkeypatch.setattr(nightly, "cached_bars", lambda market, symbols, days: data)
    monkeypatch.setattr(nightly, "VARIANTS", nightly.VARIANTS[:3])
    rep = nightly.run_lab(stocks=[], crypto=["BTC/USD", "ETH/USD"], workers=1)
    m = rep["markets"]["crypto"]
    assert rep["status"] == "done" and m["status"] == "done" and m["mid"] == "2026-12-05"
    keys = [v["key"] for v in m["variants"]]
    assert keys == ["baseline", "stops_tighter", "stops_wider"]
    assert all(v["verdict"] in ("better", "worse", "mixed") for v in m["variants"][1:])
    assert json.loads((tmp_path / "latest.json").read_text())["status"] == "done"
    assert nightly.latest.__call__() == json.loads((tmp_path / "latest.json").read_text())


def test_verdict_needs_both_halves():
    base = {"h1": {"return_pct": 0.0}, "h2": {"return_pct": 0.0}}
    assert nightly.verdict({"h1": {"return_pct": 1.0}, "h2": {"return_pct": 0.5}}, base) == "better"
    assert nightly.verdict({"h1": {"return_pct": 3.0}, "h2": {"return_pct": -0.5}}, base) == "mixed"
    assert nightly.verdict({"h1": {"return_pct": -1.0}, "h2": {"return_pct": -0.3}}, base) == "worse"


def test_every_variant_names_real_settings():
    for key, _, changes in nightly.VARIANTS:
        nightly.apply(nightly.market_config("stocks"), changes)
        nightly.apply(nightly.market_config("crypto"), changes)
