"""Cross-sectional feature scores: direction-aware ranking, fallbacks, and component effects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.features.cross_sectional import (
    compute_universe_scores,
    market_alignment_score,
    market_bias,
    to_components,
)
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _series(symbol: str, base: float, drift: float, n: int = 60, vol: float = 10.0) -> list[Kline]:
    out: list[Kline] = []
    for i in range(n):
        c = D(str(round(base + drift * i, 4)))
        t = _T0 + timedelta(hours=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.h1,
                open_time=t, close_time=t + timedelta(hours=1),
                open=c, high=c * D("1.005"), low=c * D("0.995"), close=c, volume=D(str(vol)),
            )
        )
    return out


def _comp(scores: object, direction: SignalType, *, bias: Decimal | None = None) -> object:
    return to_components(scores, direction, rr_score=D("0.5"), market_bias_value=bias)  # type: ignore[arg-type]


def _universe() -> dict[str, list[Kline]]:
    # AAA strong leader, CCC flat, EEE laggard.
    return {
        "AAAUSDT": _series("AAAUSDT", 100, 0.5),
        "CCCUSDT": _series("CCCUSDT", 100, 0.0),
        "EEEUSDT": _series("EEEUSDT", 100, -0.4),
    }


def test_relative_strength_rank_1h_ranks_long_candidates_correctly() -> None:
    scores = compute_universe_scores(_universe(), timeframe=Timeframe.h1)
    # Leader should hold the best (rank 1) 1h position; laggard the worst.
    assert scores["AAAUSDT"].rs_rank_pos_1h == 1
    assert scores["EEEUSDT"].rs_rank_pos_1h == 3
    # For a long, the leader's direction-aware relative_strength beats the laggard's.
    lead = _comp(scores["AAAUSDT"], SignalType.long)
    lag = _comp(scores["EEEUSDT"], SignalType.long)
    assert lead.relative_strength > lag.relative_strength


def test_relative_strength_rank_1h_ranks_short_candidates_correctly() -> None:
    scores = compute_universe_scores(_universe(), timeframe=Timeframe.h1)
    # For a short, the laggard (weakest) is the better candidate.
    lead = _comp(scores["AAAUSDT"], SignalType.short)
    lag = _comp(scores["EEEUSDT"], SignalType.short)
    assert lag.relative_strength > lead.relative_strength


def test_volume_rank_affects_score() -> None:
    universe = {
        "HIUSDT": _series("HIUSDT", 100, 0.0, vol=1000.0),
        "LOUSDT": _series("LOUSDT", 100, 0.0, vol=1.0),
    }
    scores = compute_universe_scores(universe, timeframe=Timeframe.h1)
    assert scores["HIUSDT"].volume_rank > scores["LOUSDT"].volume_rank
    assert scores["HIUSDT"].volume_rank_pos == 1


def test_liquidity_rank_affects_score() -> None:
    universe = {
        "HIUSDT": _series("HIUSDT", 100, 0.0, vol=1000.0),
        "LOUSDT": _series("LOUSDT", 100, 0.0, vol=1.0),
    }
    scores = compute_universe_scores(universe, timeframe=Timeframe.h1)
    hi = _comp(scores["HIUSDT"], SignalType.long)
    lo = _comp(scores["LOUSDT"], SignalType.long)
    assert hi.liquidity > lo.liquidity


def test_market_alignment_score_is_direction_aware() -> None:
    up = market_bias({"BTCUSDT": _series("BTCUSDT", 100, 0.5)}, timeframe=Timeframe.h1,
                     symbols=("BTCUSDT",))
    assert up is not None and up > 0
    # An up backdrop helps longs, hurts shorts.
    assert market_alignment_score(up, SignalType.long) > D("0.5")
    assert market_alignment_score(up, SignalType.short) < D("0.5")
    # No context -> neutral.
    assert market_alignment_score(None, SignalType.long) == D("0.5")


def test_relative_strength_uses_supplied_closed_1h_4h_returns() -> None:
    # Identical decision-stream windows would tie the ranks; supplying TRUE closed 1h/4h returns
    # (P1C multi-timeframe) drives the relative-strength ranking instead.
    flat = {s: _series(s, 100, 0.0) for s in ("AUSDT", "BUSDT")}
    scores = compute_universe_scores(
        flat, timeframe=Timeframe.h1,
        returns_1h={"AUSDT": D("0.05"), "BUSDT": D("-0.02")},
        returns_4h={"AUSDT": D("0.08"), "BUSDT": D("-0.03")},
    )
    assert scores["AUSDT"].return_rank_1h > scores["BUSDT"].return_rank_1h
    assert scores["AUSDT"].return_rank_4h > scores["BUSDT"].return_rank_4h
    assert scores["AUSDT"].rs_rank_pos_1h == 1  # leader is rank 1


def test_missing_feature_falls_back_to_one_half() -> None:
    # A single-symbol universe with too little history -> every rank is the neutral 0.5.
    scores = compute_universe_scores({"AAAUSDT": _series("AAAUSDT", 100, 0.5, n=2)},
                                     timeframe=Timeframe.h1)
    s = scores["AAAUSDT"]
    assert s.return_rank_1h == D("0.5") and s.return_rank_4h == D("0.5")
    assert s.volume_rank == D("0.5") and s.liquidity_rank == D("0.5")
    comp = _comp(s, SignalType.long)
    assert comp.relative_strength == D("0.5") and comp.market_alignment == D("0.5")
