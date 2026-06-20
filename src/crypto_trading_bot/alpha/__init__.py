"""Alpha modules - regime-gated candidate generators with a real setup_quality (CLAUDE.md §13).

Exactly three production-research modules exist (no more without explicit approval):

* :class:`RelativeStrengthPullback` - trend pull-back continuation;
* :class:`CompressionBreakoutRanked` - compression then expansion;
* :class:`FailedBreakoutTrap` - failed range break, faded to the mean.

Modules 4-5 (funding/OI squeeze, market-shock) stay out of this package until their data coverage
is sufficient. Import the contract from :mod:`alpha.base`.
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
from crypto_trading_bot.alpha.relative_strength_pullback import RelativeStrengthPullback

#: The three production-research modules, in evaluation order.
PRODUCTION_MODULES: tuple[AlphaModule, ...] = (
    RelativeStrengthPullback(),
    CompressionBreakoutRanked(),
    FailedBreakoutTrap(),
)

__all__ = [
    "PRODUCTION_MODULES",
    "AlphaContext",
    "AlphaModule",
    "AlphaResult",
    "CompressionBreakoutRanked",
    "FailedBreakoutTrap",
    "RelativeStrengthPullback",
    "evaluate_setup",
]
