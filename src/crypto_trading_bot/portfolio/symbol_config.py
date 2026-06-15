"""Per-symbol configuration for multi-pair architecture (Phase 17).

A :class:`SymbolConfig` holds the static policy for one trading symbol: whether it is
enabled, which trading modes it may run in, exchange metadata (tick/step/min order), and
per-symbol risk caps + pause/kill controls. The :class:`SymbolRegistry` collects them.

**Default posture is conservative:** only ``DEFAULT_SYMBOL`` (ETHUSDT) is enabled; any
other symbol is **disabled by default** and must be explicitly enabled. No symbol allows
``live_mainnet`` by default (mainnet stays behind the separate hard gates).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.risk.models import SymbolRules

_ZERO = Decimal("0")

# Research + already-validated demo for the default symbol; never live_mainnet by default.
_DEFAULT_ALLOWED_MODES: frozenset[TradingMode] = frozenset(
    {TradingMode.backtest, TradingMode.paper, TradingMode.shadow, TradingMode.bybit_demo}
)
# Newly-added symbols: research only until explicitly promoted.
_RESEARCH_ONLY_MODES: frozenset[TradingMode] = frozenset(
    {TradingMode.backtest, TradingMode.paper, TradingMode.shadow}
)


@dataclass(frozen=True)
class SymbolConfig:
    symbol: str
    exchange: str = "bybit"
    market_type: str = "linear_perp"
    enabled: bool = False  # disabled by default; the default symbol is enabled explicitly
    allowed_trading_modes: frozenset[TradingMode] = field(
        default_factory=lambda: _RESEARCH_ONLY_MODES
    )
    # Exchange metadata (0 => unknown / no constraint; live values are **planned**).
    max_leverage: Decimal = Decimal("2")
    min_order_qty: Decimal = _ZERO
    qty_step: Decimal = _ZERO
    tick_size: Decimal = _ZERO
    min_notional: Decimal = _ZERO
    # Per-symbol risk caps (percent of equity).
    max_risk_per_trade_pct: Decimal = Decimal("1.0")
    max_symbol_risk_pct: Decimal = Decimal("1.0")  # cap on open risk-at-stop for this symbol
    max_open_positions: int = 1
    max_daily_loss_pct: Decimal = Decimal("3")
    max_weekly_loss_pct: Decimal = Decimal("6")
    # Strategy / correlation policy.
    allowed_strategies: frozenset[str] = frozenset()  # empty => any registered strategy
    correlation_group: str = "crypto_major"
    # Runtime controls (static defaults; the portfolio state can override at runtime).
    paused: bool = False
    kill_switch: bool = False

    def allows_mode(self, mode: TradingMode) -> bool:
        return mode in self.allowed_trading_modes

    def allows_strategy(self, strategy_name: str) -> bool:
        return not self.allowed_strategies or strategy_name in self.allowed_strategies

    def symbol_rules(self) -> SymbolRules:
        """Exchange-rule view consumed by the deterministic risk engine."""
        return SymbolRules(
            min_order_qty=self.min_order_qty,
            qty_step=self.qty_step,
            min_notional=self.min_notional,
        )

    def metadata(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "exchange": self.exchange,
            "market_type": self.market_type,
            "enabled": self.enabled,
            "allowed_trading_modes": sorted(m.value for m in self.allowed_trading_modes),
            "max_leverage": str(self.max_leverage),
            "min_order_qty": str(self.min_order_qty),
            "qty_step": str(self.qty_step),
            "tick_size": str(self.tick_size),
            "min_notional": str(self.min_notional),
            "max_risk_per_trade_pct": str(self.max_risk_per_trade_pct),
            "max_symbol_risk_pct": str(self.max_symbol_risk_pct),
            "max_open_positions": self.max_open_positions,
            "max_daily_loss_pct": str(self.max_daily_loss_pct),
            "max_weekly_loss_pct": str(self.max_weekly_loss_pct),
            "allowed_strategies": sorted(self.allowed_strategies),
            "correlation_group": self.correlation_group,
            "paused": self.paused,
            "kill_switch": self.kill_switch,
        }


class SymbolRegistry:
    """Ordered collection of :class:`SymbolConfig`, keyed by symbol."""

    def __init__(self, configs: Iterable[SymbolConfig] | None = None) -> None:
        self._configs: dict[str, SymbolConfig] = {}
        for cfg in configs or ():
            self.register(cfg)

    def register(self, config: SymbolConfig) -> SymbolConfig:
        if config.symbol in self._configs:
            raise ValueError(f"symbol already registered: {config.symbol}")
        self._configs[config.symbol] = config
        return config

    def upsert(self, config: SymbolConfig) -> SymbolConfig:
        """Add or replace a symbol's config (e.g. to enable/pause it at runtime)."""
        self._configs[config.symbol] = config
        return config

    def get(self, symbol: str) -> SymbolConfig | None:
        return self._configs.get(symbol)

    def all(self) -> list[SymbolConfig]:
        return [self._configs[s] for s in sorted(self._configs)]

    def enabled(self) -> list[SymbolConfig]:
        return [c for c in self.all() if c.enabled]

    def enabled_symbols(self) -> list[str]:
        return [c.symbol for c in self.enabled()]

    def __len__(self) -> int:
        return len(self._configs)

    def __contains__(self, symbol: object) -> bool:
        return symbol in self._configs


def build_symbol_registry(
    *,
    default_symbol: str = "ETHUSDT",
    symbols: Iterable[str] | None = None,
) -> SymbolRegistry:
    """Build the registry: ``default_symbol`` enabled, **all others disabled**.

    Additional symbols (from settings) are registered so they are *visible*, but enabled
    only for the default symbol — additional symbols must be explicitly enabled later.
    """
    names = list(dict.fromkeys([default_symbol, *(symbols or [])]))
    configs: list[SymbolConfig] = []
    for name in names:
        if name == default_symbol:
            configs.append(
                SymbolConfig(
                    symbol=name,
                    enabled=True,
                    allowed_trading_modes=_DEFAULT_ALLOWED_MODES,
                )
            )
        else:
            configs.append(SymbolConfig(symbol=name, enabled=False))
    return SymbolRegistry(configs)


def build_symbol_registry_from_settings(settings: Any) -> SymbolRegistry:
    return build_symbol_registry(default_symbol=settings.default_symbol, symbols=settings.symbols)
