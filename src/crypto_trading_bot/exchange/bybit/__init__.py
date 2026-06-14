"""Bybit adapters.

* ``public`` — read-only market data (Phase 3, no credentials).
* ``rest`` / ``signing`` / ``demo`` / ``mapper`` — authenticated **demo** execution
  (Phase 8). Demo/test environment only; never mainnet. Credentials come from the
  environment and are never logged.
"""

from __future__ import annotations

from crypto_trading_bot.exchange.bybit.demo import DEMO_BASE_URL, BybitDemoExecutionClient
from crypto_trading_bot.exchange.bybit.errors import (
    BybitAPIError,
    BybitAuthError,
    BybitError,
    BybitTransportError,
)
from crypto_trading_bot.exchange.bybit.mapper import (
    ExchangeFill,
    ExchangeOrder,
    ExchangePosition,
    map_order_status,
)
from crypto_trading_bot.exchange.bybit.public import BybitPublicMarketData, map_bybit_kline_row
from crypto_trading_bot.exchange.bybit.rest import BybitRestClient
from crypto_trading_bot.exchange.bybit.signing import sign_v5

__all__ = [
    "DEMO_BASE_URL",
    "BybitAPIError",
    "BybitAuthError",
    "BybitDemoExecutionClient",
    "BybitError",
    "BybitPublicMarketData",
    "BybitRestClient",
    "BybitTransportError",
    "ExchangeFill",
    "ExchangeOrder",
    "ExchangePosition",
    "map_bybit_kline_row",
    "map_order_status",
    "sign_v5",
]
