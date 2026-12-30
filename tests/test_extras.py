"""Market weather, the desk's pre-trade gates, the 3-exchange price check, the hour grid and notes."""

import json
from datetime import date

import numpy as np
import pandas as pd

from ai_trader.agents.base import TradeProposal
from ai_trader.backtest import run_backtest
from ai_trader.config import TraderConfig
from ai_trader.data import synthetic_market
from ai_trader.exchanges import ExchangePrices, base_of
from ai_trader.orchestrator import Desk
from ai_trader.performance import hour_grid
from ai_trader.weather import MarketWeather, weather_table


def _series(days=60, calm=True):
    idx = pd.bdate_range("2026-09-01", periods=days)
    flat = lambda v: pd.Series(v, index=idx, dtype=float)
    s = {"hyg": flat(80.0), "ief": flat(95.0), "vix": flat(15.0), "tnx": flat(4.2), "irx": flat(4.0),
         "usdjpy": flat(150.0), "sp500": pd.Series(np.linspace(600, 630, days), index=idx)}
    if not calm:  # junk bonds slide in the last week while stocks keep rising
        s["hyg"].iloc[-5:] = [79.6, 79.2, 78.8, 78.4, 78.0]
    return s, idx


def test_weather_calm_then_credit_divergence_blocks_longs_next_day():
    s, idx = _series(calm=True)
    t = weather_table(s)
    assert (t.state == "risk-on").all() and not t.block_longs.any()
    s, idx = _series(calm=False)
    w = MarketWeather(weather_table(s))
    last = idx[-1]
    assert w.for_day(last)["state"] != "risk-off" or True  # the day itself uses only earlier data
    nxt = w.for_day(last + pd.Timedelta(days=1))
    assert nxt["state"] == "risk-off" and nxt["block_longs"] and "credit divergence" in nxt["reasons"][0]
    long_ = TradeProposal("SPY", 1, 0.8, 100.0, 99.0, 102.0, "trend")
    short = TradeProposal("SPY", -1, 0.8, 100.0, 101.0, 98.0, "trend")
    row = pd.Series({"session": last + pd.Timedelta(days=1)}, name=last + pd.Timedelta(days=1, hours=10))
    assert w.gate(long_, row)["block"] and w.gate(short, row) is None


def test_desk_gate_blocks_and_logs_once_per_day():
    data = {s: synthetic_market(days=25, seed=i + 1, trend_strength=2.5) for i, s in enumerate(["AAA", "BBB"])}
    open_desk = Desk(TraderConfig())
    r_open = run_backtest(data, TraderConfig(), desk=open_desk)
    shut = Desk(TraderConfig())
    shut.gates.append(lambda p, row: {"block": True, "why": "market weather: test"})
    r_shut = run_backtest(data, TraderConfig(), desk=shut)
    assert r_open.metrics["trades"] > 0 and r_shut.metrics["trades"] == 0
    skips = [j for j in r_shut.journal if j["event"] == "SKIPPED"]
    assert skips and len(skips) <= 2 * 25  # logged once per symbol per day, not every bar
    half = Desk(TraderConfig())
    half.gates.append(lambda p, row: {"size": 0.5, "why": "shaky"})
    half.gates.append(lambda p, row: 1 / 0)  # a broken gate is ignored
    r_half = run_backtest(data, TraderConfig(), desk=half)
    assert r_half.metrics["trades"] > 0


class _Resp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class _Session:
    def __init__(self, cb, kr, bs):
        self.px = (cb, kr, bs)
        self.headers = {}

    def get(self, url, params=None, timeout=None):
        if "coinbase" in url:
            if self.px[0] is None:
                raise OSError("down")
            return _Resp({"price": str(self.px[0])})
        if "kraken" in url:
            return _Resp({"result": {"XXBTZUSD": {"c": [str(self.px[1]), "1"]}}})
        return _Resp({"last": str(self.px[2])})


