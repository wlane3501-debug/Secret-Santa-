"""Central configuration for the trading desk.

Every number that changes risk or behaviour lives here so it can be reviewed in
one place. Defaults are deliberately conservative.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CostConfig:
    """Trading frictions. Underestimating these is the #1 way backtests lie."""

    commission_per_share: float = 0.005
    min_commission: float = 1.00
    slippage_bps: float = 2.0  # paid on every fill, each side


def commission_free_costs(slippage_bps: float = 3.0) -> CostConfig:
    """Costs at a commission-free US broker (e.g. Alpaca): no commission, a bit more slippage.

    Regulatory sell-side fees are tiny and folded into the slippage estimate.
    """
    return CostConfig(commission_per_share=0.0, min_commission=0.0, slippage_bps=slippage_bps)


@dataclass
class RiskConfig:
    starting_equity: float = 100_000.0
    risk_per_trade: float = 0.005  # 0.5% of equity at risk per trade (to the stop)
    max_position_pct: float = 0.25  # max notional per position, fraction of equity
    max_gross_exposure: float = 1.0  # sum of |notional| / equity
    max_open_positions: int = 4
    max_trades_per_day: int = 6  # per symbol
    daily_loss_limit: float = 0.02  # stop trading for the day after -2%
    max_drawdown: float = 0.10  # kill switch: halt everything after -10% from peak
    min_reward_risk: float = 1.5
    cost_hurdle: float = 3.0  # expected profit at target must be >= 3x round-trip costs
    losing_streak_for_cooldown: int = 3  # halve size after N consecutive losses
    max_vol_ratio: float = 3.0  # skip entries when short-term vol is 3x its norm
    allow_short: bool = True
    # Small accounts. Fractional shares let $100 buy a slice of a $500 stock.
    fractional: bool = False
    min_order_notional: float = 1.0  # brokers reject fractional orders below ~$1
    # A cash account (any account under the $2,000 margin minimum) cannot short,
    # and can only spend SETTLED cash: sale proceeds settle the next business day,
    # so each dollar can make one round trip per day.
    cash_account: bool = False


@dataclass
class StrategyConfig:
    entry_threshold: float = 0.35  # |weighted consensus| needed to propose a trade
    exit_threshold: float = 0.30  # opposite consensus that forces an exit
    min_agreement: float = 0.60  # share of weighted conviction that must agree
    stop_atr: float = 1.5
    target_atr: float = 3.0
    trail_atr: float = 2.0
    breakeven_at_r: float = 1.0  # move stop to entry once trade is +1R
    # Stops sized to each stock's normal 30-minute swing, not just one 5-minute bar's range:
    # stop distance = max(stop_atr x ATR, stop_swing x typical 30-min move). 0 turns it off.
    # A wider stop means fewer shares, so the dollars at risk per trade stay the same.
    stop_swing: float = 1.5
    # Tested on 4 months of real 5-minute bars (25 stocks, Aug-Dec 2026): swing-sized stops
    # beat the old stops in both halves (-12.2% vs -15.7%, then +7.6% vs +1.9%); 2.0 was worse.
    # The two rules below are OFF because the same test didn't support them: the trend filter
    # lost more (-16.8% vs -15.5%), and no-flipping helped one half and hurt the other.
    # Don't fight a clear trend for the day: no longs when the stock is down more than
    # trend_block "normal moves" since the open, no shorts when it is up that much. 0 = off.
    trend_block: float = 0.0
    # After a losing trade, no trade the opposite way in that stock for the rest of the day.
    no_flip_after_loss: bool = False
    opening_range_bars: int = 6  # the opening range is the first 30 minutes
    # First entry decision is on the close of bar 11 (10:25-10:30), i.e. at 10:30 ET with a full
    # hour of data. Before that the team only watches: signals, trends and skill weights update.
    no_entry_first_bars: int = 11
    no_entry_last_bars: int = 12  # no new risk in the last hour: targets need time to work
    learning_rate: float = 2.0  # online re-weighting speed of analyst agents
    learning_horizon: int = 6  # bars ahead used to grade each analyst signal
    min_weight: float = 0.25
    max_weight: float = 3.0


@dataclass
class MonitorConfig:
    """Performance Monitor: only risk real money while the desk shows an edge."""

    enabled: bool = True
    window: int = 60  # rolling trades (live + shadow) used to judge the edge
    min_trades: int = 30  # evidence needed before any switch
    # Decisions use the t-statistic of mean net R (mean / standard error), so the
    # monitor reacts to evidence, not to a lucky or unlucky streak.
    resume_t: float = 1.5  # go live only when the edge is statistically convincing
    pause_t: float = 0.0  # go to shadow as soon as the rolling edge is not positive
    start_in_shadow: bool = True  # prove it on paper first


