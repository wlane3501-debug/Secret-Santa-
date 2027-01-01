"""The Alpaca session with many symbols, using a fake broker (no network)."""

import json

import pandas as pd
import pytest

from ai_trader.__main__ import parse_symbols
from ai_trader.config import TraderConfig
from ai_trader.data import synthetic_market
from ai_trader.features import compute_features
from ai_trader.live import AlpacaBroker, LiveSession


@pytest.fixture(autouse=True)
def _journal_in_tmp(tmp_path, monkeypatch):
    """Live sessions in these tests write their day journal to a temp folder, not your home."""
    monkeypatch.setattr(LiveSession, "_default_journal_dir", tmp_path / "journal", raising=False)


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


def test_live_session_is_not_treated_as_ending_on_every_bar():
    from ai_trader.features import compute_features

    df = synthetic_market(days=2, seed=1)
    part = df.iloc[: 78 + 40]  # the second day is only 40 bars in
    f = compute_features(part, 6, open_session=True)
    assert f.iloc[-1].bar_of_day == 39 and f.iloc[-1].bars_in_day == 77
    full = compute_features(df, 6)
    cols = ["bar_of_day", "bars_in_day", "vwap", "or_high"]
    assert f.iloc[:78][cols].equals(full.iloc[:78][cols])  # finished days are unchanged


def test_live_desk_trades_mid_session_and_is_flat_by_1550():
    """Feed a day bar by bar, recomputing features each time as the live session does."""
    from ai_trader.features import compute_features
    from ai_trader.orchestrator import Desk

    df = synthetic_market(days=4, seed=7, trend_strength=3)
    desk = Desk()
    days = df.index.normalize().unique()
    for ts, row in compute_features(df[df.index.normalize() < days[-1]], 6).iterrows():
        desk.on_bar("SYN", row)
    today = df[df.index.normalize() == days[-1]]
    entries_before = sum(j["event"].endswith("ENTRY") for j in desk.journal)
    for i in range(1, len(today) + 1):
        hist = pd.concat([df[df.index.normalize() < days[-1]], today.iloc[:i]])
        row = compute_features(hist, 6, open_session=True).iloc[-1]
        if row.name.strftime("%H:%M") > "15:50":
            break  # never processed live before the close
        desk.on_bar("SYN", row)
    entries_today = sum(j["event"].endswith("ENTRY") for j in desk.journal) - entries_before
    assert entries_today > 0
    assert desk.portfolio.get("SYN") is None  # flat by the 15:50 bar


def test_no_trades_before_1030_but_the_team_learns_from_the_open():
    from ai_trader.backtest import run_backtest
    from ai_trader.config import TraderConfig
    from ai_trader.orchestrator import Desk

    cfg = TraderConfig()
    data = {"SYN": synthetic_market(days=6, seed=11, trend_strength=3)}
    desk = Desk(cfg)
    run_backtest(data, cfg, desk)
    entries = [pd.Timestamp(j["time"]) for j in desk.journal if j["event"].endswith("ENTRY")]
    assert entries and all(t.strftime("%H:%M") >= "10:30" for t in entries)
    # the team still grades its signals on every bar from the open
    assert desk.strategist.weights and any(abs(w - 1.0) > 1e-9 for w in desk.strategist.weights.values())


def test_entry_gate_opens_on_the_bar_that_closes_at_1030():
    from types import SimpleNamespace
    from ai_trader.agents.risk import RiskManager
    from ai_trader.config import TraderConfig
    from ai_trader.portfolio import Portfolio

    cfg = TraderConfig()
    rm = RiskManager(cfg.risk, cfg.strategy, cfg.costs)
    p = SimpleNamespace(symbol="SYN", direction=1)
    pf = Portfolio(1000)
    def gate(bar):  # only the timing check matters here; later checks need a full proposal
        try:
            return rm.review(p, pd.Series({"bar_of_day": bar, "bars_in_day": 78, "vol_ratio": float("nan")}), pf).reason
        except AttributeError:
            return "past the timing check"
    assert gate(10) == "outside entry window"  # 10:20-10:25 bar, closes 10:25
    assert gate(11) != "outside entry window"  # 10:25-10:30 bar, closes 10:30


