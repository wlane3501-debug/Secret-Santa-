"""Kalshi bot: fee math, fair odds, scanning, paper betting, settlement and learning, offline."""

import math

from ai_trader.kalshi.bot import KalshiBot
from ai_trader.kalshi.models import MarketCalibration, Platt, crypto_fair, fee, kelly_stake, prob_above
from ai_trader.kalshi.scanner import scan

NOW = 1_800_000_000.0


def mk(ticker, event, yes_bid, yes_ask, close, status="active", strike_type="greater_or_equal", floor=None,
       cap=None, result="", size=500.0, volume=1000.0, sub=""):
    return {"ticker": ticker, "event_ticker": event, "title": "t", "yes_sub_title": sub, "status": status,
            "result": result, "yes_bid_dollars": f"{yes_bid:.4f}", "yes_ask_dollars": f"{yes_ask:.4f}",
            "no_bid_dollars": f"{1 - yes_ask:.4f}", "no_ask_dollars": f"{1 - yes_bid:.4f}",
            "yes_ask_size_fp": str(size), "yes_bid_size_fp": str(size), "volume_fp": str(volume),
            "strike_type": strike_type, "floor_strike": floor, "cap_strike": cap,
            "close_time": __import__("datetime").datetime.fromtimestamp(close, __import__("datetime").timezone.utc)
            .isoformat().replace("+00:00", "Z")}


class FakePrices:
    def __init__(self, px=50_000.0, sd=0.0008):
        self.px, self.sd = px, sd

    def quote(self, sym):
        return {"median": self.px, "feeds": {"coinbase": self.px, "kraken": self.px}, "n": 2}

    def minute_vol(self, sym, minutes=240):
        return self.sd


class FakeAPI:
    def __init__(self):
        self.calls = 0
        self.m15 = []
        self.evs = []
        self.store = {}

    def markets(self, **p):
        if p.get("series_ticker") == "KXBTC15M":
            return self.m15
        if p.get("tickers"):
            return [self.store[t] for t in p["tickers"].split(",") if t in self.store]
        return []

    def market(self, t):
        return self.store.get(t, {})

    def events(self, **p):
        return self.evs


def test_fee_matches_kalshi_schedule():
    assert fee(0.50, 1) == 0.02          # 0.0175 rounds up to 2 cents
    assert fee(0.50, 100) == 1.75
    assert fee(0.10, 10) == 0.07         # 0.063 -> 7 cents
    assert fee(0.50, 100, mult=0.5) == 0.88


def test_fair_odds_behave():
    assert abs(prob_above(100, 100, 0.001, 15) - 0.5) < 1e-9
    assert prob_above(101, 100, 0.001, 15) > 0.9
    above = {"strike_type": "greater", "floor": 50_000, "close": NOW + 3600}
    below = {"strike_type": "less", "cap": 50_000, "close": NOW + 3600}
    assert abs(crypto_fair(above, 50_500, 0.001, NOW) + crypto_fair(below, 50_500, 0.001, NOW) - 1) < 0.02
    rng = {"strike_type": "between", "floor": 49_000, "cap": 51_000, "close": NOW + 3600}
    assert 0 < crypto_fair(rng, 50_000, 0.001, NOW) < 1


def test_kelly_never_bets_without_edge_and_is_capped():
    assert kelly_stake(0.50, 0.52, 1000) == 0
    assert kelly_stake(0.99, 0.10, 1000) == 20.0  # capped at 2% of the bankroll


def test_platt_learns_an_overconfident_model():
    import random
    rnd = random.Random(1)
    pairs = []
    for _ in range(600):
        true = rnd.uniform(0.2, 0.8)
        said = min(0.99, max(0.01, 0.5 + 2 * (true - 0.5)))  # model exaggerates
        pairs.append((said, int(rnd.random() < true)))
    pl = Platt().fit(pairs)
    assert pl.state()["active"] and pl.b < 0.8  # it learned to shrink the model's confidence
    assert abs(pl(0.9) - 0.5) < abs(0.9 - 0.5)