@dataclass
class ResearchConfig:
    """Gemini 'second brain' for the hero team. Free tier only by design.

    Use an API key from a Google AI Studio project WITHOUT billing enabled:
    then Google cannot charge it; requests simply stop when the free quota ends.
    The local limits below are set under the most conservative free-tier reports.
    """

    enabled: bool = True  # active only when GEMINI_API_KEY is set and symbols are real tickers
    model: str = ""  # empty = auto-pick a Flash model the key can use (or set GEMINI_MODEL)
    max_per_day: int = 20  # one request covers every symbol and every hero
    max_per_minute: int = 2
    refresh_minutes: int = 20  # during market hours
    use_search: bool = True  # Google Search grounding; falls back to no search if refused
    avoid_blocks_entries: bool = True  # research can only REDUCE risk
    elevated_size_multiplier: float = 0.5


@dataclass
class LLMConfig:
    """Optional Claude reviewer (top-tier 'chief risk officer')."""

    enabled: bool = False
    model: str = "claude-opus-5-5"
    min_conviction: float = 0.55  # only escalate strong proposals: keeps spend low
    budget_usd: float = 5.00  # hard cap on LLM spend per run/session
    input_cost_per_mtok: float = 4.00
    output_cost_per_mtok: float = 20.00
    fail_open: bool = False  # if the API errors: False = skip the trade


@dataclass
class TraderConfig:
    costs: CostConfig = field(default_factory=CostConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    research: ResearchConfig = field(default_factory=ResearchConfig)
    # Zero-cost mode: refuse to run anything that can bill you (the Claude reviewer).
    zero_cost: bool = True
    bars_per_day: int = 78  # 5-minute bars in a 6.5h US session
    # Crypto trades around the clock. The desk still works in "days": a UTC day (7 PM to 7 PM
    # Eastern in winter), 288 five-minute bars, flat at the end of each one.
    crypto: bool = False
    # Market weather (weather.py): "off" just shows it; "block" skips new longs on risk-off days;
    # "shrink" halves size on shaky days; "both" does both. Turned on only after it tests well.
    weather: str = "off"
    # Crypto: skip a new trade if Alpaca's price is more than this % from the Coinbase/Kraken/
    # Bitstamp median (0 turns the check off).
    price_check_pct: float = 1.0


def stock_config() -> TraderConfig:
    """The live stock desk's settings (reworked Dec 2026 after a breakdown of 1,532 test trades).

    What the breakdown found, and the change for each:
    * Stops were too tight: trades stopped out inside 15 minutes won 10% of the time, while
      trades held over 2 hours won 58%. Stops now get 2x the room (the risk per trade is the
      same; the position is smaller).
    * Bailing out when the team wobbled ("consensus reversed") won 27% of the time. Gone: a
      trade now ends only at its stop, its target or the close.
    * Moving the stop to breakeven turned winners into scratches. Off.
    * The target is 1x the risk, so a trade needs a smaller move to pay.
    * Too many half-hearted trades: a stronger team score (0.45) and 70% agreement needed, and
      at most 2 positions at once, so only the best ideas get money.
    Tested on 4 months of real 5-minute prices for the 25-stock watchlist, split in two halves:
    better than the old settings in both (-2.7% vs -10.5%, then +9.0% vs +7.7%), with about 52%
    of trades winning instead of 37%. Past results don't promise future ones.
    """
    cfg = TraderConfig()
    s, r = cfg.strategy, cfg.risk
    s.exit_threshold = 9.0
    s.stop_atr = s.stop_swing = 3.0
    s.target_atr = 3.0
    s.breakeven_at_r = 9.0
    s.entry_threshold, s.min_agreement = 0.45, 0.70
    r.min_reward_risk = 0.9
    r.max_open_positions = 2
    return cfg


def crypto_config() -> TraderConfig:
    """Settings for the 24/7 crypto paper desk on Alpaca.

    * Long only: Alpaca doesn't allow short-selling crypto.
    * Fractional coins, and a $1 minimum order.
    * Fees: Alpaca charges about 0.25% of the trade on market (taker) orders, plus a spread of
      roughly 0.05%, so 0.30% is booked on every fill, each side. That is 10x a stock trade, and
      the cost hurdle (target must pay 3x the round trip) keeps the desk out of small moves.
    * Smaller exposure, because it shares the paper account with the stock desk.
    * The first trade of each UTC day waits an hour (bar 11), like the stock desk; no new
      trades in the day's last hour; flat at 00:00 UTC.
    """
    cfg = TraderConfig(crypto=True, bars_per_day=288)
    cfg.costs = CostConfig(commission_per_share=0.0, min_commission=0.0, slippage_bps=30.0)
    cfg.risk.allow_short = False
    cfg.risk.fractional = True
    cfg.risk.max_open_positions = 3
    cfg.risk.max_position_pct = 0.10
    cfg.risk.max_gross_exposure = 0.30
    cfg.research.enabled = False  # keep the free Gemini quota for the stock desk
    return cfg
