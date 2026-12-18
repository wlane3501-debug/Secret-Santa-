"""Tier 4 (supervisor staff): the Performance Monitor.

Decides whether the desk deserves live capital right now. It watches every
trade the desk takes (live and shadow) in R-multiples after ALL costs, and
computes the t-statistic of the rolling mean (mean / standard error).

* Live -> shadow as soon as t drops to `pause_t` (edge no longer positive).
* Shadow -> live only once t exceeds `resume_t` (edge statistically convincing).

The asymmetry is deliberate: cheap to stop spending money, expensive to start.
Using t instead of a raw average stops the monitor chasing lucky streaks, which
with ~1R of noise per trade would otherwise dominate any small-sample average.
"""

from __future__ import annotations

import math
from collections import deque

from ..config import MonitorConfig


class PerformanceMonitor:
    def __init__(self, cfg: MonitorConfig):
        self.cfg = cfg
        self.window: deque[float] = deque(maxlen=cfg.window)
        self.live = (not cfg.start_in_shadow) or (not cfg.enabled)
        self.switches: list[tuple[str, str, float]] = []

    @property
    def expectancy(self) -> float:
        return sum(self.window) / len(self.window) if self.window else 0.0

    @property
    def t_stat(self) -> float:
        n = len(self.window)
        if n < 2:
            return 0.0
        m = self.expectancy
        var = sum((x - m) ** 2 for x in self.window) / (n - 1)
        return m / math.sqrt(var / n) if var > 0 else 0.0

    def record(self, r_net: float, when) -> None:
        self.window.append(r_net)
        if not self.cfg.enabled or len(self.window) < self.cfg.min_trades:
            return
        t = self.t_stat
        if self.live and t <= self.cfg.pause_t:
            self.live = False
            self.switches.append((str(when), "to_shadow", round(t, 2)))
        elif not self.live and t >= self.cfg.resume_t:
            self.live = True
            self.switches.append((str(when), "to_live", round(t, 2)))
