"""P2J canonical decision engine: alpha-generated candidates, injectable advisory ML, gating.

The research/paper runner now GENERATES candidates from the alpha modules (real long/short geometry
and module names) instead of scoring a fixed always-long signal. ML is advisory and injectable; it
can never lift a candidate past the rules gate. Offline only - no private Bybit calls.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import MLScorer, PortfolioPaperRunner
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.research.steps import _WarmupOnly, build_research_manager
from crypto_trading_bot.scoring.hybrid_score import MLScores
from crypto_trading_bot.scoring.rules_score import ScoreComponents
from crypto_trading_bot.signals.candidates import (
    CandidateSignal,
    SelectionStatus,
    rank_and_select,
)
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _series(sym: str, n: int, drift: float, seed: int) -> list[Kline]:
    out: list[Kline] = []
    p = 100.0 + seed
    for i in range(n):
        osc = math.sin(i / 15.0) * 0.004
        nxt = p * (1 + drift + osc)
        t = _T0 + timedelta(minutes=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=sym, timeframe=Timeframe.m1,
                open_time=t, close_time=t + timedelta(minutes=1),
                open=D(str(round(p, 4))), high=D(str(round(max(p, nxt) * 1.0008, 4))),
                low=D(str(round(min(p, nxt) * 0.9992, 4))), close=D(str(round(nxt, 4))),
                volume=D(str(5 + i % 7)), turnover=D("500"),
            )
        )
        p = nxt
    return out


def _candles() -> dict[str, list[Kline]]:
    syms = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    # AAAUSDT is a strong, clear uptrend so the regime router reaches trend_up and the (now
    # realistic) pullback module produces continuation-trigger candidates that reach scoring.
    drifts = [0.003, -0.0005, 0.0001]
    return {s: _series(s, 8200, drifts[i], i * 3) for i, s in enumerate(syms)}


def _runner(sink: ListCandidateSink, *, ml_scorer: MLScorer | None = None) -> PortfolioPaperRunner:
    syms = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    return PortfolioPaperRunner(
        manager=build_research_manager(syms), strategies={s: _WarmupOnly() for s in syms},
        trading_mode=TradingMode.backtest, candidate_sink=sink, market_context_symbols=(),
        regime_router=RegimeRouterV2(), alpha_modules=PRODUCTION_MODULES, ml_scorer=ml_scorer,
    )


# --- canonical generation ----------------------------------------------------


def test_research_generation_never_uses_always_long() -> None:
    sink = ListCandidateSink()
    _runner(sink).run_multi_timeframe(_candles())
    assert sink.recorded
    modules = {c.strategy_module for c in sink.recorded}
    assert "always_long" not in modules
    assert "warmup_only" not in modules  # the placeholder strategy never produces a candidate
    assert modules <= {
        "relative_strength_pullback", "compression_breakout_ranked", "failed_breakout_trap",
    }


def test_candidate_strategy_module_is_alpha_module_name() -> None:
    sink = ListCandidateSink()
    _runner(sink).run_multi_timeframe(_candles())
    assert all(
        c.strategy_module in {
            "relative_strength_pullback", "compression_breakout_ranked", "failed_breakout_trap",
        }
        for c in sink.recorded
    )


def test_generation_produces_both_long_and_short() -> None:
    sink = ListCandidateSink()
    result = _runner(sink).run_multi_timeframe(_candles())
    directions = {c.direction for c in sink.recorded}
    assert SignalType.long in directions and SignalType.short in directions
    assert result.candidates_long > 0 and result.candidates_short > 0


def test_gating_stages_are_reported() -> None:
    sink = ListCandidateSink()
    result = _runner(sink).run_multi_timeframe(_candles())
    d = result.to_dict()
    for key in (
        "candidates_generated", "candidates_rules_passed", "candidates_final_passed",
        "candidates_selected", "candidates_executed", "candidates_by_module",
    ):
        assert key in d
    assert result.candidates_generated == len(sink.recorded)


# --- ML advisory, injectable -------------------------------------------------


class _ConstScorer:
    """A deterministic advisory scorer (no model training) for the injection test."""

    def score(self, candidate: CandidateSignal) -> MLScores:
        return MLScores(
            expected_R=D("0.5"), probability_positive_R=D("0.6"), probability_stop_first=D("0.3")
        )


def test_ml_scorer_is_injected_and_applied_in_ranking() -> None:
    sink = ListCandidateSink()
    _runner(sink, ml_scorer=_ConstScorer()).run_multi_timeframe(_candles())
    scored = [c for c in sink.recorded if c.ml_score is not None]
    assert scored, "an injected ML scorer must populate ml_score on ranked candidates"
    assert all(c.ml is not None for c in scored)


def test_no_ml_scorer_is_rules_only() -> None:
    sink = ListCandidateSink()
    _runner(sink, ml_scorer=None).run_multi_timeframe(_candles())
    # With no scorer, no candidate carries ML outputs (ranking is rules-only).
    assert all(c.ml_score is None for c in sink.recorded)


def test_ml_cannot_lift_a_candidate_below_the_rules_gate() -> None:
    # rules_score < 0.62 with very strong ML -> still rejected by the rules gate (ML can't bypass).
    weak = CandidateSignal(
        candidate_id="c1", timestamp=_T0, symbol="AAAUSDT", strategy_module="failed_breakout_trap",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D("99"),
        take_profit=D("103"), planned_rr=D("3"),
        components=ScoreComponents(),  # all-zero components -> rules_score well below 0.62
        ml=MLScores(expected_R=D("2"), probability_positive_R=D("0.99"),
                    probability_stop_first=D("0.01")),
        active_regime="range",
    )
    out = rank_and_select([weak], max_new=1, ml_available=True, enforce_thresholds=True)
    assert weak.rules_score is not None and weak.rules_score < D("0.62")
    assert not out.selected
    assert weak.selection_status == SelectionStatus.rejected_by_rules.value


# --- ranked selection across all symbols (not first-valid) -------------------


def test_ranker_selects_highest_final_score_across_symbols() -> None:
    def cand(cid: str, sym: str, rs: Decimal) -> CandidateSignal:
        return CandidateSignal(
            candidate_id=cid, timestamp=_T0, symbol=sym,
            strategy_module="relative_strength_pullback", direction=SignalType.long,
            entry_reference_price=D("100"), stop_loss=D("99"), take_profit=D("103"),
            planned_rr=D("3"), active_regime="trend_up", regime_confidence=rs,
            components=ScoreComponents(
                regime_confidence=rs, setup_quality=rs, relative_strength=rs, liquidity=rs,
                volatility=rs, rr=rs, market_alignment=rs,
            ),
        )

    low = cand("low", "AAAUSDT", D("0.7"))
    high = cand("high", "ZZZUSDT", D("0.95"))  # later symbol alphabetically, but higher score
    out = rank_and_select([low, high], max_new=1, enforce_thresholds=False)
    assert [c.candidate_id for c in out.selected] == ["high"]  # ranked by score, not first/symbol


# --- demo stays locked -------------------------------------------------------


def test_demo_runner_not_yet_wired_to_canonical_engine() -> None:
    import crypto_trading_bot.execution.demo_runner as demo

    src = Path(demo.__file__).read_text()  # type: ignore[arg-type]
    # Demo must not silently start using the canonical decision engine until explicitly migrated.
    assert "alpha.generator" not in src
    assert "PortfolioPaperRunner" not in src


def test_demo_gate_remains_unimplemented_and_locked() -> None:
    from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS, WorkflowStep

    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS


# --- downloader pagination (public only) -------------------------------------


class _PagingKlines:
    """Fake public kline source: returns up to ``limit`` contiguous 1m bars from ``start``."""

    def __init__(self, total_minutes: int) -> None:
        self.total = total_minutes
        self.calls = 0

    def fetch_klines(self, symbol, timeframe, *, start, end=None, limit=1000):  # type: ignore[no-untyped-def]
        self.calls += 1
        base = _T0
        start_idx = 0 if start is None else max(0, int((start - base).total_seconds() // 60))
        out: list[Kline] = []
        for i in range(start_idx, min(self.total, start_idx + limit)):
            t = base + timedelta(minutes=i)
            if end is not None and t > end:
                break
            out.append(
                Kline(
                    exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                    open_time=t, close_time=t + timedelta(minutes=1), open=D("100"),
                    high=D("101"), low=D("99"), close=D("100"), volume=D("5"), turnover=D("500"),
                )
            )
        return out


def test_downloader_paginates_across_full_range() -> None:
    from crypto_trading_bot.research._bybit_public import BybitPublicAcquisitionClient

    client = BybitPublicAcquisitionClient.__new__(BybitPublicAcquisitionClient)
    fake = _PagingKlines(total_minutes=3500)  # > 3 pages of 1000
    client._klines = fake  # type: ignore[attr-defined]
    start = _T0
    end = _T0 + timedelta(minutes=3499)
    klines = client.fetch_1m("BTCUSDT", start=start, end=end)
    assert len(klines) == 3500  # every bar across the range, de-duplicated
    assert fake.calls >= 4  # multiple pages were fetched (not a single 1000-bar page)
    times = [k.open_time for k in klines]
    assert times == sorted(times) and len(set(times)) == len(times)  # ordered, no duplicates


class _RateLimitThenOk:
    """Fake kline source that raises Bybit's 10006 rate-limit a few times, then serves one page."""

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0

    def fetch_klines(self, symbol, timeframe, *, start, end=None, limit=1000):  # type: ignore[no-untyped-def]
        from crypto_trading_bot.domain.market_data import MarketDataError

        self.calls += 1
        if self.calls <= self.fail_times:
            raise MarketDataError(
                "Bybit API error retCode=10006 retMsg='Too many visits. Exceeded the Rate Limit.'"
            )
        # One short page (< limit) so pagination stops cleanly after recovering.
        return [
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                open_time=_T0, close_time=_T0 + timedelta(minutes=1), open=D("100"),
                high=D("101"), low=D("99"), close=D("100"), volume=D("5"), turnover=D("500"),
            )
        ]


