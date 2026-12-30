"""Phone app: API auth, risk-reducing controls, and backtest jobs."""

import time

import pandas as pd
import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")
from starlette.testclient import TestClient  # noqa: E402

from ai_trader.app.runner import BacktestJobs, DeskRunner  # noqa: E402
from ai_trader.app.server import create_app  # noqa: E402
from ai_trader.data import synthetic_market  # noqa: E402
from ai_trader.features import compute_features  # noqa: E402

TOKEN = "t0ken"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def feed(runner, days=8, until_positions=False):
    """Drive the runner's desk synchronously (no background thread)."""
    f = compute_features(synthetic_market(days=days, seed=3, trend_strength=3))
    for ts, row in f.iterrows():
        with runner.lock:
            runner.desk.on_bar("SYN0", row)
            runner.desk.mark_equity(ts)
            runner.clock = ts
        if until_positions and runner.desk.portfolio.all_positions():
            return


@pytest.fixture
def runner():
    r = DeskRunner("demo", symbols=["SYN0"])
    r.desk.monitor.live = True  # exercise the real-capital book
    return r


@pytest.fixture
def client(runner):
    return TestClient(create_app(runner, TOKEN))


def test_api_requires_token(client):
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/api/control", json={"action": "flatten"}).status_code == 401
    assert client.get("/api/state", headers=AUTH).status_code == 200


def test_shell_is_public_and_hardened(client):
    for path in ["/", "/sw.js", "/manifest.webmanifest", "/static/app.js", "/static/icons/icon-192.png"]:
        assert client.get(path).status_code == 200, path
    r = client.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer"
    assert client.get("/api/state", headers=AUTH).headers["cache-control"] == "no-store"


def test_snapshot_shape(client, runner):
    feed(runner)
    s = client.get("/api/state", headers=AUTH).json()
    for key in ["equity", "day_pnl", "status", "positions", "monitor", "analysts", "journal", "equity_curve"]:
        assert key in s
    assert s["account"] == "demo" and len(s["equity_curve"]) <= 400


def test_cannot_force_live_from_phone(client, runner):
    runner.desk.monitor.live = False
    r = client.post("/api/control", json={"action": "go_live"}, headers=AUTH)
    assert r.status_code == 400
    client.post("/api/control", json={"action": "allow_live"}, headers=AUTH)
    assert client.get("/api/state", headers=AUTH).json()["status"]["capital"] == "paper"  # monitor still decides


def test_pause_blocks_new_entries(client, runner):
    client.post("/api/control", json={"action": "pause"}, headers=AUTH)
    feed(runner)
    entries = [e for e in runner.desk.journal if e["event"].endswith("ENTRY")]
    assert entries == []


def test_shadow_switch_keeps_capital_out(client, runner):
    client.post("/api/control", json={"action": "paper"}, headers=AUTH)
    feed(runner)
    assert runner.desk.portfolio.trades == [] and runner.desk.portfolio.shadow_trades


def test_flatten_closes_everything_and_pauses(client, runner):
    feed(runner, until_positions=True)
    assert runner.desk.portfolio.all_positions()
    s = client.post("/api/control", json={"action": "flatten"}, headers=AUTH).json()
    assert s["positions"] == [] and s["status"]["paused"] is True
    assert runner.desk.portfolio.equity() == pytest.approx(runner.desk.portfolio.cash)


def test_backtest_job_validates_and_runs():
    jobs = BacktestJobs()
    with pytest.raises(ValueError):
        jobs.start({"days": 10_000})
    jobs.start({"days": 5, "symbols": 1, "trend_strength": 1, "seed": 1})
    with pytest.raises(RuntimeError):
        jobs.start({"days": 5})
    for _ in range(300):
        if jobs.get()["status"] != "running":
            break
        time.sleep(0.1)
    st = jobs.get()
    assert st["status"] == "done", st
    assert "total_return_pct" in st["result"]["metrics"] and st["result"]["equity_curve"]


def test_balances_split_stocks_crypto_kalshi_and_total():
    import types

    from starlette.testclient import TestClient

    from ai_trader.app.runner import DeskRunner
    from ai_trader.app.server import create_app

    r = DeskRunner(mode="demo")
    c = TestClient(create_app(r, "tok"))
    b = c.get("/api/balances", headers={"Authorization": "Bearer tok"}).json()
    assert set(b) >= {"stocks", "crypto", "kalshi", "total", "account"} and b["total"] == b["account"]
    # an Alpaca account holding stocks, crypto and another bot's QQQ, with Kalshi alongside
    broker = types.SimpleNamespace(equity=lambda: 100_000.0, holdings=lambda: [
        {"symbol": "AAPL", "crypto": False, "value": 5_000.0}, {"symbol": "QQQ", "crypto": False, "value": -8_000.0},
        {"symbol": "SOLUSD", "crypto": True, "value": 2_500.0}])
    r.mode, r.account, r._bal_cache = "alpaca", "paper", None
    r.session = types.SimpleNamespace(broker=broker, symbols=["AAPL"], hands_off={"QQQ": -16})
    b = r.balances({"kalshi": {"balance": 1_099.16, "start": 1000.0, "pnl": 99.16, "open_bets": 19}})
    assert b["crypto"]["balance"] == 2_500.0 and b["stocks"]["balance"] == 97_500.0
    assert b["stocks"]["outside"] == ["QQQ"] and b["kalshi"]["balance"] == 1_099.16
    assert b["total"] == 101_099.16
