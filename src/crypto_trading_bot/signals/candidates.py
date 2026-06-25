"""CandidateSignal domain object + hard gates + deterministic ranked selection (CLAUDE.md §11).

Decision-cycle flow (the production selection rule - *not* first-valid):

```text
collect candidates from all active symbols
→ apply_hard_gate (reject unsafe candidates)
→ score_candidate (rules score, optional ML, penalties → final_score)
→ rank_and_select (sort by the canonical tie-break, take the top N)
→ portfolio risk approval (elsewhere; risk keeps final authority)
```

A candidate carries only **decision-time** information (CLAUDE.md §8): the feature snapshot and
scores are computed from data available at the signal bar. Outcome labels (realized R, MFE/MAE,
stop-first) are attached later by independent simulation and live on the persistence model, not
here. Every field from the ``CandidateSignal`` spec list is present; unknown ones stay ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from crypto_trading_bot.execution.exit_policy import ExitPolicy
from crypto_trading_bot.scoring.hybrid_score import MLScores, hybrid_score, ml_score
from crypto_trading_bot.scoring.rules_score import Penalties, ScoreComponents, rules_score
from crypto_trading_bot.strategies.base import SignalType

# Regimes in which no entry may be opened. ``transition`` is a state, not a regime, but a candidate
# tagged with it is treated as non-tradeable here too (CLAUDE.md §10).
NO_TRADE_REGIMES = frozenset({"no_trade_chop", "no_trade", "transition"})


class HardRejectionReason(StrEnum):
    """Why a candidate was rejected before scoring. These can never be overridden by ML or score."""

    no_stop = "no_stop"
    invalid_rr = "invalid_rr"
    non_tradeable_regime = "non_tradeable_regime"
    stale_data = "stale_data"
    disabled_symbol = "disabled_symbol"
    excessive_spread = "excessive_spread"
    missing_warmup = "missing_warmup"
    in_transition = "in_transition"


class SelectionStatus(StrEnum):
    """The fate of a candidate within one decision cycle."""

    pending = "pending"
    selected = "selected"
    rejected_hard_gate = "rejected_hard_gate"
    rejected_by_rules = "rejected_by_rules"
    rejected_by_score = "rejected_by_score"
    rejected_by_portfolio = "rejected_by_portfolio"
    skipped_lower_ranked = "skipped_lower_ranked"


@dataclass
class CandidateSignal:
    """One candidate trade proposal from an alpha module, with all CLAUDE.md §11 fields.

    Mutable on purpose: the pipeline fills ``rules_score`` / ``ml_score`` / ``final_score`` /
    ``selection_status`` as the candidate flows through scoring and ranking.
    """

    candidate_id: str
    timestamp: datetime
    symbol: str
    strategy_module: str
    direction: SignalType
    entry_reference_price: Decimal
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    planned_rr: Decimal | None = None
    risk_distance_pct: Decimal | None = None

    # Regime / context snapshot (decision-time only).
    active_regime: str | None = None
    regime_confidence: Decimal | None = None
    regime_scores: dict[str, str] = field(default_factory=dict)
    market_context: dict[str, str] = field(default_factory=dict)
    feature_snapshot: dict[str, float | None] = field(default_factory=dict)

    # Cross-sectional feature positions/percentiles over the active universe (decision-time).
    # 1-based ranks (1 = best); ``None`` when the feature was unavailable.
    relative_strength_rank_1h: int | None = None
    relative_strength_rank_4h: int | None = None
    volume_rank: int | None = None
    liquidity_rank: int | None = None
    volatility_percentile: Decimal | None = None

    # Scoring inputs.
    components: ScoreComponents = field(default_factory=ScoreComponents)
    penalties: Penalties = field(default_factory=Penalties)
    ml: MLScores | None = None

    # Eligibility flags consumed by hard gates (default = safe/eligible).
    is_stale: bool = False
    symbol_enabled: bool = True
    spread_ok: bool = True
    warmup_complete: bool = True
    is_transitioning: bool = False

    # ``liquidity_rank`` above (1 = most liquid) is also the liquidity tie-break in ranking.

    # Computed score outputs (filled by score_candidate).
    rules_score_components: dict[str, str] = field(default_factory=dict)
    rules_score: Decimal | None = None
    ml_expected_R: Decimal | None = None
    ml_probability_positive_R: Decimal | None = None
    ml_probability_stop_first: Decimal | None = None
    ml_score: Decimal | None = None
    correlation_penalty: Decimal | None = None
    slippage_penalty: Decimal | None = None
    crowding_penalty: Decimal | None = None
    transition_penalty: Decimal | None = None
    final_score: Decimal | None = None

    hard_rejection_reason: str | None = None
    selection_status: str = SelectionStatus.pending.value

    # The strategy's own trade management (trailing / breakeven); None = static stop + take-profit.
    exit_policy: ExitPolicy | None = None


def apply_hard_gate(candidate: CandidateSignal) -> HardRejectionReason | None:
    """Return the first hard-gate rejection reason for a candidate, or ``None`` if it passes.

    Hard gates are checked **before** any scoring, so neither a high rules score nor a high ML
    score can ever override them (CLAUDE.md §11-§12). Order is deterministic.
    """
    if candidate.is_stale:
        return HardRejectionReason.stale_data
    if not candidate.symbol_enabled:
        return HardRejectionReason.disabled_symbol
    if not candidate.warmup_complete:
        return HardRejectionReason.missing_warmup
    if not candidate.spread_ok:
        return HardRejectionReason.excessive_spread
    if candidate.is_transitioning:
        return HardRejectionReason.in_transition
    if candidate.active_regime is not None and candidate.active_regime in NO_TRADE_REGIMES:
        return HardRejectionReason.non_tradeable_regime
    if candidate.stop_loss is None:
        return HardRejectionReason.no_stop
    if not _stop_on_correct_side(candidate):
        return HardRejectionReason.invalid_rr
    if candidate.planned_rr is not None and candidate.planned_rr <= 0:
        return HardRejectionReason.invalid_rr
    return None


def _stop_on_correct_side(candidate: CandidateSignal) -> bool:
    stop = candidate.stop_loss
    entry = candidate.entry_reference_price
    if stop is None:
        return False
    if candidate.direction == SignalType.long:
        return stop < entry
    if candidate.direction == SignalType.short:
        return stop > entry
    return False


def score_candidate(candidate: CandidateSignal, *, ml_available: bool = False) -> None:
    """Fill the candidate's rules/ml/final scores in place (CLAUDE.md §11-§12).

    ML is only applied when ``ml_available`` and the candidate carries :class:`MLScores`. ML can
    never lift a candidate whose ``rules_score`` is below the gate - that rule lives in
    :func:`~crypto_trading_bot.scoring.hybrid_score.hybrid_score`.
    """
    rs = rules_score(candidate.components)
    candidate.rules_score = rs
    candidate.rules_score_components = candidate.components.as_dict()

    use_ml = ml_available and candidate.ml is not None
    ml = candidate.ml if use_ml else None
    if ml is not None:
        candidate.ml_expected_R = ml.expected_R
        candidate.ml_probability_positive_R = ml.probability_positive_R
        candidate.ml_probability_stop_first = ml.probability_stop_first
        candidate.ml_score = ml_score(ml)

    candidate.final_score = hybrid_score(rs, candidate.penalties, ml)

    # Record the resolved penalty magnitudes for transparency (each already capped in scoring).
    from crypto_trading_bot.scoring.rules_score import (
        CAP_CORRELATION,
        CAP_CROWDING,
        CAP_SLIPPAGE,
        PENALTY_TRANSITION,
    )

    p = candidate.penalties
    candidate.correlation_penalty = CAP_CORRELATION * _clamp01(p.correlation)
    candidate.slippage_penalty = CAP_SLIPPAGE * _clamp01(p.slippage)
    candidate.crowding_penalty = CAP_CROWDING * _clamp01(p.crowding)
    candidate.transition_penalty = PENALTY_TRANSITION if p.transition else Decimal("0")


def _clamp01(value: Decimal) -> Decimal:
    if value < Decimal("0"):
        return Decimal("0")
    if value > Decimal("1"):
        return Decimal("1")
    return value


@dataclass(frozen=True)
class SelectionResult:
    """The outcome of one ranked decision cycle."""

    selected: list[CandidateSignal]
    rejected: list[CandidateSignal]
    skipped: list[CandidateSignal]
    ranked: list[CandidateSignal]  # all eligible candidates, in ranked order

    def to_dict(self) -> dict[str, object]:
        return {
            "selected": [c.candidate_id for c in self.selected],
            "rejected": [(c.candidate_id, c.selection_status) for c in self.rejected],
            "skipped": [c.candidate_id for c in self.skipped],
            "ranked": [c.candidate_id for c in self.ranked],
        }


def _sort_key(candidate: CandidateSignal) -> tuple[Decimal, int, Decimal, str, str]:
    """Canonical tie-break (CLAUDE.md §11): final DESC, liquidity ASC, conf DESC, symbol/id ASC."""
    final = candidate.final_score if candidate.final_score is not None else Decimal("0")
    conf = candidate.regime_confidence if candidate.regime_confidence is not None else Decimal("0")
    # Unknown liquidity rank sorts last; DESC fields are negated, strings sort ASC naturally.
    liq = candidate.liquidity_rank if candidate.liquidity_rank is not None else 1_000_000
    return (-final, liq, -conf, candidate.symbol, candidate.candidate_id)


def rank_and_select(
    candidates: list[CandidateSignal],
    *,
    max_new: int = 1,
    ml_available: bool = False,
    enforce_thresholds: bool = True,
    rules_gate: Decimal = Decimal("0.62"),
    final_gate: Decimal = Decimal("0.66"),
) -> SelectionResult:
    """Score, gate, rank and select the top ``max_new`` candidates for one decision cycle.

    * Hard gates run first and are absolute (CLAUDE.md §11) - a hard-rejected candidate can never be
      selected regardless of any score.
    * When ``enforce_thresholds`` (production), a survivor needs ``rules_score >= rules_gate`` and
      ``final_score >= final_gate``. The research runner may disable threshold gating while the
      cross-sectional feature pipeline that feeds real component scores is still being built; the
      ranking and ``max_new`` cap always apply.
    * Selection never bypasses portfolio risk - the caller submits the selected candidate(s) to the
      portfolio risk manager, which keeps final authority.
    """
    rejected: list[CandidateSignal] = []
    eligible: list[CandidateSignal] = []

    for candidate in candidates:
        reason = apply_hard_gate(candidate)
        if reason is not None:
            candidate.hard_rejection_reason = reason.value
            candidate.selection_status = SelectionStatus.rejected_hard_gate.value
            rejected.append(candidate)
            continue
        score_candidate(candidate, ml_available=ml_available)
        if enforce_thresholds:
            assert candidate.rules_score is not None and candidate.final_score is not None
            if candidate.rules_score < rules_gate:
                candidate.selection_status = SelectionStatus.rejected_by_rules.value
                rejected.append(candidate)
                continue
            if candidate.final_score < final_gate:
                candidate.selection_status = SelectionStatus.rejected_by_score.value
                rejected.append(candidate)
                continue
        eligible.append(candidate)

    eligible.sort(key=_sort_key)
    selected = eligible[: max(0, max_new)]
    skipped = eligible[max(0, max_new) :]
    for candidate in selected:
        candidate.selection_status = SelectionStatus.selected.value
    for candidate in skipped:
        candidate.selection_status = SelectionStatus.skipped_lower_ranked.value

    return SelectionResult(
        selected=selected, rejected=rejected, skipped=skipped, ranked=list(eligible)
    )