def test_scanner_finds_locked_in_no_bundle_and_ignores_fair_markets():
    ev = {"event_ticker": "KXGAME-1", "series_ticker": "KXGAME", "category": "Sports", "mutually_exclusive": True,
          "title": "Who wins?",
          "markets": [mk("A", "KXGAME-1", 0.50, 0.52, NOW + 7200), mk("B", "KXGAME-1", 0.60, 0.62, NOW + 7200)]}
    # NO on A costs 0.50, NO on B costs 0.40: 0.90 + fees for a guaranteed $1
    opps, stats = scan([ev], NOW, {}, {}, {}, MarketCalibration())
    assert opps and opps[0]["kind"] == "no-bundle" and opps[0]["edge"] > 0.02
    fair = {**ev, "markets": [mk("A", "KXGAME-1", 0.44, 0.46, NOW + 7200), mk("B", "KXGAME-1", 0.54, 0.56, NOW + 7200)]}
    assert scan([fair], NOW, {}, {}, {}, MarketCalibration())[0] == []


def test_scanner_prices_crypto_markets_and_skips_wide_spreads():
    ev = {"event_ticker": "KXBTCD-1", "series_ticker": "KXBTCD", "category": "Crypto", "mutually_exclusive": False,
          "title": "BTC at 5pm?",
          "markets": [mk("T1", "KXBTCD-1", 0.80, 0.82, NOW + 3600, strike_type="greater", floor=49_000),  # cheap: BTC is above
                      mk("T2", "KXBTCD-1", 0.60, 0.80, NOW + 3600, strike_type="greater", floor=49_000),  # spread too wide
                      mk("T3", "KXBTCD-1", 0.10, 0.12, NOW + 3600, strike_type="greater", floor=49_000)]}  # too far from model
    opps, stats = scan([ev], NOW, {"BTC": 50_000}, {"BTC": 0.0008}, {}, MarketCalibration())
    assert [o["ticker"] for o in opps] == ["T1"] and opps[0]["side"] == "yes" and stats["too_far"] == 1


def test_bot_records_15_minute_window_bets_settles_and_learns(tmp_path):
    api, clock = FakeAPI(), [NOW]
    bot = KalshiBot(root=tmp_path, api=api, prices=FakePrices(px=50_300), clock=lambda: clock[0])
    # BTC is above the target but the market is a bit too low on YES: the bot should buy YES.
    api.m15 = [mk("W1", "KXBTC15M-1", 0.78, 0.79, NOW + 500, floor=50_000)]
    bot.step()
    assert bot.live15["status"] == "live" and bot.windows[0]["p_mid"] is None
    bets = bot.book["bets"]
    assert len(bets) == 1 and bets[0]["side"] == "yes" and bets[0]["cost"] <= 0.02 * 1000 + 1
    cash_after_bet = bot.book["cash"]
    clock[0] = NOW + 100  # mid-window: the model's call is recorded
    bot.step()
    assert bot.windows[0]["p_mid"] > 0.5 and len(bot.book["bets"]) == 1  # one bet per window
    clock[0] = NOW + 700  # window closed and Kalshi settled it YES
    api.m15 = []
    api.store["W1"] = mk("W1", "KXBTC15M-1", 0.99, 1.0, NOW + 500, status="finalized", result="yes", floor=50_000)
    bot.last_settle = 0
    bot.step()
    b = bot.book["bets"][0]
    assert b["status"] == "won" and b["payout"] == b["count"] and bot.book["cash"] > cash_after_bet
    assert bot.windows[0]["result"] == "yes" and bot.learn["pairs"]["15m"] == [[bot.windows[0]["p_mid"], 1]]
    st = bot.state()
    assert st["scorecard"]["settled"] == 1 and st["scorecard"]["proven"] is False
    assert st["windows"][0]["called"] is True
    # everything survives a restart
    again = KalshiBot(root=tmp_path, api=api, prices=FakePrices(), clock=lambda: clock[0])
    assert again.book["bets"][0]["status"] == "won" and again.windows[0]["result"] == "yes"


def test_bot_respects_daily_loss_limit(tmp_path):
    bot = KalshiBot(root=tmp_path, api=FakeAPI(), prices=FakePrices(), clock=lambda: NOW)
    bot._roll_day(NOW)
    bot.book["cash"] -= 60  # lost 6% today
    ok, why = bot.can_bet(NOW)
    assert not ok and "daily loss limit" in why


