"""Gate A evaluation — backtest → paper promotion criteria (deterministic).

Gate A (``docs/validation_gates.md``) asks one question: does a strategy show a
**cost-adjusted, out-of-sample** edge worth paper-trading? This module turns the
out-of-sample backtest metrics into an explicit pass/fail with per-check reasons. It is
pure (no I/O) and conservative — a strategy passes only if **every** check passes.

A pass here is **not** proof of live edge and never auto-promotes anything; it is the
evidence a human reviews before advancing a strategy's ``validation_status``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.metrics import PerformanceMetrics
from crypto_trading_bot.serialization import decimal_str

_ZERO = Decimal("0")


@dataclass(frozen=True)
class GateACriteria:
    """Conservative thresholds applied to the **out-of-sample** segment."""

    min_oos_trades: int = 30  # enough sample to be meaningful
    min_oos_profit_factor: Decimal = Decimal("1.1")
    max_oos_drawdown_pct: Decimal = Decimal("35")
    require_positive_oos_net: bool = True
    require_positive_oos_expectancy_r: bool = True


@dataclass(frozen=True)
class GateACheck:
    name: str
    passed: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclass(frozen=True)
class GateAEvaluation:
    passed: bool
    checks: tuple[GateACheck, ...]

    @property
    def failed_reasons(self) -> list[str]:
        return [c.name for c in self.checks if not c.passed]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "failed_reasons": self.failed_reasons,
            "checks": [c.to_dict() for c in self.checks],
        }


def evaluate_gate_a(
    oos: PerformanceMetrics, *, criteria: GateACriteria | None = None
) -> GateAEvaluation:
    """Evaluate Gate A against out-of-sample metrics. All checks must pass."""
    c = criteria or GateACriteria()
    checks: list[GateACheck] = []

    checks.append(
        GateACheck(
            "sufficient_oos_trades",
            oos.trade_count >= c.min_oos_trades,
            f"oos_trades={oos.trade_count} (need >= {c.min_oos_trades})",
        )
    )
    if c.require_positive_oos_net:
        checks.append(
            GateACheck(
                "positive_oos_net_profit",
                oos.net_profit > _ZERO,
                f"oos_net_profit={decimal_str(oos.net_profit)} (need > 0)",
            )
        )
    if c.require_positive_oos_expectancy_r:
        checks.append(
            GateACheck(
                "positive_oos_expectancy_r",
                oos.expectancy_r > _ZERO,
                f"oos_expectancy_r={decimal_str(oos.expectancy_r)} (need > 0)",
            )
        )
    pf = oos.profit_factor
    checks.append(
        GateACheck(
            "profit_factor_above_threshold",
            pf is not None and pf >= c.min_oos_profit_factor,
            f"oos_profit_factor={decimal_str(pf)} (need >= {c.min_oos_profit_factor})",
        )
    )
    checks.append(
        GateACheck(
            "drawdown_within_limit",
            oos.max_drawdown_pct <= c.max_oos_drawdown_pct,
            f"oos_max_drawdown_pct={decimal_str(oos.max_drawdown_pct)} "
            f"(need <= {c.max_oos_drawdown_pct})",
        )
    )

    return GateAEvaluation(passed=all(ch.passed for ch in checks), checks=tuple(checks))
