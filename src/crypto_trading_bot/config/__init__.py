"""Typed application settings and safety validation."""

from __future__ import annotations

from crypto_trading_bot.config.settings import (
    REQUIRED_MAINNET_ACKNOWLEDGEMENT,
    Settings,
    get_settings,
)

__all__ = [
    "REQUIRED_MAINNET_ACKNOWLEDGEMENT",
    "Settings",
    "get_settings",
]
