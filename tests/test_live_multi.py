"""The Alpaca session with many symbols, using a fake broker (no network)."""

import pandas as pd
import pytest

from ai_trader.__main__ import parse_symbols
from ai_trader.data import synthetic_market
from ai_trader.live import AlpacaBroker, LiveSession


class FakeBroker:
    def __init__(self, data, held=None, reject=()):
        self.data, self.held, self.reject = data, dict(held or {}), set(reject)
        self.orders, self.bar_calls = [], []

    def equity(self):
        return 100_000.0

    def market_open(self):
        return True

    def positions(self):
        return dict(self.held)

    def market_order(self, symbol, qty):
        if symbol in self.reject:
            raise RuntimeError("asset not shortable")
        self.orders.append((symbol, qty))
        self.held[symbol] = self.held.get(symbol, 0) + qty
        if not self.held[symbol]:
            del self.held[symbol]

    def bars(self, symbols, days=7, end=None, start=None):
        self.bar_calls.append((len(symbols), start is not None))
        return {s: self.data[s] for s in symbols if s in self.data}


def market(n):
    return {f"S{i:02d}": synthetic_market(days=3, seed=i, start_price=20 + i) for i in range(n)}


def test_thirty_symbols_and_hands_off_position():
    data = market(30)
    data["QQQ"] = synthetic_market(days=3, seed=99, start_price=400)
    br = FakeBroker(data, held={"QQQ": -16})
    sess = LiveSession(list(data), broker=br)
    sess.warm_start()
    assert len(sess.symbols) == 31 and sess.hands_off == {"QQQ": -16}
    assert len(sess.history) == 31
    # the desk wants to be flat in QQQ, but QQQ belongs to someone else: no order for it
    sess.reconcile()
    assert all(s != "QQQ" for s, _ in br.orders) and br.held["QQQ"] == -16


def test_many_orders_in_one_pass_and_a_rejection_does_not_block_the_rest(monkeypatch):
    data = market(12)
    br = FakeBroker(data, reject={"S03"})
    sess = LiveSession(list(data), broker=br)
    sess.warm_start()
    wants = {s: (10 if i % 2 else -5) for i, s in enumerate(data)}
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: dict(wants))
    sess.reconcile()
    sent = {s for s, _ in br.orders}
    assert sent == set(data) - {"S03"}
    assert any("S03" in e for e in sess.order_errors)


def test_flip_long_to_short_is_close_then_open(monkeypatch):
    data = market(1)
    br = FakeBroker(data, held={})
    sess = LiveSession(list(data), broker=br)
    sess.warm_start()
    br.held["S00"] = 7  # bought by this desk earlier in the day
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {"S00": -4})
    sess.reconcile()
    assert br.orders == [("S00", -7), ("S00", -4)]


def test_polls_after_warm_start_only_ask_for_new_bars():
    data = market(5)
    br = FakeBroker(data)
    sess = LiveSession(list(data), broker=br)
    sess.warm_start()
    sess._fresh_bars()
    assert br.bar_calls[0] == (5, False)      # warm start: full history, one batched call
    assert br.bar_calls[-1] == (5, True)      # later: one batched call from the last bar seen


def test_bar_requests_are_batched(monkeypatch):
    calls = []

    def fake_get(self, url, **params):
        calls.append(params["symbols"].split(","))
        return {"bars": {}, "next_page_token": None}

    monkeypatch.setenv("APCA_API_KEY_ID", "x")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "y")
    monkeypatch.setattr(AlpacaBroker, "_get", fake_get)
    AlpacaBroker().bars([f"T{i}" for i in range(120)], days=1)
    assert [len(c) for c in calls] == [50, 50, 20]


def test_watchlist_file(tmp_path):
    f = tmp_path / "watchlist.txt"
    f.write_text("# my list\nspy, aapl\nMSFT NVDA  # chips\n\naapl\n", encoding="utf-8")
    assert parse_symbols("amd", str(f)) == ["AMD", "SPY", "AAPL", "MSFT", "NVDA"]
    assert parse_symbols("", None) == []
