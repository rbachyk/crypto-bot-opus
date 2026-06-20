"""RulesScoreV1 + hybrid score: fixed weights, penalties, and the ML-cannot-bypass-rules rule."""

from __future__ import annotations

from decimal import Decimal

import pytest

from crypto_trading_bot.scoring.hybrid_score import (
    RULES_GATE,
    MLScores,
    hybrid_score,
    ml_score,
)
from crypto_trading_bot.scoring.rules_score import (
    Penalties,
    ScoreComponents,
    penalty_total,
    rules_score,
)

D = Decimal
pytestmark = pytest.mark.unit


def _ml(er: str, pp: str, ps: str) -> MLScores:
    return MLScores(expected_R=D(er), probability_positive_R=D(pp), probability_stop_first=D(ps))


def test_neutral_components_score_one_half() -> None:
    assert rules_score(ScoreComponents()) == D("0.5")


def test_weights_sum_to_one_perfect_components_score_one() -> None:
    perfect = ScoreComponents(
        regime_confidence=D("1"), setup_quality=D("1"), relative_strength=D("1"),
        liquidity=D("1"), volatility=D("1"), rr=D("1"), market_alignment=D("1"),
    )
    assert rules_score(perfect) == D("1")


def test_components_are_clamped_to_unit_interval() -> None:
    over = ScoreComponents(regime_confidence=D("5"), setup_quality=D("-3"))
    # 5 clamps to 1, -3 clamps to 0; the rest stay 0.5.
    assert rules_score(over) == (
        D("0.22") * D("1") + D("0.18") * D("0") + D("0.18") * D("0.5")
        + D("0.12") * D("0.5") + D("0.10") * D("0.5") + D("0.10") * D("0.5")
        + D("0.10") * D("0.5")
    )


def test_penalty_total_uses_caps() -> None:
    full = Penalties(correlation=D("1"), slippage=D("1"), crowding=D("1"), transition=True)
    assert penalty_total(full) == D("0.20") + D("0.20") + D("0.15") + D("0.15")
    assert penalty_total(Penalties()) == D("0")


def test_ml_score_blends_expected_r_and_probabilities() -> None:
    # expected_R clipped/normalised: +2.0 -> 1.0; prob_positive 1.0; stop_first 0.0.
    s = ml_score(_ml("2.0", "1", "0"))
    assert s == D("0.45") * D("1") + D("0.40") * D("1")  # = 0.85


def test_hybrid_rules_only_when_ml_absent() -> None:
    rs = D("0.80")
    # No ML: final = rules - penalties (rules-only).
    assert hybrid_score(rs, Penalties()) == rs
    assert hybrid_score(rs, Penalties(correlation=D("1"))) == rs - D("0.20")


def test_ml_cannot_lift_a_candidate_below_the_rules_gate() -> None:
    weak = RULES_GATE - D("0.01")
    strong_ml = _ml("2", "1", "0")
    # Even a maximal ML score cannot raise a sub-gate rules score: ML is ignored entirely.
    assert hybrid_score(weak, Penalties(), strong_ml) == weak
    # A candidate at the gate *does* get the ML blend.
    at_gate = RULES_GATE
    blended = hybrid_score(at_gate, Penalties(), strong_ml)
    assert blended == D("0.60") * at_gate + D("0.40") * ml_score(strong_ml)


def test_ml_unavailable_does_not_break_scoring() -> None:
    # hybrid_score must produce a usable number with ml=None for any rules score.
    for rs in (D("0"), D("0.3"), D("0.62"), D("1")):
        out = hybrid_score(rs, Penalties())
        assert D("0") <= out <= D("1")
