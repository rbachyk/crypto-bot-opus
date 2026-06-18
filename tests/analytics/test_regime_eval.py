"""Regime evaluation harness: distribution, dwell/flip, conditional forward stats, signals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.analytics.regime_eval import (
    _runs,
    evaluate_regimes,
    measure_transition_lag,
)
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe

_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_TF = Timeframe.h1


def _klines(closes: list[float]) -> list[Kline]:
    out: list[Kline] = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        hi = max(o, c) * 1.001
        lo = min(o, c) * 0.999
        out.append(
            Kline(
                exchange=Exchange.bybit,
                symbol="ETHUSDT",
                timeframe=_TF,
                open_time=_T0 + timedelta(hours=i),
                close_time=_T0 + timedelta(hours=i + 1),
                open=Decimal(str(round(o, 4))),
                high=Decimal(str(round(hi, 4))),
                low=Decimal(str(round(lo, 4))),
                close=Decimal(str(round(c, 4))),
                volume=Decimal("100"),
            )
        )
        prev = c
    return out


def test_runs_computes_dwell_lengths() -> None:
    runs = _runs(["a", "a", "b", "a", "a", "a"])
    assert runs["a"] == [2, 3]
    assert runs["b"] == [1]


def test_requires_more_than_window_candles() -> None:
    with pytest.raises(ValueError, match="need more than"):
        evaluate_regimes(_klines([100.0] * 5))


def test_steady_uptrend_classifies_and_predicts_positive_forward_return() -> None:
    closes = [100.0 * (1.01**i) for i in range(80)]  # +1%/bar steady uptrend
    report = evaluate_regimes(_klines(closes), forward_bars=10)
    assert report.bars_classified > 0
    by_regime = {r.regime: r for r in report.regimes}
    assert "trend_up" in by_regime
    tu = by_regime["trend_up"]
    # A real uptrend should precede positive forward returns.
    assert tu.mean_forward_return is not None and tu.mean_forward_return > 0
    assert tu.forward_samples > 0
    assert 0.0 <= report.flip_rate <= 1.0


def test_report_shape_and_transitions() -> None:
    closes = [100.0 * (1.01**i) for i in range(80)]
    report = evaluate_regimes(_klines(closes), forward_bars=10)
    d = report.to_dict()
    assert set(d) >= {
        "symbol",
        "timeframe",
        "bars_classified",
        "forward_bars",
        "flip_rate",
        "regimes",
        "transitions",
        "signals",
    }
    assert d["symbol"] == "ETHUSDT"
    assert d["timeframe"] == "1h"
    # Transition counts are non-negative ints.
    for _from, tos in d["transitions"].items():
        assert all(isinstance(v, int) and v >= 0 for v in tos.values())
    # Signal keys are present (values may be None if a regime never appeared).
    assert "trend_up_minus_down_fwd_return" in d["signals"]


def test_flat_market_has_low_flip_rate() -> None:
    # A perfectly flat series should sit in one regime → flip rate near zero.
    report = evaluate_regimes(_klines([100.0] * 80), forward_bars=10)
    assert report.flip_rate < 0.2


def test_transition_lag_reports_design_latency_and_catches_uptrend() -> None:
    # Flat, then a sustained uptrend → a confirmed switch INTO trend_up to measure.
    closes = [100.0] * 40 + [100.0 * (1.01**k) for k in range(1, 41)]
    lag = measure_transition_lag(_klines(closes), confirm_bars=3, forward_bars=10)
    assert lag["design_latency_bars"] == 3
    assert lag["confirmed_transitions"] <= lag["raw_transitions"]  # hysteresis keeps fewer
    assert 0.0 <= lag["noise_suppression"] <= 1.0
    # A real uptrend confirmed late should still have positive forward return (catches it late).
    assert lag["trend_up_confirmations"] >= 1
    assert lag["post_confirm_fwd_return_trend_up"] is not None
    assert lag["post_confirm_fwd_return_trend_up"] > 0
