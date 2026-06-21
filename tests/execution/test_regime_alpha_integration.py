"""Integration: regime router + alpha modules feed real regime_confidence / setup_quality."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.scoring.rules_score import Penalties, ScoreComponents
from crypto_trading_bot.signals.candidates import (
    CandidateSignal,
    SelectionStatus,
    rank_and_select,
)
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _bar(s: str, i: int, o: float, c: float, wick: float = 0.0008) -> Kline:
    hi = max(o, c) * (1 + wick)
    lo = min(o, c) * (1 - wick)
    t = _T0 + timedelta(minutes=15 * i)
    return Kline(
        exchange=Exchange.bybit, symbol=s, timeframe=Timeframe.m15,
        open_time=t, close_time=t + timedelta(minutes=15),
        open=D(str(o)), high=D(str(hi)), low=D(str(lo)), close=D(str(c)), volume=D(str(10 + i)),
    )


def _leader(symbol: str, n: int) -> list[Kline]:
    # A clean, high-efficiency uptrend so the router confirms trend_up.
    out: list[Kline] = []
    p = 100.0
    for i in range(n):
        nxt = p * 1.005
        out.append(_bar(symbol, i, p, nxt))
        p = nxt
    return out


def _laggard(symbol: str, n: int, base: float) -> list[Kline]:
    out: list[Kline] = []
    p = base
    for i in range(n):
        nxt = p * 1.0005
        out.append(_bar(symbol, i, p, nxt))
        p = nxt
    return out


class _AlwaysLong(Strategy):
    name = "always_long"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        p = history[-1].close
        return Signal(SignalType.long, stop_loss=p * D("0.98"), take_profit=p * D("1.06"))


def _run(*, enforce: bool = False, n: int = 150) -> tuple[ListCandidateSink, object]:
    symbols = ["AAALEADUSDT", "BBBLAGUSDT", "CCCLAGUSDT"]
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    manager = PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )
    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=manager, strategies={s: _AlwaysLong() for s in symbols},
        trading_mode=TradingMode.backtest, candidate_sink=sink, market_context_symbols=(),
        regime_router=RegimeRouterV2(), alpha_modules=PRODUCTION_MODULES,
        enforce_score_thresholds=enforce,
        allow_single_stream_timeframe_proxy=True,  # these P1B tests use the single-stream proxy
        generate_from_alpha=False,  # legacy generate-then-score path (alpha as scorer) under test
    )
    universe = {
        "AAALEADUSDT": _leader("AAALEADUSDT", n),
        "BBBLAGUSDT": _laggard("BBBLAGUSDT", n, 50.0),
        "CCCLAGUSDT": _laggard("CCCLAGUSDT", n, 70.0),
    }
    result = runner.run(universe)
    return sink, result


def test_candidate_receives_real_regime_confidence_from_router() -> None:
    sink, _ = _run()
    # Every candidate carries a router-sourced confidence; at least one is a real (>0) reading.
    assert sink.recorded
    assert all(c.regime_confidence is not None for c in sink.recorded)
    assert any(c.regime_confidence > D("0") for c in sink.recorded)
    assert any(c.active_regime == "trend_up" for c in sink.recorded)


def test_candidate_receives_real_setup_quality_from_alpha_module() -> None:
    sink, _ = _run()
    # With alpha modules attached, setup_quality is always module-computed - never the 0.5 default.
    assert all(c.components.setup_quality != D("0.5") for c in sink.recorded)
    # The regime/scores were attached too.
    assert any(c.regime_scores for c in sink.recorded)


def test_no_trade_chop_candidate_cannot_execute() -> None:
    sink, _ = _run()
    chop = [c for c in sink.recorded if c.active_regime == "no_trade_chop"]
    assert chop  # warmup bars produce no_trade_chop candidates
    # None of them was ever selected for execution - they are all hard-gate rejected.
    assert all(c.selection_status == SelectionStatus.rejected_hard_gate.value for c in chop)
    assert all(c.candidate_id not in sink.outcomes for c in chop)


def test_transition_candidate_cannot_execute_even_with_high_score() -> None:
    # A transition candidate with otherwise excellent components must still be hard-rejected.
    strong = ScoreComponents(
        regime_confidence=D("0.9"), setup_quality=D("0.9"), relative_strength=D("0.9"),
        liquidity=D("0.9"), volatility=D("0.8"), rr=D("0.9"), market_alignment=D("0.9"),
    )
    c = CandidateSignal(
        candidate_id="t1", timestamp=_T0, symbol="AAAUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D("99"),
        take_profit=D("103"), planned_rr=D("3"), components=strong, is_transitioning=True,
    )
    res = rank_and_select([c], max_new=1, enforce_thresholds=True)
    assert res.selected == []
    assert c.selection_status == SelectionStatus.rejected_hard_gate.value
    assert c.hard_rejection_reason == "in_transition"


def test_score_thresholds_pass_a_high_quality_candidate() -> None:
    # Real regime + setup components push a strong setup over the 0.62/0.66 gates.
    strong = ScoreComponents(
        regime_confidence=D("0.85"), setup_quality=D("0.85"), relative_strength=D("0.9"),
        liquidity=D("0.8"), volatility=D("0.7"), rr=D("0.8"), market_alignment=D("0.7"),
    )
    c = CandidateSignal(
        candidate_id="hi", timestamp=_T0, symbol="AAAUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D("99"),
        take_profit=D("103"), planned_rr=D("3"), components=strong,
    )
    res = rank_and_select([c], max_new=1, enforce_thresholds=True)
    assert res.selected and res.selected[0].candidate_id == "hi"
    assert c.final_score is not None and c.final_score >= D("0.66")


def test_score_thresholds_block_a_low_quality_candidate() -> None:
    weak = ScoreComponents(
        regime_confidence=D("0.2"), setup_quality=D("0.1"), relative_strength=D("0.3"),
        liquidity=D("0.3"), volatility=D("0.3"), rr=D("0.2"), market_alignment=D("0.3"),
    )
    c = CandidateSignal(
        candidate_id="lo", timestamp=_T0, symbol="AAAUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D("99"),
        take_profit=D("101"), planned_rr=D("1"), components=weak, penalties=Penalties(),
    )
    res = rank_and_select([c], max_new=1, enforce_thresholds=True)
    assert res.selected == []
    assert c.selection_status in (
        SelectionStatus.rejected_by_rules.value,
        SelectionStatus.rejected_by_score.value,
    )


def test_candidate_report_includes_regime_and_setup_distributions() -> None:
    from crypto_trading_bot.scoring.diagnostics import score_bucket_report

    sink, _ = _run()
    report = score_bucket_report(sink.recorded).to_dict()
    assert report["by_regime"] and sum(report["by_regime"].values()) == report["total"]
    assert "setup_quality_buckets" in report and sum(report["setup_quality_buckets"].values()) > 0
    assert "regime_confidence_buckets" in report
    assert "selected_by_regime" in report