def test_scan_places_bundle_and_settles_it(tmp_path):
    api = FakeAPI()
    bot = KalshiBot(root=tmp_path, api=api, prices=FakePrices(), clock=lambda: NOW)
    api.evs = [{"event_ticker": "KXGAME-1", "series_ticker": "KXGAME", "category": "Sports", "mutually_exclusive": True,
                "title": "Who wins?",
                "markets": [mk("A", "KXGAME-1", 0.50, 0.52, NOW + 7200), mk("B", "KXGAME-1", 0.60, 0.62, NOW + 7200)]}]
    bot.run_scan(NOW)
    b = bot.book["bets"][0]
    assert b["kind"] == "no-bundle" and len(b["legs"]) == 2
    api.store["A"] = mk("A", "KXGAME-1", 1, 1, NOW + 7200, status="finalized", result="yes")
    api.store["B"] = mk("B", "KXGAME-1", 0, 0.01, NOW + 7200, status="finalized", result="no")
    bot.clock = lambda: NOW + 8000
    bot.settle(NOW + 8000)
    b = bot.book["bets"][0]
    assert b["status"] == "won" and math.isclose(b["payout"], b["count"]) and b["pnl"] > 0


class HistoryAPI(FakeAPI):
    """Settled Sports markets where 15c long shots won 40% of the time (underpriced)."""

    def __init__(self, n=200):
        super().__init__()
        self.settled = []
        for i in range(n):
            close = NOW - 86400 - i * 600
            self.settled.append({"event_ticker": f"KXGAME-{i}", "series_ticker": "KXGAME", "category": "Sports",
                                 "markets": [mk(f"G{i}", f"KXGAME-{i}", 0.14, 0.16, close, status="finalized",
                                                result="yes" if i % 5 < 2 else "no")]})
        self.settled.append({"event_ticker": "KXMVE-1", "category": "Sports", "markets": [mk("P1", "KXMVE-1", .1, .2, NOW - 90000, status="finalized", result="yes")]})

    def get(self, path, **p):
        self.calls += 1
        if path == "/events":
            return {"events": self.settled, "cursor": None}
        if path.endswith("/candlesticks"):
            return {"candlesticks": [{"end_period_ts": p["end_ts"], "yes_bid": {"close_dollars": "0.1400"},
                                      "yes_ask": {"close_dollars": "0.1600"}}]}
        return {}

    def candles(self, series, ticker, start, end, period=60):
        return self.get(f"/series/{series}/markets/{ticker}/candlesticks", start_ts=start, end_ts=end)["candlesticks"]


def test_history_study_lets_it_bet_on_any_category(tmp_path):
    api = HistoryAPI()
    bot = KalshiBot(root=tmp_path, api=api, prices=FakePrices(), clock=lambda: NOW)
    st = bot.study_history(NOW)
    assert st["markets"] == 200 and st["categories"] == 1          # parlay skipped
    assert bot.study_history(NOW)["new"] == 0                       # never studies the same market twice
    est, n = bot.calib.estimate("Sports", 0.15)
    assert n == 200 and est > 0.30
    assert any(c["edge"] for c in bot.calib.table())
    ev = {"event_ticker": "KXGAME-X", "series_ticker": "KXGAME", "category": "Sports", "markets": [
        mk("GX", "KXGAME-X", 0.15, 0.16, NOW + 5 * 3600, volume=5000),
        mk("GY", "KXGAME-X", 0.15, 0.16, NOW + 5 * 86400, volume=5000)]}   # too far out: not what it measured
    opps, _ = scan([ev], NOW, {}, {}, {}, bot.calib)
    assert [(o["ticker"], o["side"], o["kind"]) for o in opps] == [("GX", "yes", "calibration")]
    # survives a restart
    again = KalshiBot(root=tmp_path, api=api, prices=FakePrices(), clock=lambda: NOW)
    assert again.calib.estimate("Sports", 0.15)[1] == 200 and again.learn["study"]["markets"] == 200


def test_lab_tests_every_category_and_strategy(tmp_path):
    from ai_trader.kalshi.lab import Lab
    evs = []
    for i, cat in enumerate(["Sports", "Politics", "Climate and Weather", "Economics"]):
        evs.append({"event_ticker": f"E{i}a", "category": cat, "markets": [mk(f"F{i}", f"E{i}a", 0.86, 0.88, NOW + 7200)]})
        evs.append({"event_ticker": f"E{i}b", "category": cat, "markets": [mk(f"L{i}", f"E{i}b", 0.10, 0.12, NOW + 7200)]})
        evs.append({"event_ticker": f"E{i}c", "category": cat, "markets": [mk(f"T{i}", f"E{i}c", 0.49, 0.51, NOW + 7200)]})
    evs.append({"event_ticker": "KXMVE-1", "category": "Sports", "markets": [mk("P", "KXMVE-1", .49, .51, NOW + 7200)]})
    lab = Lab()
    assert lab.run(evs, NOW) == 12                      # 4 categories x 3 strategies, parlay skipped
    sides = {(b["category"], b["strategy"]): (b["side"], b["price"]) for b in lab.s["bets"]}
    assert sides[("Sports", "favorite")] == ("yes", 0.88)
    assert sides[("Sports", "longshot")] == ("yes", 0.12) and sides[("Sports", "tossup")] == ("yes", 0.51)
    assert all(b["cost"] <= 5.5 for b in lab.s["bets"])
    assert lab.run(evs, NOW + 60) == 0                  # one bet per cell every 6 hours
    for b in lab.s["bets"]:
        lab.settle(b, "yes")
    st = lab.state()
    assert st["settled"] == 12 and st["categories"] == 4 and len(st["cells"]) == 12 and st["pnl"] > 0


