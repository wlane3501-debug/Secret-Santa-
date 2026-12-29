"""Multi-agent intraday trading desk.

Research software. Backtest and paper-trade before risking real money; no
backtest, including the ones this package produces, guarantees future returns.
"""

# Loaded on first use, so small helpers (the keep-alive watcher) don't pull in pandas.
__all__ = ["Desk", "TraderConfig", "run_backtest", "walk_forward"]


def __getattr__(name):
    if name in ("run_backtest", "walk_forward"):
        from . import backtest
        return getattr(backtest, name)
    if name == "TraderConfig":
        from .config import TraderConfig
        return TraderConfig
    if name == "Desk":
        from .orchestrator import Desk
        return Desk
    raise AttributeError(name)
