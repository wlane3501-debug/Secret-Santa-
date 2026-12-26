"""The math: Kalshi fees, fair odds for crypto price markets, bet sizing, and calibration
(the part that learns from every settled market)."""

from __future__ import annotations

import math
from collections import defaultdict

UNDERLYING = {"KXBTC": "BTC", "KXETH": "ETH", "KXSOL": "SOL", "KXXRP": "XRP", "KXDOGE": "DOGE"}


# -- fees ----------------------------------------------------------------------------------
def fee(price: float, count: float = 1.0, mult: float = 1.0) -> float:
    """Kalshi's taker fee for one order, rounded UP to the cent: 0.07 x C x P x (1 - P).
    `mult` is the series' fee_multiplier (1 for crypto; 0.5 for the S&P/Nasdaq series)."""
    raw = 0.07 * mult * count * price * (1 - price)
    return math.ceil(raw * 100 - 1e-9) / 100


def fee_each(price: float, mult: float = 1.0) -> float:
    """Fee per contract before order-level rounding (what matters for a decent-size order)."""
    return 0.07 * mult * price * (1 - price)


# -- fair odds for crypto price markets ---------------------------------------------------------
def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def underlying_of(series_or_ticker: str) -> str | None:
    s = series_or_ticker.upper()
    for prefix, base in UNDERLYING.items():
        if s.startswith(prefix):
            return base
    return None


def prob_above(spot: float, strike: float, minute_sd: float, minutes_left: float) -> float:
    """P(price at expiry >= strike) for a driftless random walk in log price."""
    if minutes_left <= 0:
        return 1.0 if spot >= strike else 0.0
    sd = minute_sd * math.sqrt(minutes_left)
    if sd <= 0:
        return 1.0 if spot >= strike else 0.0
    return norm_cdf(math.log(spot / strike) / sd)


def crypto_fair(view: dict, spot: float, minute_sd: float, now: float, tail: float = 1.25,
                averaging_minutes: float = 0.0) -> float | None:
    """Model probability that a crypto market resolves YES.

    `tail` widens the volatility a little: crypto has fatter tails than a bell curve, and an
    overconfident model is the fastest way to lose on Kalshi. `averaging_minutes`: markets that
    settle on a 60-second average move a bit less in their final minute.
    """
    if not view.get("close") or spot <= 0 or not minute_sd:
        return None
    left = max(0.0, (view["close"] - now) / 60 - averaging_minutes / 2)
    sd = minute_sd * tail
    lo, hi, kind = view.get("floor"), view.get("cap"), view.get("strike_type")
    if kind in ("greater", "greater_or_equal") and lo:
        p = prob_above(spot, lo, sd, left)
    elif kind in ("less", "less_or_equal") and hi:
        p = 1 - prob_above(spot, hi, sd, left)
    elif kind == "between" and lo and hi:
        p = prob_above(spot, lo, sd, left) - prob_above(spot, hi, sd, left)
    else:
        return None
    return min(0.99, max(0.01, p))


# -- sizing ---------------------------------------------------------------------------------------
def kelly_stake(p: float, cost: float, bankroll: float, fraction: float = 0.25, cap: float = 0.02) -> float:
    """Dollars to stake on a contract costing `cost` (price + fee) that pays $1 with probability p.
    Quarter-Kelly, never more than `cap` of the bankroll."""
    if cost <= 0 or cost >= 1 or p <= cost:
        return 0.0
    f = (p - cost) / (1 - cost)
    return max(0.0, min(fraction * f, cap) * bankroll)


