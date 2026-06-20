"""Runner candidate persistence + real-feature scoring: events, outcomes, and threshold gating."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import select

from crypto_trading_bot.db.models import CandidateEvent
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import DbCandidateSink, ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy
from tests.conftest import alembic_config

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


class _AlwaysLong(Strategy):
    """Long while flat; stop 2% below, target ``reward``% above; optional no-trade regime tag."""

    def __init__(self, *, reward: str = "4", regime: str | None = None) -> None:
        self._reward = D(reward)
        self._regime = regime

    name = "always_long"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        p = history[-1].close
        return Signal(
            SignalType.long,
            stop_loss=p * D("0.98"),
            take_profit=p * (D("1") + self._reward / D("100")),
            regime=self._regime,
        )


def _series(symbol: str, base: float, drift: float, n: int = 60) -> list[Kline]:
    out: list[Kline] = []
    for i in range(n):
        c = D(str(round(base + drift * i, 4)))
        t = _T0 + timedelta(hours=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.h1,
                open_time=t, close_time=t + timedelta(hours=1),
                open=c, high=c * D("1.005"), low=c * D("0.995"), close=c, volume=D(str(5 + i)),
            )
        )
    return out


def _manager(symbols: list[str]) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )


def _runner(strategies: dict[str, Strategy], sink: object, **kw: object) -> PortfolioPaperRunner:
    return PortfolioPaperRunner(
        manager=_manager(list(strategies)),
        strategies=strategies,
        trading_mode=TradingMode.backtest,
        candidate_sink=sink,  # type: ignore[arg-type]
        market_context_symbols=(),  # no BTC/ETH context in these synthetic universes
        **kw,  # type: ignore[arg-type]
    )


def _drift_universe() -> dict[str, list[Kline]]:
    return {
        "AAAUSDT": _series("AAAUSDT", 100, 0.6),
        "BBBUSDT": _series("BBBUSDT", 100, 0.1),
        "CCCUSDT": _series("CCCUSDT", 100, -0.3),
    }


# --- generation / selection persistence -------------------------------------


def test_runner_persists_generated_candidate_events() -> None:
    sink = ListCandidateSink()
    runner = _runner({s: _AlwaysLong() for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")}, sink)
    result = runner.run(_drift_universe())
    assert result.candidates_generated > 0
    assert len(sink.recorded) == result.candidates_generated  # every generated candidate persisted


def test_runner_persists_rejected_candidate_with_rejection_reason() -> None:
    # A strategy that tags its signal with a no-trade regime -> candidate is hard-rejected.
    sink = ListCandidateSink()
    runner = _runner({"AAAUSDT": _AlwaysLong(regime="no_trade_chop")}, sink)
    runner.run({"AAAUSDT": _series("AAAUSDT", 100, 0.5)})
    rejected = [c for c in sink.recorded if c.selection_status == "rejected_hard_gate"]
    assert rejected
    assert all(c.hard_rejection_reason == "non_tradeable_regime" for c in rejected)


def test_runner_marks_selected_candidate_for_execution() -> None:
    sink = ListCandidateSink()
    runner = _runner({s: _AlwaysLong() for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")}, sink)
    runner.run(_drift_universe())
    selected = sink.selected()
    assert selected
    assert all(c.selection_status == "selected" for c in selected)
    assert all(c.rules_score is not None and c.final_score is not None for c in selected)


def test_selected_candidate_outcome_labels_populated_after_trade() -> None:
    sink = ListCandidateSink()
    runner = _runner({s: _AlwaysLong() for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")}, sink)
    result = runner.run(_drift_universe())
    assert result.closed > 0
    assert sink.outcomes  # at least one executed selected trade produced an outcome
    # Every outcome maps to a candidate that was actually selected.
    selected_ids = {c.candidate_id for c in sink.selected()}
    assert set(sink.outcomes).issubset(selected_ids)
    sample = next(iter(sink.outcomes.values()))
    assert sample.realized_R is not None and sample.time_to_exit_bars >= 0


def test_unselected_candidate_outcome_labels_remain_none() -> None:
    sink = ListCandidateSink()
    runner = _runner({s: _AlwaysLong() for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")}, sink)
    runner.run(_drift_universe())
    unselected_ids = {c.candidate_id for c in sink.recorded if c.selection_status != "selected"}
    # No skipped/rejected candidate ever receives an outcome.
    assert unselected_ids.isdisjoint(set(sink.outcomes))


def test_score_component_trace_is_deterministic() -> None:
    # Two identical runs must produce identical score components and feature snapshots.
    def run_once() -> list[tuple[str, str, str]]:
        sink = ListCandidateSink()
        runner = _runner({s: _AlwaysLong() for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")}, sink)
        runner.run(_drift_universe())
        return [
            (c.symbol, str(c.rules_score), str(c.components.relative_strength))
            for c in sink.recorded
        ]

    assert run_once() == run_once()


# --- threshold gating through the runner flag -------------------------------


def test_enforce_thresholds_blocks_low_score_candidates() -> None:
    # A flat universe scores ~0.5 everywhere -> nothing clears the 0.66 final gate.
    sink = ListCandidateSink()
    runner = _runner(
        {s: _AlwaysLong(reward="3") for s in ("AAAUSDT", "BBBUSDT")},
        sink,
        enforce_score_thresholds=True,
    )
    flat = {s: _series(s, 100, 0.0) for s in ("AAAUSDT", "BBBUSDT")}
    result = runner.run(flat)
    assert result.opened == 0
    assert sink.recorded and all(c.selection_status != "selected" for c in sink.recorded)


def test_enforce_thresholds_allows_a_valid_high_score_candidate() -> None:
    # A clear leader (strong relative strength + liquidity + RR) clears the gate and trades.
    sink = ListCandidateSink()
    runner = _runner(
        {s: _AlwaysLong(reward="6") for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")},
        sink,
        enforce_score_thresholds=True,
    )
    result = runner.run(_drift_universe())
    assert result.opened >= 1
    assert sink.selected()


# --- real DB persistence -----------------------------------------------------


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'cand.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


def test_db_sink_writes_candidate_rows_and_outcomes(fresh_db: Database) -> None:
    sink = DbCandidateSink(
        fresh_db, bot_instance_id="opus", session_id="sess-1", trading_mode="backtest"
    )
    runner = _runner({s: _AlwaysLong() for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT")}, sink)
    result = runner.run(_drift_universe())

    with fresh_db.session() as session:
        rows = list(session.scalars(select(CandidateEvent)).all())
    assert len(rows) == result.candidates_generated
    assert all(r.session_id == "sess-1" and r.bot_instance_id == "opus" for r in rows)
    selected = [r for r in rows if r.selected_for_execution]
    assert selected and all(r.selection_status == "selected" for r in selected)
    # Executed selected candidates have their outcome labels filled; the rest stay None.
    labelled = [r for r in rows if r.outcome_R is not None]
    assert labelled and all(r.selected_for_execution for r in labelled)
    assert all(r.outcome_R is None for r in rows if not r.selected_for_execution)
