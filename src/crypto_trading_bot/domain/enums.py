"""Core domain enumerations.

These are deliberately string-valued enums so they serialize cleanly to JSON,
environment variables, and database columns in later phases.
"""

from __future__ import annotations

from enum import StrEnum


class Environment(StrEnum):
    """Deployment environment.

    ``mainnet`` is the only environment that can touch real funds and is gated
    behind the hard safety checks in :mod:`crypto_trading_bot.config.settings`.
    """

    development = "development"
    demo = "demo"
    mainnet = "mainnet"


class TradingMode(StrEnum):
    """How (and whether) orders reach an exchange.

    * ``backtest`` — historical data only, no instance/account required.
    * ``paper`` — orders simulated internally; no exchange contact.
    * ``shadow`` — theoretical order intents generated but never placed.
    * ``bybit_demo`` — demo/test orders only on Bybit's demo environment.
    * ``live_mainnet`` — real orders; disabled by default, fully gated.
    """

    backtest = "backtest"
    paper = "paper"
    shadow = "shadow"
    bybit_demo = "bybit_demo"
    live_mainnet = "live_mainnet"

    @property
    def is_safe(self) -> bool:
        """True for modes that can never place a real-money order."""
        return self in _SAFE_TRADING_MODES

    @property
    def requires_instance_isolation(self) -> bool:
        """Modes that must carry a ``bot_instance_id`` on every record."""
        return self in _INSTANCE_ISOLATED_MODES

    @property
    def requires_order_prefix(self) -> bool:
        """Modes that place orders and therefore need an ownership prefix."""
        return self in _ORDER_PLACING_MODES


_SAFE_TRADING_MODES = frozenset(
    {
        TradingMode.backtest,
        TradingMode.paper,
        TradingMode.shadow,
        TradingMode.bybit_demo,
    }
)

# Every mode except pure backtesting maintains per-instance operational state.
_INSTANCE_ISOLATED_MODES = frozenset(
    {
        TradingMode.paper,
        TradingMode.shadow,
        TradingMode.bybit_demo,
        TradingMode.live_mainnet,
    }
)

# Modes that actually transmit orders to an exchange (demo or real).
_ORDER_PLACING_MODES = frozenset(
    {
        TradingMode.bybit_demo,
        TradingMode.live_mainnet,
    }
)


class OrderSide(StrEnum):
    buy = "buy"
    sell = "sell"


class PositionSide(StrEnum):
    """Directional side of a futures position / trade proposal."""

    long = "long"
    short = "short"


class ExecState(StrEnum):
    """Lifecycle state of a (demo/live) exchange order. (Phase 8.)"""

    created = "created"
    submitted = "submitted"
    acknowledged = "acknowledged"
    partially_filled = "partially_filled"
    filled = "filled"
    cancel_requested = "cancel_requested"
    cancelled = "cancelled"
    rejected = "rejected"
    expired = "expired"
    failed = "failed"
    unknown_requires_reconciliation = "unknown_requires_reconciliation"


class MarketRegime(StrEnum):
    """Rule-based market state (Phase 11).

    The ``*_no_trade`` regimes and ``no_trade`` are **non-tradeable** — they block new
    entries. The detector only classifies; the risk engine / future strategy router
    consume this. See :meth:`is_tradeable`.
    """

    trend_up = "trend_up"
    trend_down = "trend_down"
    range = "range"
    volatility_expansion = "volatility_expansion"
    volatility_compression = "volatility_compression"
    high_volatility_chop_no_trade = "high_volatility_chop_no_trade"
    low_liquidity_no_trade = "low_liquidity_no_trade"
    abnormal_market_no_trade = "abnormal_market_no_trade"
    no_trade = "no_trade"

    @property
    def is_tradeable(self) -> bool:
        return self in _TRADEABLE_REGIMES


_TRADEABLE_REGIMES = frozenset(
    {
        MarketRegime.trend_up,
        MarketRegime.trend_down,
        MarketRegime.range,
        MarketRegime.volatility_expansion,
        MarketRegime.volatility_compression,
    }
)


class RejectReason(StrEnum):
    """Deterministic reasons the risk engine / pre-trade gates may reject a trade.

    Mirrors the rejection catalogue in CLAUDE.md so later phases can map directly.
    """

    trading_disabled = "trading_disabled"
    new_entries_paused = "new_entries_paused"
    emergency_stop_active = "emergency_stop_active"
    stale_data = "stale_data"
    exchange_disconnected = "exchange_disconnected"
    spread_too_high = "spread_too_high"
    daily_loss_limit_reached = "daily_loss_limit_reached"
    weekly_loss_limit_reached = "weekly_loss_limit_reached"
    total_drawdown_limit_reached = "total_drawdown_limit_reached"
    max_consecutive_losses_reached = "max_consecutive_losses_reached"
    existing_position_conflict = "existing_position_conflict"
    too_many_positions = "too_many_positions"
    invalid_stop_loss = "invalid_stop_loss"
    stop_distance_too_small = "stop_distance_too_small"
    stop_distance_too_large = "stop_distance_too_large"
    risk_too_large = "risk_too_large"
    leverage_too_high = "leverage_too_high"
    insufficient_balance = "insufficient_balance"
    min_order_size_violates_risk = "min_order_size_violates_risk"
    symbol_disabled = "symbol_disabled"
    strategy_disabled = "strategy_disabled"
    long_disabled = "long_disabled"
    short_disabled = "short_disabled"
    mainnet_safety_check_failed = "mainnet_safety_check_failed"
    # --- Phase 17: centralized portfolio risk (multi-pair) ----------------
    global_pause = "global_pause"
    symbol_paused = "symbol_paused"
    symbol_kill_switch = "symbol_kill_switch"
    symbol_mode_not_allowed = "symbol_mode_not_allowed"
    portfolio_risk_exceeded = "portfolio_risk_exceeded"
    symbol_risk_exceeded = "symbol_risk_exceeded"
    max_symbol_positions = "max_symbol_positions"
    correlated_exposure_exceeded = "correlated_exposure_exceeded"
    unknown_state = "unknown_state"
