"""Models, evaluation, the ML filter, and Phase 16 safety constraints."""

from __future__ import annotations

import ast
import inspect
from decimal import Decimal

import pytest

from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.ml import filter as filter_module
from crypto_trading_bot.ml.dataset import FEATURE_SET_VERSION, build_candidates, candidate_features
from crypto_trading_bot.ml.evaluation import evaluate_model, evaluate_split
from crypto_trading_bot.ml.filter import FilterDecision, MLTradeQualityFilter
from crypto_trading_bot.ml.model import (
    BaselineHeuristicModel,
    LogisticRegressionModel,
    TradeQualityModel,
)
from crypto_trading_bot.ml.registry import (
    ModelStatus,
    default_model_registry,
    modes_for_model_status,
)
from crypto_trading_bot.ml.split import chronological_split
from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
from tests.ml.helpers import trend_candles

D = Decimal


def _split():
    cands = build_candidates(
        RegimeTrendContinuationStrategy(),
        trend_candles(),
        config=BacktestConfig(max_holding_bars=12),
    )
    return cands, chronological_split(cands)


def _trained_model() -> LogisticRegressionModel:
    _cands, split = _split()
    x = [candidate_features(c) for c in split.train]
    y = [c.label for c in split.train]
    return LogisticRegressionModel().fit(x, y)


# --- models -----------------------------------------------------------------


def test_baseline_model_is_untrained_and_monotonic_in_rr() -> None:
    m = BaselineHeuristicModel()
    assert m.metadata().trained is False
    low = m.predict_proba({"planned_rr": 0.5, "expected_move_pct": 0.0, "spread_bps": 2})
    high = m.predict_proba({"planned_rr": 3.0, "expected_move_pct": 0.0, "spread_bps": 2})
    assert 0.0 <= low <= 1.0 and 0.0 <= high <= 1.0 and high > low


def test_logistic_model_trains_deterministically() -> None:
    _cands, split = _split()
    x = [candidate_features(c) for c in split.train]
    y = [c.label for c in split.train]
    a = LogisticRegressionModel().fit(x, y)
    b = LogisticRegressionModel().fit(x, y)
    feats = candidate_features(split.test[0])
    assert a.predict_proba(feats) == b.predict_proba(feats)  # deterministic
    assert a.metadata().trained is True


def test_untrained_logistic_refuses_to_predict() -> None:
    with pytest.raises(RuntimeError):
        LogisticRegressionModel().predict_proba({"planned_rr": 1.0})


def test_model_metadata_versioning() -> None:
    meta = _trained_model().metadata()
    assert meta.name == "logistic_regression"
    assert meta.version and meta.feature_set_version and meta.label_def_version
    assert meta.feature_set_version == FEATURE_SET_VERSION


# --- evaluation -------------------------------------------------------------


def test_evaluation_report_structure() -> None:
    _cands, split = _split()
    report = evaluate_model(_trained_model(), split, threshold=0.5).to_dict()
    for key in (
        "model",
        "threshold",
        "split_sizes",
        "split_periods",
        "train",
        "validation",
        "test",
    ):
        assert key in report
    for key in ("test_by_strategy", "test_by_regime", "test_by_side"):
        assert key in report
    test = report["test"]
    for key in (
        "n",
        "positives",
        "negatives",
        "precision",
        "recall",
        "confusion",
        "roc_auc",
        "expectancy_r_accepted",
        "net_expectancy_r",
        "false_positive_rate",
    ):
        assert key in test
    assert set(test["confusion"]) == {"tp", "fp", "tn", "fn"}


def test_evaluation_split_label_distribution() -> None:
    _cands, split = _split()
    m = evaluate_split(_trained_model(), split.test, threshold=0.5)
    assert m.n == m.positives + m.negatives
    assert m.accepted + m.rejected == m.n


# --- filter -----------------------------------------------------------------


def test_filter_approves_above_threshold_rejects_below() -> None:
    high = MLTradeQualityFilter(_HighModel(), threshold=0.5).evaluate({})
    low = MLTradeQualityFilter(_LowModel(), threshold=0.5).evaluate({})
    assert high.approved is True and high.reason_codes == ("approved_by_model",)
    assert low.approved is False and low.reason_codes == ("score_below_threshold",)


def test_filter_logs_score_model_version_reasons() -> None:
    d = MLTradeQualityFilter(_HighModel(), threshold=0.5).evaluate({"planned_rr": 2.0})
    out = d.to_dict()
    assert out["score"] is not None and out["threshold"] == 0.5
    assert out["model_name"] == "high" and out["model_version"] == "9.9.9"
    assert out["feature_set_version"] == FEATURE_SET_VERSION
    assert out["reason_codes"] and out["bot_instance_id"] == "opus"
    assert "secret" not in str(out).lower()  # no secrets logged