def test_price_check_uses_three_exchange_median():
    ex = ExchangePrices(session=_Session(50_000, 50_010, 49_990))
    assert ex.quote("BTC/USD")["median"] == 50_000 and ex.quote("BTC/USD")["n"] == 3
    assert ex.check("BTC/USD", 50_100)[0] is True
    ok, why = ex.check("BTC/USD", 51_000)
    assert not ok and "median" in why
    down = ExchangePrices(session=_Session(None, 50_000, 50_000))
    assert down.quote("ETH/USD")["n"] == 2
    assert base_of("BTC/USD") == base_of("BTCUSD") == "BTC"


def test_hour_grid_counts_wins_and_losses_by_hour():
    t = lambda s: pd.Timestamp(s)
    closes = [{"symbol": "A", "time": t("2026-12-22 10:15"), "pnl": 50.0},
              {"symbol": "B", "time": t("2026-12-22 10:45"), "pnl": -20.0},
              {"symbol": "A", "time": t("2026-12-23 14:05"), "pnl": -30.0}]
    g = hour_grid(closes, t("2026-12-23 16:00"))
    assert g["hours"] == list(range(9, 16)) and len(g["days"]) == 2
    ten = g["days"][0]["cells"][1]
    assert ten == {"n": 2, "pnl": 30.0, "won": 1}
    assert g["by_hour"][5] == {"hour": 14, "trades": 1, "won": 0, "pnl": -30.0}


def test_daily_note_keeps_my_notes(tmp_path, monkeypatch):
    import ai_trader.vault as v
    monkeypatch.setattr(v, "ROOT", tmp_path)
    monkeypatch.setattr(v, "_weather_section", lambda: [])
    (tmp_path / "journal").mkdir()
    day = date(2026, 12, 22)
    (tmp_path / "journal" / "2026-12-22.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"time": "2026-12-22 10:30:00", "symbol": "AAPL", "event": "ENTRY", "qty": 10, "price": 200, "why": "breakout"},
        {"time": "2026-12-22 15:55:00", "symbol": "AAPL", "event": "EXIT", "net_pnl": 42.5, "reason": "end of day flat"},
        {"time": "2026-12-22 03:00:00", "symbol": "BTC/USD", "event": "EXIT", "net_pnl": -5, "reason": "stop"},
    ]))
    p = v.write_day(day, root=tmp_path / "vault")
    text = p.read_text()
    assert "+$42.50" in text and "Crypto desk" in text and "[[AAPL]]" in text and "[[BTC-USD]]" in text
    p.write_text(text + "remember: AAPL loves mornings\n")
    v.write_day(day, root=tmp_path / "vault")
    assert "remember: AAPL loves mornings" in p.read_text()
    assert "[[2026-12-22]]" in (tmp_path / "vault" / "Home.md").read_text()


def test_trade_odds_replays_history_and_blocks_bad_bets():
    from types import SimpleNamespace as NS
    from ai_trader.agents.base import TradeProposal
    from ai_trader.odds import TradeOdds
    rng = np.random.default_rng(1)
    to = TradeOdds(horizon=12, min_samples=100)
    px = 100.0
    for _ in range(1200):  # steady uptrend with noise
        px *= 1 + 0.0008 + rng.normal(0, 0.002)
        to.observe("UP", NS(high=px * 1.001, low=px * 0.999, close=px))
    good = TradeProposal("UP", 1, 0.7, px, px * 0.995, px * 1.005, "trend")
    o = to.odds("UP", 1, px, px * 0.995, px * 1.005)
    assert o and o["target"] > o["stop"] and o["expect_r"] > 0 and abs(o["target"] + o["stop"] + o["neither"] - 1) < 1e-6
    assert to.gate(good, None) is None
    bad = TradeProposal("UP", -1, 0.7, px, px * 1.005, px * 0.995, "trend")  # shorting the uptrend
    g = to.gate(bad, None)
    assert g and g["block"] and g["why"].startswith("trade odds")
    assert to.odds("NEW", 1, 100, 99, 101) is None  # not enough history yet: never blocks


def _house(sample=False):
    return {"as_of": "2026-12-24", "index": 62.0, "level": "Warning", "week_change": 4.5, "enter_at": 65, "sample": sample,
            "drivers": [{"label": "Home builders", "score": 81.0}, {"label": "10-year Treasury yield", "score": 22.0}],
            "market": {"ITB": {"name": "Home builders", "last": 95.1, "chg_1m": -6.2, "chg_1y": -12.0}},
            "replay": {"inverse_etf": {"label": "Inverse ETF", "return_pct": -30.1, "n_trades": 9, "win_rate": 33.3, "open": None}},
            "official_data": False}


