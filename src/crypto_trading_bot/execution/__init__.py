"""Paper & shadow trading (Phase 6) — simulated execution only.

**No real exchange orders are ever placed**, no Bybit private API is used, and no
API credentials are required. The risk engine remains the final authority. Bybit
*demo* execution begins only in Phase 8. Mainnet stays disabled.
"""

from __future__ import annotations

from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.models import (
    OrderIntent,
    RunConfig,
    RunMode,
    RunResult,
)
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.execution.runner import TradingRunner
from crypto_trading_bot.execution.session import run_trading_session

__all__ = [
    "OperationalRecorder",
    "OrderIntent",
    "RunConfig",
    "RunMode",
    "RunResult",
    "SimulatedBroker",
    "TradingRunner",
    "run_trading_session",
]
