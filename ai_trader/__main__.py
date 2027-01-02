"""Command line.

    python -m ai_trader backtest                       # synthetic 3-symbol market
    python -m ai_trader backtest --csv AAPL=aapl.csv --csv MSFT=msft.csv
    python -m ai_trader backtest --walk-forward 4 --out results/
    python -m ai_trader backtest --llm --llm-budget 2  # add the Claude reviewer
    python -m ai_trader paper --symbols AAPL,MSFT      # Alpaca paper account
    python -m ai_trader app                            # phone app, simulated demo desk
    python -m ai_trader app --host 0.0.0.0             # reachable from your phone on Wi-Fi
    python -m ai_trader app --alpaca --symbols AAPL,MSFT
    python -m ai_trader app --alpaca --crypto --port 8001   # 24/7 crypto paper desk
    python -m ai_trader app --alpaca --kalshi          # stocks desk plus the Kalshi paper bot
    python -m ai_trader lab                            # overnight testing on months of real prices
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path

from .backtest import run_backtest, walk_forward
from .config import TraderConfig, crypto_config, stock_config
from .data import load_csv, synthetic_market


# Liquid pairs Alpaca trades around the clock. Any pair Alpaca doesn't offer is simply skipped.
CRYPTO_DEFAULT = ["BTC/USD", "ETH/USD", "SOL/USD", "XRP/USD", "DOGE/USD", "LTC/USD", "LINK/USD", "AVAX/USD",
                  "DOT/USD", "UNI/USD", "AAVE/USD", "BCH/USD", "SHIB/USD", "PEPE/USD", "CRV/USD", "GRT/USD"]


def _data(args) -> dict:
    if args.csv:
        out = {}
        for spec in args.csv:
            sym, _, path = spec.partition("=")
            out[sym] = load_csv(path)
        return out
    return {f"SYN{i}": synthetic_market(days=args.days, seed=args.seed + i, start_price=50 + 30 * i,
                                        trend_strength=args.trend_strength) for i in range(args.symbols)}


def _cfg(args) -> TraderConfig:
    cfg = crypto_config() if getattr(args, "crypto", False) else stock_config()
    cfg.risk.starting_equity = args.equity
    if args.no_monitor:
        cfg.monitor.enabled = False
    if getattr(args, "allow_paid", False):
        cfg.zero_cost = False
    if getattr(args, "llm", False):
        cfg.llm.enabled = True
        cfg.llm.budget_usd = args.llm_budget
    if getattr(args, "max_positions", None):
        set_max_positions(cfg, args.max_positions)
    if getattr(args, "start_trading", None) and cfg.crypto:
        raise SystemExit("--start-trading is for stocks; the crypto desk trades around the clock")
    if getattr(args, "start_trading", None):
        hh, mm = (int(x) for x in args.start_trading.split(":"))
        minutes = (hh * 60 + mm) - (9 * 60 + 30)
        if minutes < 5 or minutes % 5:
            raise SystemExit("--start-trading must be a 5-minute mark after 9:35, e.g. 10:30")
        cfg.strategy.no_entry_first_bars = minutes // 5 - 1  # decide on the close of the bar ending then
    return cfg


def set_max_positions(cfg, n: int) -> None:
    """Hold up to n positions at once. The total exposure cap stays the same, so with more
    positions each one is smaller (e.g. stocks: 15 positions -> at most 10% of equity each)."""
    n = max(1, min(int(n), 25))
    cfg.risk.max_open_positions = n
    cap = 1.5 * cfg.risk.max_gross_exposure / n
    if n >= 5:  # backtests: at 5+ positions, 10% each beat larger sizes (smaller losses in weak months)
        cap = min(cap, 0.10 * cfg.risk.max_gross_exposure)
    cfg.risk.max_position_pct = min(cfg.risk.max_position_pct, max(cap, 0.02))


def _peer(args, cfg) -> tuple[int, list[str] | None]:
    """Where the other desk lives (stocks <-> crypto) and how to start it."""
    import sys

    port = args.peer_port or (8001 if args.port == 8000 else 8000)
    cmd = [sys.executable, "-m", "ai_trader", "app", "--alpaca", "--port", str(port), "--host", args.host]
    if args.no_monitor:
        cmd.append("--no-monitor")
    if args.live:
        return port, None  # never start a real-money desk from a button
    if cfg.crypto:  # the other one is the stock desk: same watchlist and limits as the start file
        wl = Path(args.symbols_file).with_name("watchlist.txt") if args.symbols_file else Path.cwd() / "watchlist.txt"
        if wl.exists():
            cmd += ["--symbols-file", str(wl)]
    else:
        cmd.append("--crypto")
    # the stock desk keeps its own limit (5, as in its start file); crypto takes this desk's
    n = 5 if cfg.crypto else getattr(args, "max_positions", None)
    if n:
        cmd += ["--max-positions", str(n)]
    return port, cmd


def parse_symbols(text: str = "", path: str | None = None) -> list[str]:
    """Symbols from a comma list and/or a watchlist file (one or more per line, # for comments)."""
    raw = [text or ""]
    if path:
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            raw.append(line.split("#", 1)[0])
    out = []
    for chunk in raw:
        for s in chunk.replace(",", " ").split():
            s = s.strip().upper()
            if s and s not in out:
                out.append(s)
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="ai_trader")
    sub = ap.add_subparsers(dest="cmd", required=True)

    bt = sub.add_parser("backtest", help="run a backtest")
    bt.add_argument("--csv", action="append", help="SYMBOL=path.csv (repeatable); default is synthetic data")
    bt.add_argument("--symbols", type=int, default=3)
    bt.add_argument("--days", type=int, default=120)
    bt.add_argument("--seed", type=int, default=0)
    bt.add_argument("--trend-strength", type=float, default=1.0)
    bt.add_argument("--walk-forward", type=int, default=0, metavar="FOLDS")
    bt.add_argument("--out", help="directory for trades.csv, equity.csv, journal.jsonl, report.json")

    pp = sub.add_parser("paper", help="trade an Alpaca account (paper by default)")
    pp.add_argument("--symbols", default="")
    pp.add_argument("--live", action="store_true", help="REAL MONEY: also needs AI_TRADER_ALLOW_LIVE=yes")

    ap_ = sub.add_parser("app", help="run the phone-friendly web app")
    ap_.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to allow other devices on your network")
    ap_.add_argument("--port", type=int, default=8000)
    ap_.add_argument("--alpaca", action="store_true", help="drive an Alpaca account instead of the demo market")
    ap_.add_argument("--symbols", default="", help="with --alpaca: comma list (default AAPL,MSFT,NVDA)")
    ap_.add_argument("--live", action="store_true", help="REAL MONEY (with --alpaca): also needs AI_TRADER_ALLOW_LIVE=yes")
    ap_.add_argument("--peer-port", type=int, help="port of the other desk (stocks <-> crypto); default 8000/8001")
    ap_.add_argument("--kalshi", action="store_true",
                     help="also run the Kalshi paper bot (scans Kalshi, paper-bets the best edges; no real orders)")
    ap_.add_argument("--speed", type=float, default=8.0, help="demo: simulated bars per second")
    ap_.add_argument("--trend-strength", type=float, default=2.5, help="demo market edge (see README)")

    sub.add_parser("notes", help="write today's note to the Obsidian-friendly notes folder (~/.ai_trader/vault)")
    kb = sub.add_parser("kalshi", help="run only the Kalshi paper bot, printing what it does")
    kb.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = keep running)")
    kb.add_argument("-v", "--verbose", action="store_true")
    dg = sub.add_parser("diagnose", help="break down why the stock desk wins and loses, on months of real prices")
    dg.add_argument("-v", "--verbose", action="store_true")
    ac = sub.add_parser("academy", help="classrooms of AI students test and invent day-trading methods")
    ac.add_argument("--generations", type=int, default=25)
    ac.add_argument("-v", "--verbose", action="store_true")
    bat = sub.add_parser("battle", help="the Academy's top stock methods, head to head on five years of real prices")
    bat.add_argument("--names", default="", help="only these fighters, e.g. Zed,Lux,Pia,James (default: the Grand Battle, every method)")
    bat.add_argument("--round", choices=["day", "swing"], default="day", help="day trades (default) or multi-day swing trades")
    bat.add_argument("-v", "--verbose", action="store_true")

    lab = sub.add_parser("lab", help="test strategy changes on months of real prices (run overnight/weekends)")
    lab.add_argument("--symbols-file", help="stock watchlist (default: watchlist.txt next to the desk)")
    lab.add_argument("--crypto-symbols", default=",".join(CRYPTO_DEFAULT))
    lab.add_argument("--days", type=int, default=120, help="calendar days of history to test on")
    lab.add_argument("--only", choices=["stocks", "crypto"], help="test just one market")
    lab.add_argument("--max-minutes", type=float, default=360, help="stop starting new tests after this long")
    lab.add_argument("-v", "--verbose", action="store_true")

    for p in (pp, ap_):
        p.add_argument("--crypto", action="store_true",
                       help="trade crypto pairs (BTC/USD, ...) around the clock instead of stocks")
        p.add_argument("--symbols-file", help="watchlist file: any number of symbols, one or more per line")
        p.add_argument("--max-positions", type=int, help="how many positions may be held at once (default: stocks 2, crypto 3; 10-15 for a wider spread)")
        p.add_argument("--start-trading", metavar="HH:MM",
                       help="Eastern time of the first trade; before it the team only watches and learns (default 10:30)")

    for p in (bt, pp, ap_):
        p.add_argument("--equity", type=float, default=100_000)
        p.add_argument("--no-monitor", action="store_true", help="disable the performance monitor")
        p.add_argument("--llm", action="store_true", help="enable the Claude risk reviewer")
        p.add_argument("--llm-budget", type=float, default=5.0, help="max USD of API spend")
        p.add_argument("--allow-paid", action="store_true", help="turn off zero-cost mode (needed for --llm)")
        p.add_argument("-v", "--verbose", action="store_true")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if getattr(args, "verbose", False) else logging.WARNING, format="%(asctime)s %(message)s")
    if args.cmd == "notes":
        from .vault import main as notes_main
        notes_main()
        return
    if args.cmd == "kalshi":
        import time as _t

        from .kalshi.bot import KalshiBot
        bot, t0 = KalshiBot(), _t.time()
        while not args.minutes or _t.time() - t0 < args.minutes * 60:
            bot.step()
            l, sc = bot.live15, bot.scan_stats
            print(f"BTC {l.get('spot')} target {l.get('target')} left {l.get('left')}s model {l.get('p_model')} "
                  f"Kalshi {l.get('yes_bid')}/{l.get('yes_ask')} -> {l.get('decision', l.get('status'))} | "
                  f"scan: {sc.get('markets', 0)} markets, {sc.get('opportunities', 0)} edges | equity {bot.equity():.2f}",
                  flush=True)
            _t.sleep(bot.tick_seconds)
        return
    if args.cmd == "diagnose":
        import json as _json

        from .diagnose import run as diagnose_run

        print(_json.dumps(diagnose_run(), indent=1, default=str))
        return
    if args.cmd == "academy":
        from .academy import run_academy

        rep = run_academy(generations=args.generations)
        print(f"Academy {rep['status']}: {len(rep.get('leaderboard', []))} methods ranked, "
              f"{len(rep.get('recommended', []))} recommended")
        return
    if args.cmd == "battle":
        if args.round == "swing":
            from .swing_battle import main as swing_main

            rep = swing_main()
        else:
            from .battle import main as battle_main

            rep = battle_main([n.strip() for n in args.names.split(",") if n.strip()])
        print(f"Battle {rep['status']}: leader {rep.get('board', {}).get('leader')}")
        return
    if args.cmd == "lab":
        from .nightly import run_lab

        stocks = parse_symbols("", args.symbols_file) if args.symbols_file else None
        run_lab(stocks=stocks, crypto=parse_symbols(args.crypto_symbols), days=args.days, only=args.only,
                max_minutes=args.max_minutes)
        return
    cfg = _cfg(args)

    if args.cmd == "app":
        from .app.runner import DeskRunner
        from .app.server import serve

        if args.alpaca:
            syms = parse_symbols(args.symbols, args.symbols_file) or (CRYPTO_DEFAULT if cfg.crypto else ["AAPL", "MSFT", "NVDA"])
            runner = DeskRunner("alpaca", syms, cfg, live=args.live)
            runner.peer.port, runner.peer.cmd = _peer(args, cfg)
        else:
            runner = DeskRunner("demo", cfg=cfg, speed=args.speed, trend_strength=args.trend_strength)
        if args.kalshi and not cfg.crypto:
            from .kalshi.bot import KalshiBot

            runner.kalshi = KalshiBot()
        serve(runner, args.host, args.port)
        return

    if args.cmd == "paper":
        from .live import run_live

        syms = parse_symbols(args.symbols, args.symbols_file) or (CRYPTO_DEFAULT if cfg.crypto else [])
        if not syms:
            ap.error("paper needs --symbols or --symbols-file")
        run_live(syms, cfg, live=args.live)
        return

    data = _data(args)
    if args.walk_forward:
        print(walk_forward(data, cfg, args.walk_forward).to_string(index=False))
        return
    r = run_backtest(data, cfg)
    print(json.dumps(r.metrics, indent=2, default=str))
    print("\nAnalyst skill (learned weights):")
    for name, s in r.agent_skill.items():
        print(f"  {name:15s} weight {s['weight']:.2f}  avg edge {s['avg_edge']:+.4f}  ({s['graded_signals']} graded)")
    print("\nRisk manager rejections:", json.dumps(r.rejections))
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        r.trades.to_csv(os.path.join(args.out, "trades.csv"), index=False)
        r.equity.to_csv(os.path.join(args.out, "equity.csv"))
        with open(os.path.join(args.out, "journal.jsonl"), "w") as f:
            for e in r.journal:
                f.write(json.dumps(e, default=str) + "\n")
        with open(os.path.join(args.out, "report.json"), "w") as f:
            json.dump({"metrics": r.metrics, "agent_skill": r.agent_skill, "rejections": r.rejections}, f,
                      indent=2, default=str)
        print(f"\nWrote results to {args.out}/")


if __name__ == "__main__":
    main()
