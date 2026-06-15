"""Gate A evaluation logic (deterministic pass/fail on out-of-sample metrics)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from crypto_trading_bot.backtest.gate_a import GateACriteria, evaluate_gate_a

D = Decimal


def _oos(
    *,
    trades: int = 50,
    net: str = "10",
    exp_r: str = "0.3",
    pf: str | None = "1.5",
    dd_pct: str = "10",
) -> SimpleNamespace:
    # Duck-typed PerformanceMetrics: evaluate_gate_a only reads these five fields.
    return SimpleNamespace(
        trade_count=trades,
        net_profit=D(net),
        expectancy_r=D(exp_r),
        profit_factor=None if pf is None else D(pf),
        max_drawdown_pct=D(dd_pct),
    )


def test_passes_when_all_checks_pass() -> None:
    ev = evaluate_gate_a(_oos())
    assert ev.passed is True
    assert ev.failed_reasons == []
    assert all(c.passed for c in ev.checks)


def test_fails_on_too_few_trades() -> None:
    ev = evaluate_gate_a(_oos(trades=5))
    assert ev.passed is False
    assert "sufficient_oos_trades" in ev.failed_reasons


def test_fails_on_negative_net() -> None:
    ev = evaluate_gate_a(_oos(net="-5"))
    assert ev.passed is False
    assert "positive_oos_net_profit" in ev.failed_reasons


def test_fails_on_negative_expectancy() -> None:
    ev = evaluate_gate_a(_oos(exp_r="-0.1"))
    assert "positive_oos_expectancy_r" in ev.failed_reasons


def test_fails_on_low_profit_factor() -> None:
    ev = evaluate_gate_a(_oos(pf="1.0"))
    assert "profit_factor_above_threshold" in ev.failed_reasons


def test_fails_on_null_profit_factor() -> None:
    ev = evaluate_gate_a(_oos(pf=None))
    assert "profit_factor_above_threshold" in ev.failed_reasons


def test_fails_on_excessive_drawdown() -> None:
    ev = evaluate_gate_a(_oos(dd_pct="60"))
    assert "drawdown_within_limit" in ev.failed_reasons


def test_criteria_are_configurable() -> None:
    strict = GateACriteria(min_oos_trades=100, min_oos_profit_factor=D("2.0"))
    ev = evaluate_gate_a(_oos(trades=50, pf="1.5"), criteria=strict)
    assert ev.passed is False
    assert {"sufficient_oos_trades", "profit_factor_above_threshold"} <= set(ev.failed_reasons)


def test_evaluation_to_dict_structure() -> None:
    d = evaluate_gate_a(_oos()).to_dict()
    assert d["passed"] is True
    assert isinstance(d["checks"], list) and d["checks"]
    assert {"name", "passed", "detail"} <= set(d["checks"][0])
