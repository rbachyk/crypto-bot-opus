"""RegimeMLConfidenceV1 (CLAUDE.md §10, R7) - bounded ±0.10 overlay, disabled by default.

The overlay may nudge a settled tradeable regime's confidence by at most ±0.10 and nothing else: it
never changes the active regime, never converts no-trade to tradeable, never fires during a
transition or override, and is off unless a model is injected. Offline-trained; no network.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.regime.ml_confidence import (
    MAX_CONFIDENCE_ADJUSTMENT,
    REGIME_CONFIDENCE_FEATURES,
    RegimeConfidenceModel,
    RegimeConfidenceScorer,
    bounded_adjustment,
    directional_efficiency_label,
)
from crypto_trading_bot.regime.router_v2 import ProductionRegime, RegimeRouterV2

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


# --- test doubles + candle builders (mirror test_router_v2) ------------------


class _StubScorer:
    """A fixed-adjustment scorer so the router overlay invariants can be tested in isolation."""

    def __init__(self, adj: float) -> None:
        self._adj = adj

    def adjustment(self, feature_map: Mapping[str, object]) -> float:
        return self._adj


def _bar(i: int, o: float, c: float, wick: float = 0.0006) -> Kline:
    hi, lo = max(o, c) * (1 + wick), min(o, c) * (1 - wick)
    t = _T0 + timedelta(minutes=15 * i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m15,
        open_time=t, close_time=t + timedelta(minutes=15),
        open=D(str(o)), high=D(str(hi)), low=D(str(lo)), close=D(str(c)), volume=D("10"),
    )


def _trend(n: int, drift: float, base: float = 100.0) -> list[Kline]:
    out, p = [], base
    for i in range(n):
        nxt = p * (1 + drift)
        out.append(_bar(i, p, nxt))
        p = nxt
    return out


def _replay(series: Sequence[Kline], router: RegimeRouterV2 | None = None):  # type: ignore[no-untyped-def]
    rt = router or RegimeRouterV2()
    dec = None
    for i in range(80, len(series)):
        dec = rt.update("X", series[i - 1].open_time, series[:i], series[:i])
    return dec


# --- model + helpers --------------------------------------------------------


def test_bounded_adjustment_maps_efficiency_to_pm_010() -> None:
    assert bounded_adjustment(1.0) == MAX_CONFIDENCE_ADJUSTMENT
    assert bounded_adjustment(0.0) == -MAX_CONFIDENCE_ADJUSTMENT
    assert bounded_adjustment(0.5) == 0.0
    assert -MAX_CONFIDENCE_ADJUSTMENT <= bounded_adjustment(5.0) <= MAX_CONFIDENCE_ADJUSTMENT


def test_directional_efficiency_label_is_forward_and_bounded() -> None:
    rising = _trend(20, 0.01)
    eff = directional_efficiency_label(rising)
    assert eff is not None and 0.0 <= eff <= 1.0
    assert eff > 0.9  # clean monotone climb is near-perfectly efficient (guards period off-by-1)
    assert directional_efficiency_label(rising[:2]) is None  # too few forward bars


def test_model_trains_predicts_bounded_and_persists(tmp_path: Path) -> None:
    rng = random.Random(0)
    rows = [
        {**{f: rng.random() for f in REGIME_CONFIDENCE_FEATURES},
         "directional_efficiency": rng.random()}
        for _ in range(200)
    ]
    model = RegimeConfidenceModel.train(rows)
    adj = model.predict_adjustment(rows[0])
    assert -MAX_CONFIDENCE_ADJUSTMENT <= adj <= MAX_CONFIDENCE_ADJUSTMENT
    path = tmp_path / "rc.pkl"
    model.save(path)
    assert RegimeConfidenceModel.load(path).predict_adjustment(rows[0]) == adj  # deterministic


def test_scorer_clamps_to_pm_010() -> None:
    # Even a model whose raw prediction is wild can't exceed the bound (belt-and-suspenders).
    class _WildModel:
        def predict_adjustment(self, feature_map: Mapping[str, object]) -> float:
            return 99.0

    scorer = RegimeConfidenceScorer.__new__(RegimeConfidenceScorer)
    scorer.model = _WildModel()  # type: ignore[assignment]
    assert scorer.adjustment({}) == MAX_CONFIDENCE_ADJUSTMENT


# --- router overlay: disabled by default ------------------------------------


def test_overlay_disabled_by_default_adjustment_is_zero() -> None:
    dec = _replay(_trend(130, 0.004))  # no scorer injected
    assert dec.active_regime == ProductionRegime.trend_up
    assert dec.ml_confidence_adjustment == D("0")


# --- router overlay: applied only to a settled tradeable regime -------------


def test_overlay_nudges_a_settled_tradeable_regime() -> None:
    series = _trend(130, 0.004)
    base = _replay(series, RegimeRouterV2())
    # A clean synthetic trend saturates confidence at 1.0, so use a DOWNWARD nudge to see it move
    # (an upward nudge would clip and prove nothing). The overlay still applies its adjustment.
    nudged = _replay(series, RegimeRouterV2(ml_confidence=_StubScorer(-0.05)))
    assert nudged.active_regime == ProductionRegime.trend_up
    assert nudged.ml_confidence_adjustment == D("-0.05")
    assert nudged.regime_confidence == base.regime_confidence - D("0.05")


def test_router_clamps_a_misbehaving_scorer_to_pm_010() -> None:
    nudged = _replay(_trend(130, 0.004), RegimeRouterV2(ml_confidence=_StubScorer(5.0)))
    assert nudged.ml_confidence_adjustment == D(str(MAX_CONFIDENCE_ADJUSTMENT))


def test_overlay_does_not_change_the_active_regime() -> None:
    series = _trend(130, 0.004)
    base = _replay(series, RegimeRouterV2())
    nudged = _replay(series, RegimeRouterV2(ml_confidence=_StubScorer(0.10)))
    assert nudged.active_regime == base.active_regime  # overlay only touches the confidence number


# --- router overlay: cannot convert no-trade to tradeable / bypass gates ----


def test_overlay_never_applies_in_no_trade_chop_even_with_a_scorer() -> None:
    # Insufficient history forces a no-trade override; a +0.10 scorer must not lift it.
    series = _trend(40, 0.004)
    dec = RegimeRouterV2(ml_confidence=_StubScorer(0.10)).update(
        "X", series[-1].open_time, series, series
    )
    assert dec.active_regime == ProductionRegime.no_trade_chop
    assert dec.ml_confidence_adjustment == D("0")  # overlay cannot convert no-trade -> tradeable
    assert dec.regime_confidence == D("0")


def test_overlay_makes_no_private_exchange_calls() -> None:
    import crypto_trading_bot.regime.ml_confidence as mod

    src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
    assert "exchange.bybit" not in src and "place_order" not in src
