"""Backtest->paper promotion evidence: baseline beats + value-added (CLAUDE.md §14/§15, R9).

§14 says a strategy may only be *promoted* to paper if its scoring/router selection demonstrably
adds value - not merely if the backtest is profitable. This module turns the candidate dataset
(every candidate, selected and not, with its score + an independent forward label) into that
evidence:

* the **ranked selector** (highest ``final_score`` valid candidate per decision cycle) must beat the
  **first-valid** baseline (the old naive "first candidate that clears the hard gates" rule);
* it must also beat the **random-valid** baseline (a seeded random valid candidate per cycle);
* **scoring/router value added** must be positive - the ranked selector's mean R must exceed the
  mean R of *all* valid candidates (taking any valid candidate, i.e. no score discrimination).

Pure and deterministic: the random-valid baseline uses a fixed seed consumed in sorted-cycle order,
so the same dataset always yields the same verdict. No I/O, no exchange calls. This is decision
*evidence* for the human backtest->paper review; it never places orders or bypasses risk.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

# A baseline comparison needs enough decision cycles to be meaningful; below this the beats are
# reported as not-established (None means, and the boolean criteria, stay False).
MIN_PROMOTION_CYCLES = 30


@dataclass(frozen=True)
class CandidateLabelRow:
    """One labelled candidate for the baseline comparison (all from the candidate dataset)."""

    cycle: str  # the decision-cycle key (decision timestamp); candidates share a cycle by timestamp
    candidate_id: str
    score: float  # final/hybrid score the ranked selector ranks on
    outcome_R: float  # realised R after costs (the independent forward label)
    valid: bool  # cleared the hard gates (a real, tradeable candidate)


@dataclass(frozen=True)
class BaselineComparison:
    """Ranked-selector vs first-valid / random-valid / all-valid baselines (mean realised R)."""

    cycles: int
    ranked_mean_R: float | None
    first_valid_mean_R: float | None
    random_valid_mean_R: float | None
    all_valid_mean_R: float | None
    ranked_beats_first_valid: bool
    ranked_beats_random_valid: bool
    selection_value_added_R: float | None  # ranked_mean - all_valid_mean (scoring/router edge)
    router_value_added_positive: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "cycles": self.cycles,
            "min_cycles": MIN_PROMOTION_CYCLES,
            "ranked_mean_R": self.ranked_mean_R,
            "first_valid_mean_R": self.first_valid_mean_R,
            "random_valid_mean_R": self.random_valid_mean_R,
            "all_valid_mean_R": self.all_valid_mean_R,
            "ranked_beats_first_valid": self.ranked_beats_first_valid,
            "ranked_beats_random_valid": self.ranked_beats_random_valid,
            "selection_value_added_R": self.selection_value_added_R,
            "router_value_added_positive": self.router_value_added_positive,
        }


def _mean(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def baseline_comparison(
    rows: Sequence[CandidateLabelRow], *, rng_seed: int = 42
) -> BaselineComparison:
    """Compare the ranked selector against first-valid / random-valid / all-valid baselines.

    Groups valid candidates by decision cycle; within each cycle the ranked selector takes the
    highest score (ties broken by ``candidate_id`` for determinism), first-valid takes the lowest
    ``candidate_id`` (a stable proxy for evaluation order), and random-valid takes one seeded random
    pick. The all-valid mean is the mean of each cycle's mean R - i.e. PER-CYCLE weighted, exactly
    like the picks (it is the deterministic expectation of the random-valid baseline: "take any
    valid candidate"). Weighting it per-candidate instead would over-count busy cycles and make the
    value-added comparison apples-to-oranges. Beats require strictly greater mean R and at least
    ``MIN_PROMOTION_CYCLES`` cycles.
    """
    by_cycle: dict[str, list[CandidateLabelRow]] = defaultdict(list)
    for row in rows:
        if row.valid:
            by_cycle[row.cycle].append(row)
    cycles = sorted(c for c, group in by_cycle.items() if group)

    rng = random.Random(rng_seed)
    ranked: list[float] = []
    first_valid: list[float] = []
    random_valid: list[float] = []
    all_valid: list[float] = []  # one value per cycle: that cycle's mean valid R (per-cycle weight)
    for cycle in cycles:  # sorted order keeps the seeded random picks deterministic
        group = by_cycle[cycle]
        all_valid.append(sum(r.outcome_R for r in group) / len(group))
        ranked.append(max(group, key=lambda r: (r.score, r.candidate_id)).outcome_R)
        first_valid.append(min(group, key=lambda r: r.candidate_id).outcome_R)
        random_valid.append(rng.choice(group).outcome_R)

    ranked_mean = _mean(ranked)
    first_mean = _mean(first_valid)
    random_mean = _mean(random_valid)
    all_mean = _mean(all_valid)
    enough = len(cycles) >= MIN_PROMOTION_CYCLES

    beats_first = bool(
        enough and ranked_mean is not None and first_mean is not None and ranked_mean > first_mean
    )
    beats_random = bool(
        enough and ranked_mean is not None and random_mean is not None and ranked_mean > random_mean
    )
    value_added = (
        round(ranked_mean - all_mean, 6)
        if ranked_mean is not None and all_mean is not None
        else None
    )
    value_added_positive = bool(enough and value_added is not None and value_added > 0)
    return BaselineComparison(
        cycles=len(cycles),
        ranked_mean_R=ranked_mean,
        first_valid_mean_R=first_mean,
        random_valid_mean_R=random_mean,
        all_valid_mean_R=all_mean,
        ranked_beats_first_valid=beats_first,
        ranked_beats_random_valid=beats_random,
        selection_value_added_R=value_added,
        router_value_added_positive=value_added_positive,
    )
