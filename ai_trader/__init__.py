"""Multi-agent intraday trading desk.

Research software. Backtest and paper-trade before risking real money; no
backtest, including the ones this package produces, guarantees future returns.
"""

from .backtest import run_backtest, walk_forward
from .config import TraderConfig
from .orchestrator import Desk

__all__ = ["Desk", "TraderConfig", "run_backtest", "walk_forward"]
