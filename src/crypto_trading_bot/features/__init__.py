"""Market feature & regime detection (Phase 11).

Rule-based, inspectable, deterministic, **no-look-ahead** classification of market
state from candle history. The detector *classifies and explains* — it never places
trades. ``*_no_trade`` regimes and ``no_trade`` are non-tradeable (block new
entries); the risk engine / future strategy router consume this.
"""

from __future__ import annotations

from crypto_trading_bot.features.regime import (
    RegimeConfig,
    RegimeDetector,
    RegimeSnapshot,
)

__all__ = ["RegimeConfig", "RegimeDetector", "RegimeSnapshot"]