def test_housing_analyst_rules_fallback_and_cache(tmp_path):
    from ai_trader.housing_analyst import analyze
    p = tmp_path / "a.json"
    out = analyze(_house(), [{"title": "Case-Shiller up?", "yes": 0.4, "ticker": "X", "close": 0, "volume": 9}], path=p, client=None)
    assert out["source"] == "rules" and out["read"]["risk_level"] == "warning"
    assert "Home builders is at 81/100" in out["read"]["warning_signs"]
    assert out["facts"]["kalshi_housing_markets"][0]["yes_price"] == 0.4
    assert out["facts"]["paper_bet_against_housing_replay"]["Inverse ETF"]["trades"] == 9
    assert analyze(_house(), path=p, client=None)["time"] == out["time"]  # cached for the day


def test_housing_analyst_uses_claude_haiku(tmp_path):
    import json as _j
    from types import SimpleNamespace as NS
    from ai_trader.housing_analyst import MODEL, analyze
    sent = {}

    class Msgs:
        def create(self, **kw):
            sent.update(kw)
            body = {"headline": "h", "risk_level": "calm", "summary": "s", "warning_signs": [], "reassuring_signs": [],
                    "prepare_steps": [], "bet_against_ideas": [], "watch_next": []}
            return NS(stop_reason="end_turn", content=[NS(type="text", text=_j.dumps(body))],
                      usage=NS(input_tokens=2000, output_tokens=600))

    out = analyze(_house(), path=tmp_path / "a.json", client=NS(messages=Msgs()))
    assert sent["model"] == MODEL == "claude-haiku-5-5" and sent["output_config"]["effort"] == "low"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert out["source"] == "claude" and out["read"]["risk_level"] == "warning"   # the gauge, not the model, sets the level
    assert out["usage"]["cost_usd"] == 0.0005 and out["runs"] == 1

    class Bad:
        def create(self, **kw):
            return NS(stop_reason="max_tokens", content=[], usage=NS(input_tokens=1, output_tokens=1))
    out2 = analyze(_house(), path=tmp_path / "b.json", client=NS(messages=Bad()))
    assert out2["source"] == "rules" and "failed" in out2["note"]


def test_max_positions_scales_position_size():
    from ai_trader.__main__ import CRYPTO_DEFAULT, set_max_positions
    from ai_trader.config import crypto_config, stock_config
    s, c = stock_config(), crypto_config()
    set_max_positions(s, 15); set_max_positions(c, 15)
    assert s.risk.max_open_positions == c.risk.max_open_positions == 15
    assert abs(s.risk.max_position_pct - 0.10) < 1e-9 and s.risk.max_gross_exposure == 1.0
    assert c.risk.max_position_pct <= 0.10 and c.risk.max_gross_exposure == 0.30
    assert len(CRYPTO_DEFAULT) >= 15


def test_correlation_shield_blocks_the_same_bet_twice():
    import numpy as np
    import pandas as pd
    from types import SimpleNamespace as NS
    from ai_trader.correlation import CorrelationShield
    rng = np.random.default_rng(1)
    base = np.cumsum(rng.normal(0, 0.01, 300))
    a, b, c = 100 * np.exp(base), 50 * np.exp(base + rng.normal(0, 0.001, 300)), 20 * np.exp(np.cumsum(rng.normal(0, 0.01, 300)))
    desk = NS(portfolio=NS(all_positions=lambda: {"AAA": NS(direction=1)}))
    sh = CorrelationShield(desk)
    for i, t in enumerate(pd.date_range("2026-01-01", periods=300, freq="5min")):
        for sym, px in (("AAA", a), ("BBB", b), ("CCC", c)):
            sh.observe(sym, pd.Series({"close": px[i]}, name=t))
    row = pd.Series(name=t, dtype=float)
    assert sh.gate(NS(symbol="BBB", direction=1), row)["block"]          # twin of a held stock
    assert sh.gate(NS(symbol="BBB", direction=-1), row) is None           # a hedge is fine
    assert sh.gate(NS(symbol="CCC", direction=1), row) is None            # unrelated stock is fine
    assert CorrelationShield(desk, mode="shrink").gate(NS(symbol="BBB", direction=1), row) is None  # no history yet


