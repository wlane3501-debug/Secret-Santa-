# AI Trader: a multi-agent intraday trading desk

A day-trading system organised like a real trading desk: tiers of specialised
agents that each do one job, report upward, and can be overruled by the tier
above. The design goal is **return on money spent**: every trade must pay for
its commissions and slippage several times over, and the desk stops risking
capital when it is not demonstrably winning.

> **Read this first.** No software can promise profits. Most day traders lose
> money, mainly to costs. Backtest on real data, paper trade for weeks, and only
> then consider real money, in amounts you can afford to lose. This is research
> software, not financial advice.

## The chain of command

```
                 ┌───────────────────────────────────────────────┐
 Tier 4          │ Desk supervisor (orchestrator.py)             │
 supervise       │   PerformanceMonitor: live capital or paper?  │
                 │   Execution: next-bar fills, stops, trailing, │
                 │              end-of-day flat                  │
                 └───────────────────────▲───────────────────────┘
                 ┌───────────────────────┴───────────────────────┐
 Tier 3b         │ ClaudeReviewer (optional, LLM "risk officer") │
 judgment        │   veto or shrink only, hard $ budget          │
                 └───────────────────────▲───────────────────────┘
                 ┌───────────────────────┴───────────────────────┐
 Tier 3          │ RiskManager: sizing, cost hurdle, daily loss  │
 risk            │   limit, drawdown kill switch, exposure caps  │
                 └───────────────────────▲───────────────────────┘
                 ┌───────────────────────┴───────────────────────┐
 Tier 2          │ Strategist: regime-weighted consensus;        │
 strategy        │   learns online which analysts are working    │
                 └───────────────────────▲───────────────────────┘
                 ┌───────┬───────┬───────┴─┬─────────┬───────────┐
 Tier 1          │ Trend │ Mean  │Breakout │Momentum │ Order     │  + Regime
 analysts        │       │ Rev.  │ (ORB)   │         │ flow      │    analyst
                 └───────┴───────┴─────────┴─────────┴───────────┘
```

| Agent | File | Job |
|---|---|---|
| 5 analysts + regime | `agents/analysts.py` | Each reads the market through one lens and emits a direction and confidence |
| Strategist | `agents/strategist.py` | Fuses signals with regime priors × learned skill weights (multiplicative-weights / Hedge). Every signal is graded 6 bars later against what actually happened |
| Risk manager | `agents/risk.py` | Fixed-fractional sizing to the stop, exposure caps, cost hurdle (expected profit ≥ 3× round-trip costs), daily loss limit, max-drawdown kill switch, losing-streak size cut |
| Claude reviewer | `agents/llm_reviewer.py` | Optional. Reviews only high-conviction trades, can veto or shrink but never enlarge, fails closed, never consulted for paper trades, hard dollar budget |
| Performance monitor | `agents/monitor.py` | Runs the desk in **shadow mode** (paper only) until its rolling cost-inclusive edge is statistically significant (t ≥ 1.5), and pulls it back to shadow as soon as the edge is no longer positive |
| Supervisor / execution | `orchestrator.py` | Runs the loop: decide on bar close, fill at next open with slippage, stops beat targets on ties, flat by the close |

## Quick start

```bash
pip install -r requirements.txt
python -m ai_trader backtest                      # synthetic 3-symbol market
python -m ai_trader backtest --walk-forward 4     # consistency across 4 periods
python -m ai_trader backtest --csv AAPL=aapl.csv --csv MSFT=msft.csv --out results/
python -m pytest -q
```

CSV files need a `timestamp` column plus `open, high, low, close, volume`, as
regular-session 5-minute bars.

### Adding the Claude reviewer

```bash
ant auth login        # or set ANTHROPIC_API_KEY
python -m ai_trader backtest --llm --llm-budget 2
```

It uses `claude-opus-5-5` at low effort with structured JSON output and
server-side refusal fallback enabled. Its spend is subtracted from net profit in
every report, so it has to earn its keep like any other cost.

### Paper trading (Alpaca)

```bash
export APCA_API_KEY_ID=...  APCA_API_SECRET_KEY=...
python -m ai_trader paper --symbols AAPL,MSFT,NVDA -v
```

