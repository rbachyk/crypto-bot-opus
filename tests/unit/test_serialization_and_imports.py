"""Regression tests for decimal serialization and clean module imports."""

from __future__ import annotations

import subprocess
import sys
from decimal import Decimal

import pytest

from crypto_trading_bot.serialization import decimal_str

# Each module must import cleanly as the FIRST import in a fresh interpreter
# (guards against analytics<->backtest circular-import regressions).
_MODULES = [
    "crypto_trading_bot.analytics.metrics",
    "crypto_trading_bot.analytics",
    "crypto_trading_bot.backtest.engine",
    "crypto_trading_bot.backtest",
    "crypto_trading_bot.risk",
    "crypto_trading_bot.strategies",
]


@pytest.mark.parametrize("module", _MODULES)
def test_module_imports_in_isolation(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_decimal_str_avoids_scientific_notation() -> None:
    assert decimal_str(Decimal("0E+27")) == "0"
    assert decimal_str(Decimal("0E-28")) == "0"
    assert decimal_str(Decimal("1E+2")) == "100"
    assert decimal_str(Decimal("2.5")) == "2.5"
    assert decimal_str(Decimal("-0.500000")) == "-0.500000"
    assert decimal_str(None) is None