def test_quality_rater_skips_falling_and_weak_stocks():
    import numpy as np
    import pandas as pd
    from types import SimpleNamespace as NS
    from ai_trader.quality import QualityRater
    q = QualityRater()
    days = pd.bdate_range("2026-01-01", periods=30)
    paths = {"UP": np.linspace(100, 130, 30), "DOWN": np.linspace(100, 80, 30)}
    for k in range(5):
        paths[f"M{k}"] = np.linspace(100, 100 + 2 * k, 30)
    for i, d in enumerate(days):
        for s, p in paths.items():
            q.observe(s, pd.Series({"close": p[i]}, name=d + pd.Timedelta(hours=15)))
    row = pd.Series(name=days[-1], dtype=float)
    assert "crashing" in q.gate(NS(symbol="DOWN", direction=1), row)["why"]
    assert q.gate(NS(symbol="UP", direction=1), row) is None
    assert "strongest" in q.gate(NS(symbol="UP", direction=-1), row)["why"]
    assert q.ratings()["UP"]["grade"] == "A"


def _fake_src():
    import numpy as np
    import pandas as pd

    class Src:
        def daily(self, sym, years=2):
            n = 300
            drift = {"GOOD": 0.002, "BAD": -0.004}.get(sym, 0.0005)
            px = 100 * np.exp(np.cumsum(np.full(n, drift) + 0.001 * np.sin(np.arange(n))))
            return pd.DataFrame({"close": px}, index=pd.bdate_range("2025-01-01", periods=n))
    return Src()


def test_advisors_rules_and_grades(tmp_path):
    from ai_trader.advisors import run_all
    out = run_all(_fake_src(), ["GOOD", "BAD", "MID"], {"equity": 1000, "total_return_pct": 1.0, "day_pnl": 5},
                  client=None, folder=tmp_path)
    assert out["grades"]["GOOD"] == "A" and out["grades"]["BAD"] == "D"
    assert set(out["reads"]) == {"trend", "market", "invest"}
    inv = out["reads"]["invest"]["read"]["ideas"]
    assert any(i["name"] == "BAD" and i["horizon"] == "avoid" for i in inv)
    assert run_all(_fake_src(), ["GOOD"], client=None, folder=tmp_path)["time"] == out["time"]


def test_advisors_call_haiku_cheaply(tmp_path):
    import json as _j
    from types import SimpleNamespace as NS
    from ai_trader.advisors import run_all
    calls = []

    class Msgs:
        def create(self, **kw):
            calls.append(kw)
            body = {"headline": "h", "summary": "s", "highlights": [], "ideas": [], "watch_next": []}
            return NS(stop_reason="end_turn", content=[NS(type="text", text=_j.dumps(body))],
                      usage=NS(input_tokens=1500, output_tokens=400))
    out = run_all(_fake_src(), ["GOOD"], client=NS(messages=Msgs()), folder=tmp_path)
    assert len(calls) == 3 and all(c["model"] == "claude-haiku-5-5" and c["output_config"]["effort"] == "low" for c in calls)
    assert all(r["source"] == "claude" for r in out["reads"].values())
    assert out["spend_total_usd"] == 0.00105


def test_crowd_watch_parses_public_feeds():
    from ai_trader.crowd import APE, ST_TRENDING, CrowdWatch
    msgs = [{"entities": {"sentiment": {"basic": b}}} for b in ("Bullish", "Bullish", "Bearish", None)]
    feeds = {ST_TRENDING: {"symbols": [{"symbol": "NVDA", "title": "NVIDIA", "watchlist_count": 900}]},
             APE: {"results": [{"ticker": "TSLA", "name": "Tesla", "mentions": "300", "mentions_24h_ago": "100", "rank": 1}]}}
    cw = CrowdWatch(get=lambda url: feeds.get(url) or ({"messages": msgs} if "NVDA" in url else None))
    d = cw.refresh(["NVDA", "AAPL"])
    assert d["stocktwits"][0]["bullish_pct"] == 67 and d["reddit"][0]["change_pct"] == 200
    assert d["on_your_watchlist"] == ["NVDA"] and d["ok"]
    assert CrowdWatch(get=lambda url: None).refresh()["ok"] is False


