"""Alpha module contract: regime-gated candidate generators that produce a real setup_quality.

An alpha module looks at one symbol in one regime and decides whether its specific setup is present,
returning an :class:`AlphaResult` with a deterministic ``setup_quality`` in ``[0, 1]`` (plus
trigger quality, planned RR, and the trade geometry). It is **regime-gated**: a module returns
``None`` when the active regime is not one it trades, so the router/runner can try the next module.
When the regime matches but the data is insufficient or a hard condition fails, it returns a result
with ``hard_gate_passed=False`` and a ``rejection_reason`` - never a silent pass.

Nothing here places orders or bypasses risk; modules only score and propose. ``setup_quality`` is a
fixed-weight blend (no PnL fitting), so two identical inputs always yield the same number.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.exit_policy import ExitPolicy
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

_ZERO = Decimal("0")
_ONE = Decimal("1")

# Round-trip taker cost as a fraction of price: fee + half-spread + slippage on BOTH entry and exit,
# kept in sync with the ConservativeCostModel the labeller/backtester use (~17 bps by default). A
# candidate whose expected move is not a healthy multiple of this is a structural loser - fees and
# slippage dominate the (tiny) risk distance regardless of direction - so CLAUDE.md §13 requires
# "expected move >= Nx round-trip cost" as a hard gate. Empirically (run f7c242) candidates with
# expected move < ~3x cost averaged sharply negative R purely from this cost wall.
_COST = ConservativeCostModel()
ROUND_TRIP_COST_RATE = 2 * (_COST.taker_fee_rate + _COST.half_spread_rate + _COST.slippage_rate)
# Minimum tradeable volatility: ATR must be at least this fraction of price. A flat / data-gap
# stretch gives ATR ~ 0, so a 1-ATR-floored stop is ~0, R = pnl/risk explodes (~1e12), and the
# market is untradeable anyway (the move can't clear the cost wall). Every module rejects below it.
MIN_ATR_FRACTION = Decimal("0.0005")  # 0.05% of price


def clamp01(value: Decimal) -> Decimal:
    if value < _ZERO:
        return _ZERO
    if value > _ONE:
        return _ONE
    return value


def rr_quality(rr: Decimal) -> Decimal:
    """Map a planned reward:risk to ``[0, 1]`` (rr 1 -> 0, rr 4 -> 1). Fixed, not fitted."""
    return clamp01((rr - _ONE) / Decimal("3"))


def expected_move_cost_multiple(entry: Decimal, target: Decimal | None) -> Decimal:
    """Distance to target as a multiple of the round-trip cost (0 when no target / bad entry).

    e.g. a value of 3.0 means the planned move to target is 3x the round-trip fee+slippage+spread.
    Used by the alpha modules' §13 cost-multiple hard gate to reject structural cost-wall losers.
    """
    if target is None or entry <= _ZERO or ROUND_TRIP_COST_RATE <= _ZERO:
        return _ZERO
    expected_move = abs(target - entry) / entry
    return expected_move / ROUND_TRIP_COST_RATE


@dataclass(frozen=True)
class AlphaContext:
    """Decision-time inputs for an alpha module (all from candles closed by the decision bar)."""

    symbol: str
    active_regime: ProductionRegime
    regime_confidence: Decimal
    direction: SignalType
    entry: Decimal
    stop: Decimal
    target: Decimal | None
    candles: Sequence[Kline]  # the symbol's history up to (and including) the decision bar
    relative_strength_rank_1h: Decimal = Decimal("0.5")
    relative_strength_rank_4h: Decimal = Decimal("0.5")
    volume_rank: Decimal = Decimal("0.5")
    # The symbol's OWN higher-timeframe (15m+1h) trend in [-1, +1], or None when not computed. The
    # single directional source (regime detector's htf_directional_bias); directional modules gate
    # on it (long only when the symbol's HTF trend is up, short when down, no trade when undecided).
    htf_trend_dir: Decimal | None = None
    # --- Funding/OI overlay (Dataset V2/V3, CLAUDE.md §7) ----------------------------------------
    # Neutral + missing-flagged by default. Only the EXPERIMENTAL FundingOISqueezeContinuation
    # module reads these; production candle-only generation leaves them absent (has_* False), so
    # that module always hard-gate-fails there. Never drop a candidate just for missing funding/OI.
    has_funding: bool = False
    funding_zscore_30d: Decimal = Decimal("0")
    funding_sign: int = 0  # sign of the current funding rate: -1, 0, or +1
    has_open_interest: bool = False
    oi_change_1h: Decimal = Decimal("0")  # fractional OI change over the last 1h (0.05 = +5%)
    # --- Market-shock context (CLAUDE.md §13.5) ------------------------------------------------
    # By default no shock, so the EXPERIMENTAL MarketShockRelativeStrength module stays idle.
    market_shock_active: bool = False
    universe_breadth_stable: bool = False
    return_vs_universe_median: Decimal = Decimal("0")  # symbol shock-window return minus the median
    reclaimed_vwap: bool = False
    holds_higher_low: bool = False

    @property
    def planned_rr(self) -> Decimal:
        risk = abs(self.entry - self.stop)
        if risk <= 0 or self.target is None:
            return _ZERO
        return abs(self.target - self.entry) / risk


@dataclass(frozen=True)
class AlphaResult:
    """An alpha module's verdict on a candidate setup."""

    strategy_module: str
    direction: SignalType
    setup_quality: Decimal
    trigger_quality: Decimal
    rr_planned: Decimal
    entry_planned: Decimal
    stop_planned: Decimal
    tp_planned: Decimal | None
    hard_gate_passed: bool
    rejection_reason: str | None = None
    # Each strategy supplies its OWN trade management (trailing / breakeven). None = a static stop +
    # take-profit (the right exit for a mean-reversion fade); trend/breakout setups attach a runner
    # policy so winners can ride. A shared geometry/exit erases each strategy's edge.
    exit_policy: ExitPolicy | None = None


@runtime_checkable
class AlphaModule(Protocol):
    """A regime-gated setup detector. ``allowed_regimes`` lists the regimes it may trade."""

    name: str
    allowed_regimes: frozenset[ProductionRegime]

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        """Return a scored result, ``None`` (regime/direction not ours), or a hard-gate failure."""
        ...


def evaluate_setup(modules: Sequence[AlphaModule], ctx: AlphaContext) -> AlphaResult | None:
    """Run the first module whose ``allowed_regimes`` contains the active regime.

    Returns that module's result (which may itself be a hard-gate failure), or ``None`` if no module
    trades the active regime at all (so the caller treats setup data as unavailable).
    """
    for module in modules:
        if ctx.active_regime in module.allowed_regimes:
            result = module.evaluate(ctx)
            if result is not None:
                return result
    return None