# -- learning ---------------------------------------------------------------------------------------
class Platt:
    """Recalibrates a model's probabilities from its own track record:
    p' = sigmoid(a + b * logit(p)), fitted by a few Newton steps on (p, outcome) pairs.
    Until there are enough samples it returns p unchanged."""

    def __init__(self, min_samples: int = 150):
        self.a, self.b, self.n = 0.0, 1.0, 0
        self.min_samples = min_samples

    @staticmethod
    def _sig(z: float) -> float:
        z = max(-35.0, min(35.0, z))
        return 1 / (1 + math.exp(-z))

    @staticmethod
    def _logit(p: float) -> float:
        p = min(0.995, max(0.005, p))
        return math.log(p / (1 - p))

    def fit(self, pairs: list[tuple[float, int]]) -> "Platt":
        self.n = len(pairs)
        if self.n < self.min_samples:
            self.a, self.b = 0.0, 1.0
            return self
        a, b = 0.0, 1.0
        xs = [self._logit(p) for p, _ in pairs]
        ys = [y for _, y in pairs]

        def loss(a, b):
            tot = 0.0
            for x, y in zip(xs, ys):
                q = min(1 - 1e-12, max(1e-12, self._sig(a + b * x)))
                tot -= y * math.log(q) + (1 - y) * math.log(1 - q)
            return tot

        cur = loss(a, b)
        for _ in range(30):
            ga = gb = haa = hab = hbb = 0.0
            for x, y in zip(xs, ys):
                q = self._sig(a + b * x)
                w = q * (1 - q)
                ga += q - y
                gb += (q - y) * x
                haa += w
                hab += w * x
                hbb += w * x * x
            haa += 1e-6
            hbb += 1e-6
            det = haa * hbb - hab * hab
            if abs(det) < 1e-12:
                break
            da = (hbb * ga - hab * gb) / det
            db = (haa * gb - hab * ga) / det
            step = 1.0
            while step > 1e-4:  # damped Newton: only accept steps that improve the fit
                na, nb = a - step * da, b - step * db
                new = loss(na, nb)
                if new <= cur:
                    break
                step /= 2
            else:
                break
            moved = abs(na - a) + abs(nb - b)
            a, b, cur = na, nb, new
            if moved < 1e-7:
                break
        self.a, self.b = a, max(0.2, min(2.0, b))  # keep it sane
        return self

    def __call__(self, p: float) -> float:
        if self.n < self.min_samples:
            return p
        return self._sig(self.a + self.b * self._logit(p))

    def state(self) -> dict:
        return {"a": round(self.a, 4), "b": round(self.b, 4), "samples": self.n, "active": self.n >= self.min_samples}


def brier(pairs: list[tuple[float, int]]) -> float | None:
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs) if pairs else None


class MarketCalibration:
    """How often markets at a given price actually resolved YES, per category.

    Prediction markets are known to misprice long shots and heavy favourites. This measures it on
    Kalshi itself, from the bot's own snapshots: once a (category, price band) has enough settled
    markets AND its real hit rate differs from its price by more than the fee, the scanner may bet
    on it. Until then it only watches."""

    BANDS = [0, .05, .10, .20, .35, .50, .65, .80, .90, .95, 1.0]

    def __init__(self, min_samples: int = 120):
        self.min_samples = min_samples
        self.cells: dict[tuple[str, int], list[float]] = defaultdict(lambda: [0, 0.0, 0])  # n, sum price, yes

    def band(self, price: float) -> int:
        for i in range(len(self.BANDS) - 1):
            if price < self.BANDS[i + 1]:
                return i
        return len(self.BANDS) - 2

    def add(self, category: str, price: float, yes: bool) -> None:
        c = self.cells[(category, self.band(price))]
        c[0] += 1
        c[1] += price
        c[2] += int(yes)

    def estimate(self, category: str, price: float) -> tuple[float | None, int]:
        """Shrunk hit-rate estimate for this price (None until enough data), and the sample size."""
        n, sp, y = self.cells.get((category, self.band(price)), (0, 0.0, 0))
        if n < self.min_samples:
            return None, n
        # Shrink the measured bias toward zero (k pseudo-samples at no bias), then apply to this price.
        bias = (y - sp) / (n + 60)
        return min(0.99, max(0.01, price + bias)), n

    def table(self, min_edge: float = 0.03) -> list[dict]:
        out = []
        for (cat, b), (n, sp, y) in sorted(self.cells.items()):
            avg = sp / n if n else 0.5
            gap = abs(y - sp) / (n + 60)  # same shrunk bias the scanner uses
            out.append({"edge": n >= self.min_samples and gap - fee_each(min(max(avg, 0.01), 0.99)) >= min_edge,
                        "gap": round(gap, 4),"category": cat, "band": f"{self.BANDS[b]:.2f}-{self.BANDS[b + 1]:.2f}", "n": n,
                        "avg_price": round(sp / n, 3) if n else None, "hit_rate": round(y / n, 3) if n else None,
                        "ready": n >= self.min_samples})
        return out