def test_filter_rejects_safely_when_model_unavailable_and_required() -> None:
    d = MLTradeQualityFilter(None, required=True).evaluate({})
    assert d.approved is False
    assert d.reason_codes == ("model_unavailable",)
    assert d.fallback_used is True


def test_filter_research_bypass_only_when_explicit_and_not_required() -> None:
    # Silent approval on failure is never allowed: bypass requires explicit opt-in,
    # research_mode, and required=False.
    bypass = MLTradeQualityFilter(None, required=False, allow_research_bypass=True)
    approved = bypass.evaluate({}, research_mode=True)
    assert approved.approved is True
    assert approved.reason_codes == ("model_unavailable", "research_bypass")
    # Without research_mode it still rejects.
    assert bypass.evaluate({}, research_mode=False).approved is False


def test_filter_returns_decision_not_a_trade() -> None:
    d = MLTradeQualityFilter(_HighModel()).evaluate({})
    assert isinstance(d, FilterDecision)
    # No order/signal/quantity/exchange surface on a filter decision.
    assert not hasattr(d, "quantity") and not hasattr(d, "side") and not hasattr(d, "order")


# --- safety: separation, no-online-learning, no demo/live by default --------


def test_filter_module_imports_no_exchange_or_execution() -> None:
    tree = ast.parse(inspect.getsource(filter_module))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    banned = ("exchange", "execution", "requests", "httpx", "socket", "risk")
    assert [m for m in imported if any(b in m for b in banned)] == []


def test_filter_has_no_online_learning_path() -> None:
    # The filter never trains/updates at decision time.
    assert not hasattr(MLTradeQualityFilter, "fit")
    assert not hasattr(MLTradeQualityFilter, "partial_fit")
    assert not hasattr(MLTradeQualityFilter, "update")
    src = inspect.getsource(MLTradeQualityFilter.evaluate)
    assert ".fit(" not in src and "partial_fit" not in src


def test_models_have_no_online_update_method() -> None:
    for model_cls in (BaselineHeuristicModel, LogisticRegressionModel):
        assert not hasattr(model_cls, "partial_fit")
        assert not hasattr(model_cls, "update_online")


def test_default_model_registry_not_approved_for_demo_or_live() -> None:
    reg = default_model_registry()
    assert len(reg) >= 1
    for entry in reg.all():
        modes = entry.allowed_modes()
        assert TradingMode.bybit_demo not in modes
        assert TradingMode.live_mainnet not in modes
        assert entry.status in (ModelStatus.candidate, ModelStatus.challenger)


def test_model_mode_policy_is_conservative() -> None:
    assert modes_for_model_status(ModelStatus.candidate) == frozenset({TradingMode.backtest})
    assert TradingMode.live_mainnet not in modes_for_model_status(ModelStatus.approved_for_demo)
    assert TradingMode.live_mainnet in modes_for_model_status(ModelStatus.approved_for_mainnet)
    assert modes_for_model_status(ModelStatus.disabled) == frozenset()


def test_ml_approval_does_not_bypass_risk_engine() -> None:
    # Even when the ML filter approves, the deterministic risk engine still vetoes.
    from crypto_trading_bot.domain.enums import PositionSide
    from crypto_trading_bot.risk.engine import RiskEngine
    from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal

    approved = MLTradeQualityFilter(_HighModel(), threshold=0.5).evaluate({"planned_rr": 3.0})
    assert approved.approved is True

    proposal = TradeProposal(
        symbol="ETHUSDT",
        side=PositionSide.long,
        entry_price=D("100"),
        stop_loss=D("95"),
        take_profit=D("110"),
    )
    account = AccountState(
        equity=D("100"),
        available_balance=D("100"),
        realized_pnl_today=D("0"),
        realized_pnl_week=D("0"),
        day_start_equity=D("100"),
        week_start_equity=D("100"),
        peak_equity=D("100"),
        consecutive_losses=0,
        open_positions=0,
    )
    decision = RiskEngine().evaluate(
        proposal, account, market=MarketConditions(emergency_stop_active=True)
    )
    assert decision.approved is False  # ML approval cannot override risk
    assert decision.reason is not None and decision.reason.value == "emergency_stop_active"


class _HighModel(TradeQualityModel):
    name = "high"
    version = "9.9.9"

    def predict_proba(self, features: dict[str, float]) -> float:
        return 0.9

    def metadata(self):  # type: ignore[no-untyped-def]
        from crypto_trading_bot.ml.model import ModelMetadata

        return ModelMetadata("high", "9.9.9", FEATURE_SET_VERSION, "lbl_v1", trained=True)


class _LowModel(_HighModel):
    name = "low"

    def predict_proba(self, features: dict[str, float]) -> float:
        return 0.1