This uses the paper endpoint by default. Real money needs both `--live` **and**
`AI_TRADER_ALLOW_LIVE=yes`. The live adapter (`live.py`) follows Alpaca's
documented v2 REST API but has not been exercised against a real account yet, so
run it on paper first. Live stops are executed at the next bar reconciliation,
not intrabar, so expect fills somewhat worse than the backtest.

## Phone app

The desk comes with a phone-friendly web app (a PWA: install it from the browser
with **Add to Home Screen** and it opens full-screen like a native app).

```bash
python -m ai_trader app                    # demo desk on a simulated market
python -m ai_trader app --host 0.0.0.0     # reachable from your phone on the same Wi-Fi
python -m ai_trader app --alpaca --symbols AAPL,MSFT --host 0.0.0.0   # your Alpaca paper account
```

The terminal prints a link like `http://192.168.1.20:8000/#token=…`. Open it on
your phone (or `pip install qrcode` to get a scannable QR code), then add it to
your home screen.

| Tab | What you see |
|---|---|
| Home | Whether real capital is in use and why, equity, today's P&L, return, drawdown, profit per $1 of costs, touch-to-inspect equity chart (with a table view), controls |
| Positions | Each open trade with P&L, R-multiple and where price sits between stop and target |
| Agents | The chain of command live: learned analyst weights, the performance monitor's t-score against its go-live/go-paper thresholds, risk-manager vetoes, Claude reviewer spend |
| Activity | Every entry, exit, veto and operator action, newest first |
| Test | Run a backtest from your phone |

**Controls can only reduce risk:** pause new trades, switch to shadow mode (no
capital at risk), or close all positions. There is deliberately no "go live"
button: real capital is only used when the performance monitor has evidence of an
edge.

**Security.** The API needs the access token (kept in `~/.ai_trader/token`, or set
`AI_TRADER_TOKEN`); the token travels in the link's `#fragment`, which browsers
never send to servers or logs. The server listens only on this computer unless
you pass `--host`. To use it away from home, put the computer and phone on a
private network such as Tailscale (which also gives you HTTPS). Never port-forward
it to the open internet. Over plain `http://` on Wi-Fi, iPhone home-screen
install works; Android's full install and offline caching need HTTPS.

## What the report tells you

`profit_per_dollar_of_costs` is the headline efficiency number: net profit
(after commissions, slippage *and* LLM spend) divided by everything paid to
trade. Below 0, the desk is paying to lose. Also check `max_drawdown_pct`, the
walk-forward table (an edge should show in most folds, not one), and
`shadow_net_pnl`, which shows what the monitor kept off your account.

## Honest results on synthetic data

The synthetic market (`data.py`) switches between trending, ranging, volatile
and pure-noise days. `trend_strength` sets how exploitable it is. Across seeds:

| Market | Monitor on | Monitor off |
|---|---|---|
| No edge (strength 0–1) | ~0% return, ~$0 costs: never left paper | −5% to −9% |
| Weak edge (2) | about −0.2% to +1.1%, ¼ of the costs | about +0.1% to +1.6%, 3× drawdown |
| Strong edge (3) | +12.7%, Sharpe ~4.9, max DD 1.4% | +15.9% |

What this shows: the plumbing works, the learning finds the analysts that work,
and the monitor keeps the desk from paying to trade when it has no edge. It does
**not** show that these analysts make money on real markets. Only a walk-forward
test on real data, followed by paper trading, can tell you that.

## Guarantees enforced by tests

- No lookahead: features and every decision are unchanged when future bars are rewritten.
- Accounting: ending equity equals start plus net P&L of all trades.
- Flat every night; stop-out losses bounded by `risk_per_trade`; kill switch halts new entries.
- The LLM can never enlarge a trade, fails closed, respects its budget, and is never paid for paper trades.

## Where to take it next

1. Real data: run walk-forward on 1–2 years of 5-minute bars for liquid names.
2. Cost realism: set `CostConfig` to your broker's actual commission and measured slippage.
3. New analysts: add a class with `name` and `analyze(row) -> Signal` to `default_analysts()`; the strategist will learn its weight automatically.
4. Paper trade for at least a month and compare fills with the backtest.