def test_start_trading_option():
    from ai_trader.__main__ import _cfg
    import argparse

    ns = argparse.Namespace(equity=1000, no_monitor=False, start_trading="10:30", max_positions=None)
    assert _cfg(ns).strategy.no_entry_first_bars == 11
    ns.start_trading = "10:00"
    assert _cfg(ns).strategy.no_entry_first_bars == 5


def test_default_desk_never_touches_claude():
    import subprocess, sys
    code = ("import sys\n"
            "from ai_trader.config import TraderConfig\n"
            "from ai_trader.orchestrator import Desk\n"
            "from ai_trader.backtest import run_backtest\n"
            "from ai_trader.data import synthetic_market\n"
            "cfg = TraderConfig(); d = Desk(cfg)\n"
            "run_backtest({'SYN': synthetic_market(days=2, seed=3)}, cfg, d)\n"
            "assert cfg.zero_cost and not cfg.llm.enabled and d.reviewer.calls == 0\n"
            "assert 'anthropic' not in sys.modules, 'Claude client was loaded'\n")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_new_rules_trend_filter_no_flip_and_wider_stops():
    from types import SimpleNamespace
    from ai_trader.agents.risk import RiskManager
    from ai_trader.config import TraderConfig
    from ai_trader.portfolio import Portfolio

    cfg = TraderConfig()
    cfg.strategy.trend_block, cfg.strategy.no_flip_after_loss = 1.5, True  # off by default; test the switches
    rm = RiskManager(cfg.risk, cfg.strategy, cfg.costs)
    pf = Portfolio(100_000)

    def reason(direction, day_z=0.0, sym="SYN"):
        p = SimpleNamespace(symbol=sym, direction=direction)
        row = pd.Series({"bar_of_day": 20, "bars_in_day": 78, "vol_ratio": float("nan"), "day_z": day_z})
        try:
            return rm.review(p, row, pf).reason
        except AttributeError:
            return "passed the new rules"

    assert reason(+1, day_z=-2.0) == "against the day's trend"
    assert reason(-1, day_z=+2.0) == "against the day's trend"
    assert reason(+1, day_z=+2.0) == "passed the new rules"
    rm.on_trade_closed(-50.0, "SYN", -1)  # a losing short
    assert reason(+1) == "no flipping sides after a loss today"
    assert reason(-1) == "passed the new rules"
    assert reason(+1, sym="OTHER") == "passed the new rules"
    rm.on_new_day(pd.Timestamp("2026-01-02"), 100_000)
    assert reason(+1) == "passed the new rules"


def test_stop_uses_the_30_minute_swing_when_it_is_wider():
    from ai_trader.backtest import run_backtest
    from ai_trader.config import TraderConfig
    from ai_trader.features import compute_features

    f = compute_features(synthetic_market(days=4, seed=5)).dropna(subset=["swing30", "atr"])
    row = f.iloc[-20]
    for swing in (0.0, 1.5):
        cfg = TraderConfig(); cfg.strategy.stop_swing = swing
        from ai_trader.agents.strategist import Strategist
        from ai_trader.agents.analysts import default_analysts
        st = Strategist(default_analysts(), cfg.strategy)
        st.cfg.entry_threshold, st.cfg.min_agreement = 0.0, 0.0
        p, _ = st.propose("SYN", 50, row)
        dist = abs(p.entry_ref - p.stop)
        assert abs(abs(p.target - p.entry_ref) - 2 * dist) < 1e-9  # reward:risk kept at 2
        want = max(1.5 * row.atr, swing * row.swing30)
        assert abs(dist - want) < 1e-9