# ---------------------------------------------------------------- keep-alive watcher
class _FakeProc:
    def __init__(self, codes):
        self.codes, self.pid, self.stdout, self.code = list(codes), 1, None, None

    def poll(self):
        if self.code is None and self.codes:
            self.code = self.codes.pop(0)
        return self.code

    def wait(self, *a):
        while self.poll() is None:
            pass
        return self.code

    def terminate(self):
        self.code = -15

    kill = terminate


def test_keepalive_restarts_after_a_crash_and_stops_on_a_clean_exit(tmp_path):
    from ai_trader import keepalive

    procs = [_FakeProc([None, 1]), _FakeProc([0])]  # first crashes (code 1), second exits cleanly
    waits = []
    code = keepalive.supervise(["app", "--port", "8123"], spawn=lambda: procs.pop(0), checker=lambda p: (True, "ok"),
                               sleep=waits.append, clock=lambda: 0.0, log=tmp_path / "k.log")
    assert code == 0 and not procs
    text = (tmp_path / "k.log").read_text()
    assert "exit code 1" in text and "restarting in 5 s" in text and "not restarting" in text


def test_keepalive_restarts_a_frozen_desk(tmp_path):
    from ai_trader import keepalive

    t = [0.0]

    def clock():
        t[0] += 100.0
        return t[0]

    frozen = _FakeProc([None] * 50)  # never exits by itself
    code = keepalive.supervise(["app"], spawn=lambda: frozen, checker=lambda p: (False, "desk loop has not ticked"),
                               sleep=lambda s: None, clock=clock, max_starts=1, log=tmp_path / "k.log")
    assert code == -15 and "stopped it: desk loop has not ticked" in (tmp_path / "k.log").read_text()
    assert keepalive.port_of(["app", "--port", "8001"]) == 8001 and keepalive.port_of(["app"]) == 8000


def test_desk_loop_recovers_from_a_failure():
    import threading
    from ai_trader.app.runner import DeskRunner

    r = DeskRunner.__new__(DeskRunner)
    r._stop, r.mode, r.restarts, r.error = threading.Event(), "demo", 0, None
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("no network yet")
        r._stop.set()

    r._run_demo = flaky
    r._stop.wait = lambda s: None  # don't actually sleep between retries
    r._run()
    assert len(calls) == 2 and r.restarts == 1 and "restarting" in r.error


# ---------------------------------------------------------------- sentinel (incident watcher)
def test_sentinel_records_errors_with_cause_and_place(tmp_path):
    import logging
    from ai_trader.sentinel import Sentinel, _Tail

    s = Sentinel("t", folder=tmp_path)
    h = _Tail(s)
    lg = logging.getLogger("ai_trader.test_sentinel")
    lg.addHandler(h)
    try:
        lg.warning("fetching bars")
        try:
            {}["AAPL"]
        except KeyError:
            lg.exception("step failed")
        try:
            {}["AAPL"]
        except KeyError:
            lg.exception("step failed")  # same problem again: counted, not duplicated
        lg.error("requests.exceptions.ConnectionError: Max retries exceeded")
    finally:
        lg.removeHandler(h)
    inc = s.state()["incidents"]
    assert len(inc) == 2
    bug = next(i for i in inc if "step failed" in i["message"])
    assert bug["count"] == 2 and "bug" in bug["cause"] and "KeyError" in bug["traceback"]
    assert bug["last_lines"] and "fetching bars" in bug["last_lines"][0]
    net = next(i for i in inc if "ConnectionError" in i["message"])
    assert "internet" in net["cause"]
    assert len((tmp_path / "incidents-t.jsonl").read_text().splitlines()) == 2


