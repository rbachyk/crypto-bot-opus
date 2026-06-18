"""Risk-engine configuration with conservative defaults for a ~$100 account.

Capital/loss/leverage limits mirror the typed ``Settings`` (and are pulled from
them via :meth:`RiskConfig.from_settings`). The remaining engine knobs (position
caps, spread/stop bounds, enable flags) live here with conservative defaults.

Anti-escalation by design: sizing uses a fixed fraction of *current* equity, so
risk shrinks after losses and never grows to "recover" them. There is **no**
martingale, averaging-down, grid, or leverage-escalation logic. ``allow_compounding``
is a disabled, documented placeholder only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class RiskConfig:
    # --- capital / loss / leverage (conservative for ~$100) ---------------
    risk_per_trade_pct: Decimal = Decimal("0.5")
    max_risk_per_trade_pct: Decimal = Decimal("1.0")  # hard ceiling on requested risk
    max_daily_loss_pct: Decimal = Decimal("3.0")
    max_weekly_loss_pct: Decimal = Decimal("6.0")
    max_total_drawdown_pct: Decimal = Decimal("15.0")
    max_leverage: Decimal = Decimal("2")

    # --- exposure caps ----------------------------------------------------
    max_open_positions: int = 1
    max_consecutive_losses: int = 4

    # --- data / market filters --------------------------------------------
    max_spread_pct: Decimal = Decimal("0.001")  # 0.1% of price
    max_data_age_seconds: float = 60.0

    # --- stop-distance sanity bounds (fraction of entry price) ------------
    min_stop_distance_pct: Decimal = Decimal("0.0005")  # 0.05%
    max_stop_distance_pct: Decimal = Decimal("0.10")  # 10%

    # --- enable flags / allow-deny lists ----------------------------------
    enable_long: bool = True
    enable_short: bool = True
    enabled_symbols: frozenset[str] | None = None  # None => all allowed
    disabled_symbols: frozenset[str] = field(default_factory=frozenset)
    disabled_strategies: frozenset[str] = field(default_factory=frozenset)

    # --- sizing -----------------------------------------------------------
    qty_precision: Decimal = Decimal("0.000001")
    # Disabled, documented placeholder. The engine never escalates risk.
    allow_compounding: bool = False

    # --- funding/basis carry sizing (delta-neutral, no risk-at-stop) ------
    # A carry is delta-neutral, so it is NOT sized by risk-at-stop. Instead the engine
    # deploys a conservative fraction of equity as perp notional, and requires the tied-up
    # capital (spot leg + perp margin buffer = notional * carry_capital_multiple) to fit
    # within available balance. Defaults are conservative for a ~$100 account.
    carry_capital_pct: Decimal = Decimal("25")  # perp notional as % of equity
    max_carry_capital_pct: Decimal = Decimal("50")  # hard ceiling on requested carry notional
    carry_capital_multiple: Decimal = Decimal("1.5")  # capital tied per unit notional

    def __post_init__(self) -> None:
        if self.risk_per_trade_pct <= 0:
            raise ValueError("risk_per_trade_pct must be positive")
        if self.risk_per_trade_pct > self.max_risk_per_trade_pct:
            raise ValueError("risk_per_trade_pct must not exceed max_risk_per_trade_pct")
        if self.max_open_positions < 1:
            raise ValueError("max_open_positions must be >= 1")
        if self.min_stop_distance_pct >= self.max_stop_distance_pct:
            raise ValueError("min_stop_distance_pct must be < max_stop_distance_pct")

    @classmethod
    def from_settings(cls, settings: Any, **overrides: Any) -> RiskConfig:
        base: dict[str, Any] = {
            "risk_per_trade_pct": Decimal(str(settings.risk_per_trade_pct)),
            "max_daily_loss_pct": Decimal(str(settings.max_daily_loss_pct)),
            "max_weekly_loss_pct": Decimal(str(settings.max_weekly_loss_pct)),
            "max_total_drawdown_pct": Decimal(str(settings.max_total_drawdown_pct)),
            "max_leverage": Decimal(str(settings.max_leverage)),
        }
        base.update(overrides)
        return cls(**base)
