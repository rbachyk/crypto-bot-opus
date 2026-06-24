"""Alpha modules - regime-gated candidate generators with a real setup_quality (CLAUDE.md §13).

Exactly five alpha modules exist; only the first three are production-research:

* :class:`RelativeStrengthPullback` - trend pull-back continuation (production);
* :class:`CompressionBreakoutRanked` - compression then expansion (production);
* :class:`FailedBreakoutTrap` - failed range break, faded to the mean (production);
* :class:`FundingOISqueezeContinuation` - crowded funding + rising OI squeeze (EXPERIMENTAL);
* :class:`MarketShockRelativeStrength` - relative strength after a market shock (EXPERIMENTAL).

The two experimental modules (4-5) are implemented to contract but kept OUT of
``PRODUCTION_MODULES``: module 4 needs funding/OI coverage and a separate walk-forward gate, and
module 5 needs market-shock context wired in. They must not be promoted without explicit approval.
Import the contract from :mod:`alpha.base`.
"""

from __future__ import annotations

from crypto_trading_bot.alpha.base import (
    AlphaContext,
    AlphaModule,
    AlphaResult,
    evaluate_setup,
)
from crypto_trading_bot.alpha.compression_breakout_ranked import CompressionBreakoutRanked
from crypto_trading_bot.alpha.failed_breakout_trap import FailedBreakoutTrap
from crypto_trading_bot.alpha.funding_oi_squeeze import FundingOISqueezeContinuation
from crypto_trading_bot.alpha.market_shock_relative_strength import MarketShockRelativeStrength
from crypto_trading_bot.alpha.relative_strength_pullback import RelativeStrengthPullback

#: The three production-research modules, in evaluation order.
PRODUCTION_MODULES: tuple[AlphaModule, ...] = (
    RelativeStrengthPullback(),
    CompressionBreakoutRanked(),
    FailedBreakoutTrap(),
)

#: The two experimental modules - implemented to contract but NOT used in production generation.
EXPERIMENTAL_MODULES: tuple[AlphaModule, ...] = (
    FundingOISqueezeContinuation(),
    MarketShockRelativeStrength(),
)

__all__ = [
    "EXPERIMENTAL_MODULES",
    "PRODUCTION_MODULES",
    "AlphaContext",
    "AlphaModule",
    "AlphaResult",
    "CompressionBreakoutRanked",
    "FailedBreakoutTrap",
    "FundingOISqueezeContinuation",
    "MarketShockRelativeStrength",
    "RelativeStrengthPullback",
    "evaluate_setup",
]
