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
python -m ai_trader backtest --llm --llm-budget 2 --allow-paid
```

It uses `claude-opus-5-5` at low effort with structured JSON output and
server-side refusal fallback enabled. Its spend is subtracted from net profit in
every report, so it has to earn its keep like any other cost.

### Paper trading (Alpaca)

```bash
export APCA_API_KEY_ID=...  APCA_API_SECRET_KEY=...
python -m ai_trader paper --symbols AAPL,MSFT,NVDA -v
```

Any number of stocks works. Put them in a text file (one or more per line, `#` for
comments) and pass `--symbols-file watchlist.txt`; `--max-positions N` sets how many may
be held at once (default 4).
* **Fast with many stocks.** Prices arrive in batched requests (50 symbols each), and
  after the warm start each poll downloads only the newest bars.
* **Every order is sent.** One rejected order (for example, a stock that can't be
  shorted) is reported in the app and never blocks the others. A flip from long to
  short is sent as close-then-open.
* **Outside positions are left alone.** A stock already held in the account when the
  desk starts (from another bot, or bought by hand) is marked hands-off, and the desk
  won't trade it.
* **The Lab keeps a fixed list.** Its 90-day test keeps the list it started with, so the
  contest stays fair. A changed list only takes effect if no trading day has been
  recorded yet.

This uses the paper endpoint by default. Real money needs both `--live` **and**
`AI_TRADER_ALLOW_LIVE=yes`. The live adapter (`live.py`) follows Alpaca's
documented v2 REST API but has not been exercised against a real account yet, so
run it on paper first. Live stops are executed at the next bar reconciliation,
not intrabar, so expect fills somewhat worse than the backtest.

## The hero team

Every agent is an original superhero with a personality, a voice and one shared
master goal: **grow the account as much as possible, but only through trades that
pass the risk rules.** Personalities change how they talk, never the maths.

| Hero | Agent | Archetype |
|---|---|---|
| Titan Forge | Trend analyst | Brash engineer in a self-forged exo-frame |
| Mirror Sage | Mean-reversion analyst | Calm mystic who sees prices return to balance |
| Skybreaker | Breakout analyst | Booming storm warrior who loves a wall about to shatter |
| Blur | Momentum analyst | Impatient speedster, three moves ahead |
| Pulse | Order-flow analyst | Empath who feels the crowd's heartbeat |
| Weathervane | Regime detector | Sky-reader forecasting the market's weather |
| Commander Aegis | Strategist | Principled field commander who makes the call |
| Bulwark | Risk manager | Immovable guardian who says "no" and saves the account |
| Lantern | Claude reviewer | Thoughtful counsellor; asleep in zero-cost mode |
| The Arbiter | Performance monitor | Impartial judge of when real money is earned |
| Longshot | Execution | Marksman who never wastes a shot |

Names, personalities and lines all live in `ai_trader/heroes.py`, so you can
rewrite any of them.

### Each hero's second brain: Gemini, for $0

Gemini researches the news for every symbol, from every hero's angle (Titan
Forge asks whether news could sustain the trend, Bulwark asks about earnings or
halts, and so on). One request covers the whole team.

1. Go to Google AI Studio and create an API key **in a project without billing
   enabled**. A key with no billing account cannot be charged; when the free
   quota runs out, Google just says "not now" and the desk waits.
2. `export GEMINI_API_KEY=...` before starting the app.

Built-in limits keep it well inside the free tier: 20 requests a day (the most
conservative public report), 2 per minute, one briefing every 20 minutes during
market hours, counted in `~/.ai_trader/gemini_usage.json` so restarts don't
reset it. It picks a Flash model your key can use (override with `GEMINI_MODEL`).

What research can and can't do:
- It can only **reduce** risk: `avoid` (earnings or a ruling today) blocks new
  entries in that symbol, and `elevated` halves position size. It never adds a trade.
- Only ticker symbols and public prices are sent, never account details. Note
  that Google may use free-tier prompts to improve its products.
- It only runs with real tickers (`--alpaca`), never in backtests: a model that
  has read later news would leak the future into a historical test.

### Zero-cost mode (on by default)

Everything runs for $0: the engine, the app, Gemini's free tier, Alpaca paper
trading and IEX market data. The only paid piece, the Claude reviewer
(Lantern), is refused unless you pass `--allow-paid`.

## Phone app

The desk comes with a web app that works on phones and desktops. It is a PWA: on
a phone use **Add to Home Screen**, and on a desktop use Chrome or Edge's
**Install app** button. Either way it opens in its own window like a native app.
On wide screens it switches to a desktop layout, with a sidebar and the Hero HQ
next to your numbers. It honours your system's reduced-motion setting.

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
| Home | **Hero HQ**, a living scene: analysts beam their calls (▲/▼) to the Commander, auras pulse with conviction and learned power, teal orbs show each hero's Gemini brain, the gold vault (your account) beats and bursts into confetti on wins, and the background weather follows the market regime. Heroes speak up in character, and you can tap any hero for their profile. Below the HQ: team radio, equity, P&L, KPIs, chart, controls |
| Positions | Each open trade with P&L, R-multiple and where price sits between stop and target |
| Heroes | Roster cards with each hero's mood, current thought, learned power and Gemini insight; the research desk (free-tier usage, risk flags per symbol); the Arbiter's scales; Bulwark's blocked trades |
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

## The trading desk (desktop and phone)

Open the app and you get eight screens:

* **HQ**: a 3D trading floor built with three.js. Drag to orbit, scroll to zoom, tap a hero.
  Beams carry each analyst's call to the commander, gold pulses run to the vault when a trade goes
  through, and a holographic table shows live candles. On old devices, or if you prefer, **Switch to 2D**.
* **Desk**: a professional day-trader layout.
  * Candlestick chart with VWAP, EMA 9/21 and volume; entry, stop and target lines; and trade markers.
    You can zoom, pan and read OHLCV under a crosshair.
  * Ticker strip, team-consensus gauge with each analyst's call and reason.
  * Account panel, watchlist, open positions and order blotter tables.
* **Lab (Proving Ground)**: the $100 / $250 / $500 / $750 / $1,000 test accounts (below).
* **Consumer**: Consumer Pulse (below).
* **Housing**: Housing Watch (below).
* **Heroes**, **Activity**, **Test**: as before.

The ◐ button switches between dark (default) and light themes.

## Proving Ground: what works best with $100 to $1,000

Sixteen methods compete: the full team, cautious, aggressive, all-in, spread out, wide stops,
tight scalps, fixed size, proven-edge-only, and each single analyst alone. Buy-and-hold and cash are
included as benchmarks. Every test account follows the rules a real small account would face:

* **Commission-free broker with fractional shares.** Slippage is still charged on every fill.
* **Cash account.** Each amount is under the $2,000 margin minimum, so the account cannot short.
  It can only spend settled cash (T+1).
* **The main desk's risk rules:** a stop on every trade, a daily loss limit and the kill switch.

It runs two ways:

1. **Live 90-day test.** Every method gets its own paper account at every amount. In the demo they
   trade the simulated market. With `--alpaca` they trade real market data, one day at a time for 90 days.
   * At day 30 and day 60 the bottom half is cut.
   * Progress is saved to `~/.ai_trader/proving_ground/`, and days the app was closed are caught up.
2. **Simulated tournament** (the *Run* button). Methods face fresh 90-day rising, falling, sideways
   and mixed markets, and the bottom half is cut after each round. Only the held-out final round counts:
   unseen markets, including a crash.
   * Score = median return − ½ × average worst drawdown.
   * The champion is compared with buy-and-hold and cash.

With no commissions and fractional shares, the amounts give the same results in percent. Only the
dollars scale. The UI says this rather than inventing differences.

## Consumer Pulse

* **Where the money is going.** Spending themes (online shopping, bargain retail, eating out, travel, home
  improvement, clothes, gadgets, streaming, cars, beauty) are measured by their stocks' performance against the S&P 500 over 1 and 3 months.
* **What people are paying attention to.** Wikipedia readers over the last 7 days compared with
  the 4 weeks before.
* **Official spending data (optional).** FRED retail sales, personal spending, sentiment and the
  savings rate, with a free `FRED_API_KEY` (https://fred.stlouisfed.org/docs/api/api_key.html).
* **A daily Gemini briefing** if `GEMINI_API_KEY` is set (free tier, cached once a day).

## Housing Watch: practising a bet against housing

* **The stress gauge (0–100)** combines several signals:
  * home builders (ITB) against the market;
  * builders' distance from their 1-year high;
  * mortgage REITs (REM) and real-estate stocks (VNQ);
  * the 6-month change in the 10-year yield;
  * optionally, FRED data: mortgage rates, housing starts, months of supply, the Case-Shiller index
    and mortgage delinquencies, each applied with a publication lag.

  Each signal is a percentile of its own history up to that day, so the gauge never uses future data.
* **The paper playbook.** It opens after 5 days at 65 or above while builders trade below their 200-day
  average. It closes below 50 or when that downtrend ends, and has a 15% stop and a 20-day cooldown. It is replayed over all available history with two ways to bet:
  * shorting ITB, which needs a margin account;
  * buying the inverse real-estate ETF SRS, which works in a cash account.

  Results are shown for the 2007–09 bust, COVID and the 2022 rate shock, next to a plain-English
  table of the ways people profit from a housing crash and the catch with each.
* **Result on real data (2007–2026), checked Dec 2026:** the rules lost money. Shorting builders
  lost about 80% and the inverse ETF about 86%, while home builders rose about 440%. A grid of 48
  entry and stop settings all lost too. Bear-market rallies keep hitting the stop-loss, and the data
  starts after the 2006–07 decline had begun. The gauge is best used as a warning to cut risk.
* This is paper practice only. Leveraged inverse ETFs lose value in choppy markets, and shorting
  can lose more than you put in.

### Data sources (all free)

| Source | Used for | Notes |
|---|---|---|
| Yahoo Finance chart API | daily prices | unofficial, can change without notice; cached on disk |
| Wikimedia pageviews API | attention | official, no key |
| FRED API | official economic data | needs a free key; optional |
| Gemini | written briefings | free tier; optional |

If a source can't be reached, the screens say so. Housing Watch shows a clearly labelled sample
instead of guessing.

### The day-trading rule changed

The SEC approved FINRA's replacement of the $25,000 pattern-day-trader rule, effective
**June 4, 2026**. Margin accounts now follow intraday margin rules. Brokers still require margin
minimums (reported at $2,000) and can set their own limits, so check yours. Sources:
[FINRA Notice 26-10](https://www.finra.org/rules-guidance/notices/26-10),
[Schwab](https://www.schwab.com/learn/story/sec-approves-scrapping-25000-day-trader-minimum),
[E*TRADE](https://us.etrade.com/knowledge/library/margin/pattern-day-trading-rule-change),
[Investor.gov](https://www.investor.gov/introduction-investing/investing-basics/glossary/pattern-day-trader).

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
