"""UniverseBuilderV1: exactly 50 eligible symbols, liquidity ranking, fallback file."""

from __future__ import annotations

from decimal import Decimal

import pytest

from crypto_trading_bot.data.historical_csv import SymbolDataQuality
from crypto_trading_bot.data.universe import (
    UNIVERSE_SIZE,
    build_universe,
    load_fallback_universe,
)

D = Decimal
pytestmark = pytest.mark.unit


def _quality(
    symbol: str, qv: int, *, eligible: bool = True, reason: str | None = None
) -> SymbolDataQuality:
    return SymbolDataQuality(
        symbol=symbol, first_timestamp=None, last_timestamp=None,
        total_1m_bars=2000, expected_1m_bars=2000, missing_1m_bars=0, missing_1m_percentage=0.0,
        duplicate_timestamps=0, invalid_ohlcv_rows=0, sufficient_for_warmup=eligible,
        sufficient_for_requested_range=True, is_eligible=eligible,
        rejection_reason=reason if not eligible else None,
        quote_volume_7d=D(str(qv)), quote_volume_30d=D(str(qv * 4)),
    )


def test_fallback_universe_lists_exactly_50_symbols() -> None:
    symbols = load_fallback_universe()
    assert len(symbols) == UNIVERSE_SIZE
    assert symbols[:2] == ["BTCUSDT", "ETHUSDT"]  # market context leads
    assert len(set(symbols)) == UNIVERSE_SIZE  # no duplicates


def test_universe_builder_selects_exactly_50_eligible_symbols() -> None:
    # 60 eligible symbols -> exactly 50 selected, ranked by the liquidity proxy.
    quals = {f"S{i:02d}USDT": _quality(f"S{i:02d}USDT", 1000 - i) for i in range(60)}
    selection = build_universe(quals, size=50)
    assert len(selection.selected) == 50
    assert selection.selected[0] == "S00USDT"  # highest quote volume ranks first
    assert "S59USDT" not in selection.selected  # lowest-volume eligible dropped beyond the top 50


def test_universe_builder_rejects_insufficient_history_symbols() -> None:
    quals = {f"S{i:02d}USDT": _quality(f"S{i:02d}USDT", 1000 - i) for i in range(50)}
    quals["SHORTUSDT"] = _quality("SHORTUSDT", 9999, eligible=False, reason="insufficient_history")
    selection = build_universe(quals, size=50)
    assert "SHORTUSDT" not in selection.selected
    assert selection.rejected["SHORTUSDT"] == "insufficient_history"
    assert len(selection.selected) == 50  # the 50 eligible ones, not the high-volume rejected one