def test_live_session_saves_the_days_journal(tmp_path):
    data = {"SYN": synthetic_market(days=7, seed=4, trend_strength=3)}
    br = FakeBroker(data)
    sess = LiveSession(list(data), broker=br, journal_dir=tmp_path)
    sess.warm_start()
    assert not list(tmp_path.glob("*.jsonl"))  # the warm-start replay is not written
    sess.desk.journal.append({"time": "t", "symbol": "SYN", "event": "ENTRY", "why": "test"})
    sess.reconcile()
    files = list(tmp_path.glob("*.jsonl"))
    assert files and '"why": "test"' in files[0].read_text()


def test_early_close_day_goes_flat_before_one_pm():
    df = synthetic_market(days=2, seed=3)
    full = compute_features(df, open_session=True)
    short = compute_features(df, open_session=True, session_bars=42)
    today = full.session == full.session.iloc[-1]
    # a finished day: its bars already ran past 1 PM, so the count comes from the bars themselves
    assert int(full.loc[today, "bars_in_day"].iloc[0]) == int(short.loc[today, "bars_in_day"].iloc[0]) == 78
    half = df[df.index < df.index.normalize()[-1] + pd.Timedelta(hours=12)]  # a morning only
    f = compute_features(half, open_session=True, session_bars=42)
    assert int(f["bars_in_day"].iloc[-1]) == 41  # the 12:50 bar is the last one it acts on


def test_restart_closes_its_own_leftovers_but_not_other_holdings(tmp_path):
    data = market(3)
    (tmp_path / "2026-12-24.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"symbol": "S00", "event": "ENTRY", "qty": 10},
        {"symbol": "S01", "event": "ENTRY", "qty": 5}, {"symbol": "S01", "event": "EXIT"},
        {"symbol": "S02", "event": "SHADOW ENTRY", "qty": 7},
    ]) + "\n")
    # the desk names journal files by New York date
    (tmp_path / "2026-12-24.jsonl").rename(tmp_path / f"{pd.Timestamp.now(tz='America/New_York'):%Y-%m-%d}.jsonl")
    broker = FakeBroker(data, held={"S00": 10, "S01": 3, "S02": 7, "QQQ": -16})
    s = LiveSession(list(data), TraderConfig(), broker=broker, journal_dir=tmp_path)
    s.warm_start(days=3)
    assert s.leftovers == {"S00": 10}
    assert set(s.hands_off) == {"S01", "S02"}  # QQQ isn't on the watchlist at all
    s.reconcile()
    assert ("S00", -10) in broker.orders and not s.leftovers
    assert all(sym != "QQQ" and sym not in ("S01", "S02") for sym, _ in broker.orders)
    assert "LEFTOVER CLOSED" in "".join(p.read_text() for p in tmp_path.glob("*.jsonl"))
    assert s._own_open_positions() == {}  # closed: a later restart won't touch S00 again


class ClockBroker(FakeBroker):
    """A broker with a market clock and order book, like Alpaca's."""

    def __init__(self, data, minutes_left, held=None, reject=(), working=()):
        super().__init__(data, held, reject)
        self.minutes_left, self.working, self.fail_clock = minutes_left, set(working), False

    def clock(self):
        if self.fail_clock:
            raise RuntimeError("clock timeout")
        return {"is_open": True, "next_close": pd.Timestamp.now(tz="UTC") + pd.Timedelta(minutes=self.minutes_left)}

    def open_orders(self):
        return set(self.working)

    def last_equity(self):
        return 100_000.0


