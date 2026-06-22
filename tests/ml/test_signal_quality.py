"""P2Q (R6) - offline ML signal-quality model + ML_TRAINING workflow step.

The model trains offline on candidate snapshots and predicts expected_R / P(positive_R) /
P(stop_first); it only feeds the hybrid score, never trades, and can't rescue a weak rules score
(that invariant lives in hybrid_score). The ML_TRAINING step is gated behind ml_ready + gate_a and
walk-forwards (train earlier, validate later), passing only if ml_score is monotone OOS.
"""

from __future__ import annotations

import csv
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.ml.signal_quality import (
    SIGNAL_QUALITY_FEATURES,
    SignalQualityModel,
    SignalQualityScorer,
    candidate_features,
)
from crypto_trading_bot.research.steps import (
    ML_TRAIN_MIN_LABELED_ROWS,
    Progress,
    StepContext,
    step_ml_training,
)
from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS, WorkflowStep, new_run
from crypto_trading_bot.scoring.hybrid_score import RULES_GATE, MLScores, hybrid_score
from crypto_trading_bot.scoring.rules_score import Penalties
from crypto_trading_bot.signals.candidates import CandidateSignal, ScoreComponents
from crypto_trading_bot.strategies.base import SignalType

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _rows(n: int, *, seed: int = 0) -> list[dict[str, object]]:
    """Synthetic labelled candidate rows where outcome tracks rules_score (a learnable signal)."""
    rng = random.Random(seed)
    out: list[dict[str, object]] = []
    for i in range(n):
        rs = rng.random()
        outcome = (rs - 0.5) * 2.0 + rng.gauss(0.0, 0.25)
        row: dict[str, object] = {f: rng.random() for f in SIGNAL_QUALITY_FEATURES}
        row["rules_score"] = rs
        row["timestamp"] = (_T0 + timedelta(minutes=5 * i)).isoformat()
        row["outcome_R"] = round(outcome, 4)
        row["positive_R"] = outcome > 0
        row["hit_stop_first"] = outcome < 0
        out.append(row)
    return out


# --- model ------------------------------------------------------------------


def test_train_predict_persist_is_deterministic(tmp_path: Path) -> None:
    model = SignalQualityModel.train(_rows(200))
    scores = model.predict(_rows(1)[0])
    assert isinstance(scores, MLScores)
    assert Decimal("-5") <= scores.expected_R <= Decimal("5")
    assert Decimal("0") <= scores.probability_positive_R <= Decimal("1")
    path = tmp_path / "m.pkl"
    model.save(path)
    reloaded = SignalQualityModel.load(path)
    assert reloaded.predict(_rows(1)[0]).expected_R == scores.expected_R  # deterministic round-trip


def test_train_rejects_too_few_rows() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        SignalQualityModel.train(_rows(1))


def test_single_class_label_falls_back_without_crashing() -> None:
    rows = _rows(50)
    for r in rows:
        r["positive_R"] = True  # one class only -> constant classifier fallback
    model = SignalQualityModel.train(rows)
    s = model.predict(rows[0])
    assert s.probability_positive_R == Decimal("1")  # constant fallback


def test_scorer_produces_mlscores_but_cannot_bypass_rules_gate() -> None:
    model = SignalQualityModel.train(_rows(200))
    scorer = SignalQualityScorer(model)
    candidate = CandidateSignal(
        candidate_id="c1", timestamp=_T0, symbol="BTCUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=Decimal("100"), stop_loss=Decimal("99"),
        take_profit=Decimal("103"), planned_rr=Decimal("3"), rules_score=Decimal("0.5"),
        components=ScoreComponents(),
    )
    ml = scorer.score(candidate)
    assert isinstance(ml, MLScores)
    # rules_score 0.5 < gate -> a strong ML score cannot lift the final score (hybrid invariant).
    weak = Decimal("0.50")
    strong_ml = MLScores(Decimal("2.0"), Decimal("1.0"), Decimal("0.0"))
    assert weak < RULES_GATE
    assert hybrid_score(weak, Penalties(), strong_ml) == hybrid_score(weak, Penalties(), None)


def test_candidate_features_cover_the_feature_set() -> None:
    candidate = CandidateSignal(
        candidate_id="c", timestamp=_T0, symbol="BTCUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=Decimal("100"), stop_loss=Decimal("99"),
        planned_rr=Decimal("2"), rules_score=Decimal("0.7"), components=ScoreComponents(),
    )
    feats = candidate_features(candidate)
    assert set(SIGNAL_QUALITY_FEATURES) <= set(feats)
    assert feats["rules_score"] == 0.7


# --- ML_TRAINING step (gated, walk-forward) ---------------------------------


def _write_csv(run_dir: Path, rows: list[dict[str, object]]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    cols = ["timestamp", "outcome_R", "positive_R", "hit_stop_first", *SIGNAL_QUALITY_FEATURES]
    with (run_dir / "candidate_events.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


def _ready_run(gate_a: bool = True, ml_ready: bool = True):  # type: ignore[no-untyped-def]
    run = new_run("r", datetime.now(UTC))
    run.gate_results["gate_a_passed"] = gate_a
    run.gate_results["ml_ready"] = ml_ready
    return run


def test_step_blocks_without_gate_a(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    result = step_ml_training(_ready_run(gate_a=False), ctx, Progress())
    assert result.passed is False and result.error == "requires_gate_a_passed"


def test_step_blocks_when_not_ml_ready(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    result = step_ml_training(_ready_run(ml_ready=False), ctx, Progress())
    assert result.passed is False and result.error == "requires_ml_ready_true"


def test_step_blocks_on_too_few_labeled_rows(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    run = _ready_run()
    _write_csv(tmp_path / run.run_id, _rows(50))
    result = step_ml_training(run, ctx, Progress())
    assert result.passed is False and result.error == "insufficient_labeled_rows"
    assert result.summary["required"] == ML_TRAIN_MIN_LABELED_ROWS


def test_step_trains_persists_and_passes_walk_forward(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    run = _ready_run()
    run_dir = tmp_path / run.run_id
    _write_csv(run_dir, _rows(400))
    result = step_ml_training(run, ctx, Progress())
    assert result.passed is True  # OOS score buckets are ordered (signal is learnable)
    assert (run_dir / "signal_quality_model.pkl").is_file()
    report = (run_dir / "ml_training_report.json").read_text()
    assert "oos_score_buckets" in report and "ml_never_trades" in report
    assert result.gate_results["ml_trained"] is True
    # The persisted model loads and scores.
    model = SignalQualityModel.load(run_dir / "signal_quality_model.pkl")
    assert isinstance(model.predict(_rows(1)[0]), MLScores)


# --- workflow wiring --------------------------------------------------------


def test_ml_training_is_implemented_but_still_gated() -> None:
    assert WorkflowStep.ml_training in IMPLEMENTED_STEPS  # unlocked (R6)
    # ...but a fresh run keeps it blocked behind the readiness chain.
    run = new_run("r", datetime.now(UTC))
    assert run.steps[WorkflowStep.ml_training].enabled is False
    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS  # demo/mainnet stay locked
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS


def test_signal_quality_makes_no_exchange_calls() -> None:
    import crypto_trading_bot.ml.signal_quality as mod

    src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
    assert "exchange.bybit" not in src and "place_order" not in src