def test_bot_runs_lab_and_settles_it(tmp_path):
    api = FakeAPI()
    api.evs = [{"event_ticker": "W1", "series_ticker": "KXHIGHNY", "category": "Climate and Weather",
                "markets": [mk("WX", "W1", 0.86, 0.88, NOW + 7200)]}]
    bot = KalshiBot(root=tmp_path, api=api, prices=FakePrices(), clock=lambda: NOW)
    bot.run_scan(NOW)
    assert bot.scan_stats["lab_placed"] == 1 and bot.lab.s["bets"][0]["category"] == "Climate and Weather"
    api.store["WX"] = mk("WX", "W1", 0, 0, NOW + 7200, status="finalized", result="yes")
    bot.clock = lambda: NOW + 8000
    bot.settle(NOW + 8000)
    assert bot.lab.s["bets"][0]["status"] == "won"
    bot._persist()
    assert KalshiBot(root=tmp_path, api=api, prices=FakePrices(), clock=lambda: NOW).lab.state()["settled"] == 1


def test_btc15_report_stops_betting_when_market_is_more_accurate():
    from ai_trader.kalshi.bot import KalshiBot
    import inspect
    bot = KalshiBot.__new__(KalshiBot)
    bot.windows = [{"result": "yes", "p_mid": 0.3, "market_mid": 0.8} for _ in range(50)]
    bot.book = {"bets": [{"family": "15m", "status": "won", "price": 0.2, "pnl": 30.0},
                         {"family": "15m", "status": "lost", "price": 0.3, "pnl": -10.0},
                         {"family": "15m", "status": "won", "price": 0.6, "pnl": 6.0}]}
    r = bot._btc15_report_locked()
    assert r["model_brier"] > r["market_brier"] and not r["trusted"]
    assert r["underdog"] == {"bets": 2, "won": 1, "avg_price": 0.25, "pnl": 20.0} and r["half_size"]
    bot.windows = [{"result": "yes", "p_mid": 0.7, "market_mid": 0.6} for _ in range(50)]
    assert bot._btc15_report_locked()["trusted"]
    bot.windows = bot.windows[:10]
    assert bot._btc15_report_locked()["warming_up"]


def test_bets_spread_across_categories(tmp_path):
    bot = KalshiBot(root=tmp_path, api=FakeAPI(), prices=FakePrices(), clock=lambda: NOW)
    opps = [{"kind": "crypto", "category": "Crypto", "event": f"C{i}", "ticker": f"C{i}", "title": "c", "side": "no",
             "price": 0.5, "fair": 0.7, "edge": 0.15, "available": 100, "close": NOW + 86400, "why": ""} for i in range(10)]
    opps += [{"kind": "calibration", "category": "Climate and Weather", "event": f"W{i}", "ticker": f"W{i}", "title": "w",
              "side": "no", "price": 0.9, "fair": 0.97, "edge": 0.04, "available": 100, "close": NOW + 86400, "why": ""}
             for i in range(3)]
    order = bot._round_robin(opps)
    assert {order[0]["category"], order[1]["category"]} == {"Crypto", "Climate and Weather"}
    for o in order:
        bot.place(o, NOW)
    cats = {r["category"]: r["open"] for r in bot.by_category()}
    assert cats == {"Crypto": bot.limits["max_per_category"], "Climate and Weather": 3}


def test_a_bundle_whose_rounded_fees_eat_the_profit_is_refused(tmp_path):
    bot = KalshiBot(root=tmp_path, api=FakeAPI(), prices=FakePrices(), clock=lambda: NOW)
    legs = [{"ticker": f"L{i}", "price": 0.96} for i in range(30)]
    opp = {"kind": "no-bundle", "event": "E", "title": "t", "side": "no", "legs": legs, "price": 28.9,
           "fair": 29, "edge": 0.05, "available": 1, "close": NOW + 3600, "why": ""}
    assert bot.place(opp, NOW) is None
