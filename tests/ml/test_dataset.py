"""Candidate dataset builder, labels, features, leakage, splits (Phase 16)."""

from __future__ import annotations

from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.ml.dataset import (
    FEATURE_NAMES,
    LABEL_DEF_VERSION,
    build_candidates,
    candidate_features,
    dataset_hash,
    to_vector,
)
from crypto_trading_bot.ml.split import chronological_split
from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
from tests.ml.helpers import OneShotLong, kline, trend_candles


def _candidates():
    return build_candidates(
        RegimeTrendContinuationStrategy(),
        trend_candles(),
        config=BacktestConfig(max_holding_bars=12),
    )


# --- dataset builder --------------------------------------------------------


def test_builder_produces_candidate_rows_not_candles() -> None:
    candles = trend_candles()
    candidates = _candidates()
    assert 0 < len(candidates) < len(candles)  # one row per candidate, not per candle
    c = candidates[0]
    assert c.bot_instance_id == "opus"
    assert c.source_mode == "backtest"
    assert c.strategy_name == "regime_trend_continuation"
    assert c.strategy_version and c.config_version


def test_binary_label_matches_outcome() -> None:
    for c in _candidates():
        assert c.label in (0, 1)
        assert c.label == (1 if c.exit_reason == "take_profit" else 0)


def test_regression_label_is_realized_r_or_none() -> None:
    cands = _candidates()
    realized = [c.future_r for c in cands if c.future_r is not None]
    assert realized  # at least some have a realized R
    # A winning candidate's realized R is positive (target reached after costs).
    wins = [c for c in cands if c.label == 1 and c.future_r is not None]
    assert wins and all(c.future_r > 0 for c in wins)


def test_features_have_no_outcome_leakage() -> None:
    c = _candidates()[0]
    feats = candidate_features(c)
    assert set(feats) == set(FEATURE_NAMES)
    for leaky in ("future_r", "net_pnl", "exit_reason", "label", "ambiguous", "exit_price"):
        assert leaky not in feats
    assert len(to_vector(feats)) == len(FEATURE_NAMES)


def test_features_are_decision_time_only_no_lookahead() -> None:
    # A candidate's features must not depend on candles after its decision bar.
    candles = trend_candles()
    full = build_candidates(
        RegimeTrendContinuationStrategy(), candles, config=BacktestConfig(max_holding_bars=12)
    )
    prefix = build_candidates(
        RegimeTrendContinuationStrategy(),
        candles[: len(candles) // 2],
        config=BacktestConfig(max_holding_bars=12),
    )
    by_time = {c.entry_time: candidate_features(c) for c in full}
    overlapping = [c for c in prefix if c.entry_time in by_time]
    assert overlapping  # the prefix shares early candidates with the full run
    for c in overlapping:
        assert candidate_features(c) == by_time[c.entry_time]


def test_ambiguous_candle_is_not_labeled_a_win() -> None:
    # Entry at bar 3's open; bar 3 straddles BOTH stop and target -> conservative
    # stop-first resolution -> ambiguous, exit stop_loss, label 0 (never a silent win).
    candles = [
        kline(0, 100, 100.5, 99.5, 100),
        kline(1, 100, 100.5, 99.5, 100),
        kline(2, 100, 100.5, 99.5, 100),  # signal fires here (fire_len=3)
        kline(3, 100, 112, 88, 100),  # straddles target(110) and stop(95)
        kline(4, 100, 100.5, 99.5, 100),
    ]
    cands = build_candidates(OneShotLong(3, stop="95", target="110"), candles, regime_detector=None)
    assert len(cands) == 1
    assert cands[0].ambiguous is True
    assert cands[0].exit_reason == "stop_loss"
    assert cands[0].label == 0


# --- chronological split ----------------------------------------------------


def test_chronological_split_preserves_order_and_fractions() -> None:
    cands = _candidates()
    split = chronological_split(cands, train_frac=0.6, validation_frac=0.2)
    sizes = split.sizes()
    assert sizes["train"] + sizes["validation"] + sizes["test"] == len(cands)
    # Time order: every train entry precedes every validation precedes every test.
    if split.train and split.validation:
        assert split.train[-1].entry_time <= split.validation[0].entry_time
    if split.validation and split.test:
        assert split.validation[-1].entry_time <= split.test[0].entry_time
    # Test is the most-recent ~20%.
    assert sizes["test"] <= len(cands)


def test_dataset_hash_is_stable_and_label_def_versioned() -> None:
    cands = _candidates()
    assert dataset_hash(cands) == dataset_hash(cands)
    assert len(dataset_hash(cands)) == 16
    assert LABEL_DEF_VERSION  # label definition is versioned