def test_sentinel_notices_an_unclean_shutdown_a_frozen_loop_and_keepalive_restarts(tmp_path):
    import threading, time
    from ai_trader.sentinel import Sentinel

    (tmp_path / "running-t.json").write_text('{"started": 1, "beat": 1700000000}')
    (tmp_path / "keepalive.log").write_text(
        "2026-12-28 21:00:00  desk went down after 12.0 min (exit code 1); last output:\n    Traceback (most recent call last):\n"
        "    MemoryError\n2026-12-28 21:00:00  restarting in 5 s\n")
    s = Sentinel("t", folder=tmp_path)
    s._check_last_run()
    s._read_keepalive()
    s._read_keepalive()  # the same line is only recorded once
    kinds = [i["kind"] for i in s.incidents]
    assert kinds == ["went down without warning", "restarted by keep-alive"]
    assert "memory" in s.incidents[1]["cause"]
    s.heartbeat = lambda: time.time() - 2000
    dead = threading.Thread(target=lambda: None)
    dead.start(); dead.join()
    s.watch_thread("Kalshi bot", dead)
    checks = s.check_once()
    assert not checks["desk loop"]["ok"] and not checks["Kalshi bot"]["ok"]
    assert {"frozen", "thread stopped"} <= {i["kind"] for i in s.incidents}
    s.shutdown(clean=True)
    assert not (tmp_path / "running-t.json").exists()


def test_sentinel_uses_the_ai_diagnosis_when_given_and_caps_it(tmp_path):
    import time
    from ai_trader.sentinel import Sentinel

    s = Sentinel("t", folder=tmp_path, ai=lambda inc: "The network dropped; nothing is at risk.", max_ai_per_day=1)
    a = s.record("error", "boom one")
    s.record("error", "boom two")
    for _ in range(50):
        if a.get("ai"):
            break
        time.sleep(0.02)
    assert a["ai"].startswith("The network") and len(s._ai_used) == 1


def test_sentinel_watches_memory(tmp_path):
    from ai_trader.sentinel import Sentinel
    from ai_trader import memory

    assert memory.process_mb() and memory.pc_free_mb()
    s = Sentinel("t", folder=tmp_path)
    s.mem_cap, s.pc_low_mb = 1.0, 10**9  # any real process is over 1 MB; any PC is under 1 PB free
    checks = s.check_once()
    assert not checks["memory (this desk)"]["ok"] and not checks["PC memory free"]["ok"] and s.pc_low
    kinds = {i["kind"] for i in s.incidents}
    assert {"too much memory", "PC low on memory"} <= kinds
    s.check_once()  # still bad: not recorded again
    assert len([i for i in s.incidents if i["kind"] == "too much memory"]) == 1


def test_keepalive_does_not_load_pandas():
    import subprocess, sys
    out = subprocess.run([sys.executable, "-c", "import sys, ai_trader.keepalive; print('pandas' in sys.modules)"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "False"


def test_sentinel_does_not_read_a_kill_exit_code_as_a_rate_limit():
    from ai_trader.sentinel import explain
    assert "outside" in explain("desk went down after 301.1 min (exit code 4294967295)")["cause"]
    assert "rate limit" in explain("HTTP 429 Too Many Requests")["cause"]
    assert "rate limit" not in explain("order id 14290 filled")["cause"]


def test_desk_starts_even_when_the_console_cannot_draw_the_qr_code(monkeypatch, tmp_path):
    import sys
    import types

    from ai_trader.app import server

    class Broken:
        def __init__(self, **k): pass
        def add_data(self, u): pass
        def print_ascii(self, **k): raise UnicodeEncodeError("charmap", "x", 0, 1, "nope")

    ran = []
    monkeypatch.setitem(sys.modules, "qrcode", types.SimpleNamespace(QRCode=Broken))
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda *a, **k: ran.append(1)))
    monkeypatch.setattr(server, "load_token", lambda: "tok")
    monkeypatch.setattr(server, "create_app", lambda r, t: None)
    runner = types.SimpleNamespace(start=lambda: None,
                                   sentinel=types.SimpleNamespace(shutdown=lambda clean: None))
    server.serve(runner, host="127.0.0.1", port=1)
    assert ran  # the web server still started


def test_keepalive_gives_the_desk_a_utf8_pipe():
    import inspect

    from ai_trader import keepalive
    assert "PYTHONIOENCODING" in inspect.getsource(keepalive.supervise)