def test_fetch_page_retries_on_rate_limit_then_recovers(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # A 10006 mid-pull must pause and re-fetch the SAME page (preserving progress), not abort the
    # whole symbol. Patch sleep so the exponential backoff does not actually wait.
    import crypto_trading_bot.research._bybit_public as bp

    monkeypatch.setattr(bp.time, "sleep", lambda _s: None)
    client = bp.BybitPublicAcquisitionClient.__new__(bp.BybitPublicAcquisitionClient)
    fake = _RateLimitThenOk(fail_times=3)
    client._klines = fake  # type: ignore[attr-defined]
    klines = client.fetch_1m("BTCUSDT", start=_T0, end=_T0 + timedelta(minutes=10))
    assert len(klines) == 1  # recovered and returned the page
    assert fake.calls == 4  # 3 rate-limited attempts + 1 success (same cursor, no symbol restart)


def test_fetch_page_gives_up_after_max_rate_limit_retries(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import crypto_trading_bot.research._bybit_public as bp
    from crypto_trading_bot.domain.market_data import MarketDataError

    monkeypatch.setattr(bp.time, "sleep", lambda _s: None)
    client = bp.BybitPublicAcquisitionClient.__new__(bp.BybitPublicAcquisitionClient)
    # Never recovers -> after _RATE_LIMIT_PAGE_RETRIES it re-raises (the symbol is marked failed).
    client._klines = _RateLimitThenOk(fail_times=10_000)  # type: ignore[attr-defined]
    with pytest.raises(MarketDataError):
        client.fetch_1m("BTCUSDT", start=_T0, end=_T0 + timedelta(minutes=10))


def test_page_budget_scales_to_multi_year_not_a_fixed_cap() -> None:
    # Regression: a fixed ~277-day (400-page) cap silently truncated multi-year pulls. The budget
    # must be derived from the requested span so a 4-year download is not cut short.
    from crypto_trading_bot.research._bybit_public import (
        _ABS_MAX_PAGES,
        BybitPublicAcquisitionClient,
    )

    start = datetime(2022, 1, 1, tzinfo=UTC)
    four_years = datetime(2026, 1, 1, tzinfo=UTC)
    budget = BybitPublicAcquisitionClient._page_budget(start, four_years)
    # ~2.1M minutes / 1000 per page ≈ 2100 pages — far above the old 400 cap, below the backstop.
    assert budget > 2000
    assert budget <= _ABS_MAX_PAGES
    # A 30-day window stays small (no over-fetching), and end=None falls back to "now".
    assert BybitPublicAcquisitionClient._page_budget(
        start, start + timedelta(days=30)
    ) < 60
