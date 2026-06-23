"""Candidate hard gates + ranked selection: ranking replaces first-valid; ML can't bypass gates."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from crypto_trading_bot.scoring.hybrid_score import MLScores
from crypto_trading_bot.scoring.rules_score import Penalties, ScoreComponents
from crypto_trading_bot.signals.candidates import (
    CandidateSignal,
    HardRejectionReason,
    SelectionStatus,
    apply_hard_gate,
    rank_and_select,
)
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _ml(er: str, pp: str, ps: str) -> MLScores:
    return MLScores(expected_R=D(er), probability_positive_R=D(pp), probability_stop_first=D(ps))


def _cand(
    cid: str, symbol: str, *, components: ScoreComponents | None = None, **kw: object
) -> CandidateSignal:
    return CandidateSignal(
        candidate_id=cid,
        timestamp=_T,
        symbol=symbol,
        strategy_module="m",
        direction=SignalType.long,
        entry_reference_price=D("100"),
        stop_loss=D("99"),
        take_profit=D("103"),
        planned_rr=D("3"),
        components=components or ScoreComponents(),
        **kw,  # type: ignore[arg-type]
    )


def _strong() -> ScoreComponents:
    return ScoreComponents(
        regime_confidence=D("0.9"), setup_quality=D("0.9"), relative_strength=D("0.9"),
        liquidity=D("0.8"), volatility=D("0.7"), rr=D("0.8"), market_alignment=D("0.8"),
    )


# --- hard gates --------------------------------------------------------------


def test_missing_stop_is_hard_rejected() -> None:
    c = _cand("c1", "AAAUSDT")
    c.stop_loss = None
    assert apply_hard_gate(c) is HardRejectionReason.no_stop


def test_non_tradeable_regime_is_hard_rejected() -> None:
    c = _cand("c1", "AAAUSDT", active_regime="no_trade_chop")
    assert apply_hard_gate(c) is HardRejectionReason.non_tradeable_regime


def test_stale_disabled_spread_warmup_transition_all_gate() -> None:
    rej = HardRejectionReason
    assert apply_hard_gate(_cand("a", "X", is_stale=True)) is rej.stale_data
    assert apply_hard_gate(_cand("b", "X", symbol_enabled=False)) is rej.disabled_symbol
    assert apply_hard_gate(_cand("c", "X", spread_ok=False)) is rej.excessive_spread
    assert apply_hard_gate(_cand("d", "X", warmup_complete=False)) is rej.missing_warmup
    assert apply_hard_gate(_cand("e", "X", is_transitioning=True)) is rej.in_transition


def test_stop_on_wrong_side_is_invalid_rr() -> None:
    c = _cand("c1", "AAAUSDT")
    c.stop_loss = D("101")  # above entry for a long → invalid
    assert apply_hard_gate(c) is HardRejectionReason.invalid_rr


# --- ranked selection --------------------------------------------------------


def test_highest_ranked_valid_candidate_is_selected_not_first() -> None:
    # The weak candidate is first in the list (and alphabetically first) but must NOT win.
    weak = _cand("c-weak", "AAAUSDT", components=ScoreComponents())  # 0.5
    strong = _cand("c-strong", "ZZZUSDT", components=_strong())
    res = rank_and_select([weak, strong], max_new=1, enforce_thresholds=True)
    assert [c.candidate_id for c in res.selected] == ["c-strong"]
    assert strong.selection_status == SelectionStatus.selected.value
    assert weak.selection_status == SelectionStatus.rejected_by_rules.value


def test_first_valid_is_not_automatically_selected() -> None:
    # Two equally-strong candidates; selection is by deterministic tie-break (symbol ASC), not list
    # order. The one appearing first in the list does not automatically win.
    a = _cand("id-2", "BBBUSDT", components=_strong())
    b = _cand("id-1", "AAAUSDT", components=_strong())
    res = rank_and_select([a, b], max_new=1, enforce_thresholds=True)
    assert [c.candidate_id for c in res.selected] == ["id-1"]  # AAAUSDT wins the tie-break
    assert b.symbol == "AAAUSDT"


def test_tie_break_prefers_lower_liquidity_rank_then_symbol() -> None:
    a = _cand("a", "ZZZUSDT", components=_strong(), liquidity_rank=1)
    b = _cand("b", "AAAUSDT", components=_strong(), liquidity_rank=5)
    res = rank_and_select([a, b], max_new=1, enforce_thresholds=True)
    # equal final score → lower liquidity_rank (more liquid) wins before the symbol tie-break.
    assert res.selected[0].candidate_id == "a"


def test_correlation_penalty_changes_the_ranking() -> None:
    # Same component quality; the candidate carrying a correlation penalty must rank lower.
    clean = _cand("clean", "ZZZUSDT", components=_strong())
    penalised = _cand("penalised", "AAAUSDT", components=_strong())
    penalised.penalties = Penalties(correlation=D("1"))  # full -0.20 at final score
    res = rank_and_select([clean, penalised], max_new=1, enforce_thresholds=True)
    assert res.selected[0].candidate_id == "clean"
    assert clean.final_score is not None and penalised.final_score is not None
    assert clean.final_score > penalised.final_score


def test_max_new_caps_selection_and_marks_the_rest_skipped() -> None:
    a = _cand("a", "AAAUSDT", components=_strong())
    b = _cand("b", "BBBUSDT", components=_strong())
    c = _cand("c", "CCCUSDT", components=_strong())
    res = rank_and_select([a, b, c], max_new=1, enforce_thresholds=True)
    assert len(res.selected) == 1
    assert len(res.skipped) == 2
    skipped = SelectionStatus.skipped_lower_ranked.value
    assert all(s.selection_status == skipped for s in res.skipped)


def test_hard_gate_cannot_be_overridden_by_a_high_ml_score() -> None:
    # A candidate in a no-trade regime with a maximal ML expected_R must still be hard-rejected.
    bad = _cand("bad", "AAAUSDT", components=_strong(), active_regime="no_trade_chop")
    bad.ml = _ml("99", "1", "0")
    res = rank_and_select([bad], max_new=1, ml_available=True, enforce_thresholds=True)
    assert res.selected == []
    assert bad.selection_status == SelectionStatus.rejected_hard_gate.value
    assert bad.hard_rejection_reason == HardRejectionReason.non_tradeable_regime.value


def test_ml_unavailable_does_not_break_ranked_selection() -> None:
    strong = _cand("s", "AAAUSDT", components=_strong())
    res = rank_and_select([strong], max_new=1, ml_available=False, enforce_thresholds=True)
    assert res.selected and res.selected[0].rules_score is not None
    assert res.selected[0].ml_score is None  # no ML applied


def test_ml_score_changes_which_candidate_is_selected() -> None:
    # Two candidates with identical (strong) rules scores; only their ML scores differ. Without ML
    # the canonical tie-break picks A (symbol sorts first); with ML, B's higher ml_score makes its
    # final_score win - proving the scorer actually re-orders selection, not just flips a flag.
    def fresh() -> list[CandidateSignal]:
        return [
            _cand("a", "AAAUSDT", components=_strong(), ml=_ml("-0.5", "0.20", "0.80")),  # weak
            _cand("b", "ZZZUSDT", components=_strong(), ml=_ml("1.80", "0.95", "0.05")),  # strong
        ]

    no_ml = rank_and_select(fresh(), max_new=1, ml_available=False, enforce_thresholds=False)
    with_ml = rank_and_select(fresh(), max_new=1, ml_available=True, enforce_thresholds=False)
    assert [c.candidate_id for c in no_ml.selected] == ["a"]   # tie-break: AAAUSDT before ZZZUSDT
    assert [c.candidate_id for c in with_ml.selected] == ["b"]  # ML lifts B's final above A's
