"""Command line.

    python -m ai_trader backtest                       # synthetic 3-symbol market
    python -m ai_trader backtest --csv AAPL=aapl.csv --csv MSFT=msft.csv
    python -m ai_trader backtest --walk-forward 4 --out results/
    python -m ai_trader backtest --llm --llm-budget 2  # add the Claude reviewer
    python -m ai_trader paper --symbols AAPL,MSFT      # Alpaca paper account
"""

from __future__ import annotations

import argparse
import json
import logging
import os

from .backtest import run_backtest, walk_forward
from .config import TraderConfig
from .data import load_csv, synthetic_market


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
    cfg = TraderConfig()
    cfg.risk.starting_equity = args.equity
    if args.no_monitor:
        cfg.monitor.enabled = False
    if getattr(args, "llm", False):
        cfg.llm.enabled = True
        cfg.llm.budget_usd = args.llm_budget
    return cfg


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
    pp.add_argument("--symbols", required=True)
    pp.add_argument("--live", action="store_true", help="REAL MONEY: also needs AI_TRADER_ALLOW_LIVE=yes")

    for p in (bt, pp):
        p.add_argument("--equity", type=float, default=100_000)
        p.add_argument("--no-monitor", action="store_true", help="disable the performance monitor")
        p.add_argument("--llm", action="store_true", help="enable the Claude risk reviewer")
        p.add_argument("--llm-budget", type=float, default=5.0, help="max USD of API spend")
        p.add_argument("-v", "--verbose", action="store_true")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(asctime)s %(message)s")
    cfg = _cfg(args)

    if args.cmd == "paper":
        from .live import run_live

        run_live([s.strip().upper() for s in args.symbols.split(",")], cfg, live=args.live)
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