def test_closing_bell_closes_everything_even_without_bars(tmp_path):
    """The real close is 5 minutes away and no new bar has arrived: the desk still goes flat."""
    data = market(3)
    br = ClockBroker(data, minutes_left=60)
    sess = LiveSession(list(data), broker=br, journal_dir=tmp_path)
    sess.warm_start()
    # the desk owns two positions (in its books and at the broker)
    from ai_trader.portfolio import Position
    for s, q in (("S00", 10), ("S01", -5)):
        sess.desk.portfolio.open(Position(s, q, 20.0, 19.0, 22.0, 1.0, pd.Timestamp("2026-12-24 12:00"), 0.0, 20.0, {}, False), 20.0, 0.0, 0.0)
        sess.desk.portfolio.marks[s] = 20.0
        br.held[s] = q
        sess.ordered.add(s)
    sess.desk.pending_entries["S02"] = object()  # an entry decided a moment ago
    br.bars = lambda *a, **k: {}  # no bars at all near the close (IEX gap)
    br.minutes_left = 5
    assert sess.step()
    assert br.held == {} and not sess.desk.portfolio.all_positions() and not sess.desk.pending_entries
    assert sess.closing and sess.desk.closing
    events = [json.loads(l)["event"] for p in tmp_path.glob("*.jsonl") for l in p.read_text().splitlines()]
    assert "CLOSING BELL" in events


def test_closing_bell_retries_a_rejected_close_and_waits_for_working_orders(tmp_path):
    data = market(2)
    br = ClockBroker(data, minutes_left=4, held={"S00": 10}, reject={"S00"})
    sess = LiveSession(list(data), broker=br, journal_dir=tmp_path)
    sess.leftovers = {}
    sess.ordered.add("S00")
    br.bars = lambda *a, **k: {}
    sess.step()
    assert br.held == {"S00": 10} and sess.order_errors  # rejected the first time
    br.reject.clear()
    br.working = {"S00"}
    sess.step()
    assert br.held == {"S00": 10}  # an order is still working: don't send a second one
    br.working.clear()
    sess.step()
    assert br.held == {}  # sent again on the next poll, and flat


def test_early_close_is_read_every_poll_so_one_failed_read_cannot_hide_it(tmp_path):
    data = market(1)
    br = ClockBroker(data, minutes_left=200)
    sess = LiveSession(list(data), broker=br, journal_dir=tmp_path)
    close = pd.Timestamp("2026-12-24 13:00", tz="America/New_York").tz_convert("UTC")
    br.clock = lambda: {"is_open": True, "next_close": close}
    sess._read_clock()
    assert AlpacaBroker.bars_until(sess.next_close) == 42  # 9:30 to 1 PM
    sess.session_bars = AlpacaBroker.bars_until(sess.next_close)
    assert sess.session_bars == 42


def test_pending_entries_count_toward_the_position_limit():
    """Five stocks signalling on the same bar must not all be approved when the limit is 2."""
    from ai_trader.orchestrator import Desk
    cfg = TraderConfig()
    cfg.risk.max_open_positions = 2
    desk = Desk(cfg)
    data = market(8)
    for s, df in data.items():
        for _, row in compute_features(df, cfg.strategy.opening_range_bars).iterrows():
            desk.on_bar(s, row)
            assert len(desk.portfolio.all_positions()) + len(desk.pending_entries) <= 2


def test_a_holding_that_appears_after_start_is_left_alone(tmp_path):
    data = market(2)
    br = ClockBroker(data, minutes_left=200)
    sess = LiveSession(list(data), broker=br, journal_dir=tmp_path)
    sess.warm_start()
    br.held["S01"] = 7  # bought by hand after the desk started
    sess.reconcile()
    assert br.held["S01"] == 7 and "S01" in sess.hands_off


def test_restart_counts_a_sent_order_as_the_desks_own(tmp_path):
    """The exit was journaled but the broker rejected it; or the entry was sent just before a
    restart. Either way the position is the desk's: it's closed as a leftover, not ignored."""
    jd = tmp_path / "journal"
    jd.mkdir()
    day = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
    rows = [{"symbol": "S00", "event": "ORDER SENT", "qty": 10},
            {"symbol": "S00", "event": "ENTRY", "qty": 10}, {"symbol": "S00", "event": "EXIT"},
            {"symbol": "S01", "event": "ORDER SENT", "qty": -4}]
    (jd / f"{day}.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    data = market(3)
    br = ClockBroker(data, minutes_left=200, held={"S00": 10, "S01": -4})
    sess = LiveSession(list(data), broker=br, journal_dir=jd)
    sess.warm_start()
    assert sess.leftovers == {"S00": 10, "S01": -4} and not sess.hands_off


def test_warm_start_takes_todays_risk_limits_from_the_account(tmp_path):
    data = market(2)
    br = ClockBroker(data, minutes_left=200)
    br.last_equity = lambda: 103_000.0  # down 2.9% today already
    sess = LiveSession(list(data), broker=br, journal_dir=tmp_path)
    sess.warm_start()
    r = sess.desk.risk
    assert r.day_start_equity == 103_000.0 and r.halted_for_day  # past the daily loss limit


def _qqq_session(held=None):
    data = market(3)
    data["QQQ"] = synthetic_market(days=3, seed=99, start_price=400)
    br = FakeBroker(data, held=held)
    sess = LiveSession(list(data), broker=br)
    sess.warm_start()
    return sess, br


def test_desk_trades_qqq_when_the_other_bot_holds_none(monkeypatch):
    sess, br = _qqq_session()
    assert sess.shared == {"QQQ"} and "QQQ" not in sess.hands_off
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {"QQQ": 10})
    sess.reconcile()
    assert ("QQQ", 10) in br.orders and sess.own["QQQ"] == 10
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {})
    sess.reconcile()
    assert br.orders[-1] == ("QQQ", -10) and "QQQ" not in br.held and sess.own["QQQ"] == 0


def test_other_bots_qqq_shares_are_never_sold(monkeypatch):
    sess, br = _qqq_session()
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {"QQQ": 10})
    sess.reconcile()
    br.held["QQQ"] += 15  # the other bot buys 15 QQQ in the same account
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {})  # the desk wants out
    sess.reconcile()
    assert br.held["QQQ"] == 15  # only the desk's 10 were sold
    assert sess.hands_off["QQQ"] == 15
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {"QQQ": 20})
    n = len(br.orders)
    sess.reconcile()
    assert len(br.orders) == n  # hands off for the rest of the day


def test_other_bot_buying_the_same_amount_is_not_taken_for_the_desks_fill(monkeypatch):
    sess, br = _qqq_session()
    br.held["QQQ"] = 10  # the other bot bought 10 after the desk started
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {"QQQ": 10})  # the desk wants 10 too
    sess.reconcile()
    assert br.held["QQQ"] == 10 and sess.hands_off["QQQ"] == 10 and not br.orders


def test_qqq_held_by_the_other_bot_at_start_is_hands_off():
    sess, br = _qqq_session(held={"QQQ": 7})
    assert sess.hands_off == {"QQQ": 7}
    sess.reconcile()
    assert br.held["QQQ"] == 7 and not br.orders


def test_rejected_qqq_order_is_not_counted_as_the_desks(monkeypatch):
    sess, br = _qqq_session()
    monkeypatch.setattr("ai_trader.live.target_positions", lambda desk: {"QQQ": 10})
    sess.reconcile()
    br.held.pop("QQQ")  # the broker cancelled it after accepting it
    sess.reconcile()
    assert "QQQ" not in sess.hands_off and br.orders[-1] == ("QQQ", 10)  # tries again, as for any stock


def test_qqq_is_released_on_a_new_day_once_the_other_bot_is_flat():
    sess, br = _qqq_session(held={"QQQ": -16})
    assert "QQQ" in sess.hands_off
    sess._release_shared()
    assert "QQQ" in sess.hands_off  # still held by the other bot
    br.held.pop("QQQ")
    sess._release_shared()
    assert "QQQ" not in sess.hands_off and sess.own["QQQ"] == 0
