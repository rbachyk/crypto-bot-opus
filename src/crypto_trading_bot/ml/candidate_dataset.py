"""Candidate dataset: independent outcome simulation + persistence mapping (CLAUDE.md §11-§12, R3).

The old ML dataset (:mod:`crypto_trading_bot.ml.dataset`) is built from *executed* trades only, so
it can only ever learn from a biased subset and can never learn which of several simultaneous
candidates was best. This module is the unbiased alternative: it labels **every** candidate by
simulating that candidate independently on its own forward candles (whether or not it was the one
actually executed), and maps a candidate + its outcome onto the
:class:`~crypto_trading_bot.db.models.CandidateEvent` persistence row.

The simulation reuses the same conservative broker the backtester trusts (adverse fills, intrabar
stop-first ambiguity), so a candidate's ``realized_R`` is consistent with the rest of the project.
Fill timing is next-bar: the entry fills at the first forward candle's open (CLAUDE.md §8). MFE/MAE
in R are tracked across the holding window. Outcome fields stay ``None`` when the forward window is
empty, so a candidate generated at the very end of the data is still recorded, just unlabeled.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.db.models import CandidateEvent
from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.exit_policy import ExitPolicy
from crypto_trading_bot.execution.models import OrderIntent
from crypto_trading_bot.signals.candidates import CandidateSignal
from crypto_trading_bot.strategies.base import SignalType

_ZERO = Decimal("0")
# The next-bar fill can gap right onto the stop (esp. illiquid small-caps), making the realised risk
# (|fill - stop|) ~ 0 so R = pnl/risk explodes (~1e12). Such an entry is un-fillable - you would
# already be stopped - so skip it rather than label a degenerate outcome. 0.05% of the fill price.
_MIN_RISK_FRACTION = Decimal("0.0005")


@dataclass(frozen=True)
class CandidateOutcome:
    """Independently-simulated outcome labels for one candidate (CLAUDE.md §12)."""

    realized_R: Decimal
    MFE_R: Decimal
    MAE_R: Decimal
    hit_stop_first: bool
    positive_R: bool
    time_to_exit_bars: int


def simulate_candidate_outcome(
    candidate: CandidateSignal,
    forward_candles: Sequence[Kline],
    *,
    cost_model: ConservativeCostModel | None = None,
    max_holding_bars: int | None = None,
    exit_policy: ExitPolicy | None = None,
) -> CandidateOutcome | None:
    """Simulate the candidate on its forward candles and return its outcome labels.

    ``forward_candles`` are the candles strictly *after* the candidate's decision bar (its own
    symbol's future). The entry fills at ``forward_candles[0].open`` (next-bar). Returns ``None`` if
    there is no forward candle to fill on or the candidate lacks a usable stop. ``exit_policy``
    enables trade management (trailing / fee-adjusted breakeven); with ``None`` the exit is the
    fixed stop + take-profit.
    """
    if candidate.stop_loss is None or not forward_candles:
        return None
    if candidate.direction not in (SignalType.long, SignalType.short):
        return None

    entry_candle = forward_candles[0]
    entry_ref = entry_candle.open
    risk_per_unit = abs(entry_ref - candidate.stop_loss)
    if risk_per_unit <= 0 or risk_per_unit < entry_ref * _MIN_RISK_FRACTION:
        return None  # un-fillable: the fill gapped onto the stop, risk ~ 0 (would explode R)

    broker = SimulatedBroker(
        cost_model or ConservativeCostModel(), max_holding_bars=max_holding_bars,
        exit_policy=exit_policy,
    )
    intent = OrderIntent(
        client_order_id=candidate.candidate_id,
        symbol=candidate.symbol,
        side=PositionSide(candidate.direction.value),
        order_type="market",
        quantity=Decimal("1"),
        reference_price=entry_ref,
        stop_loss=candidate.stop_loss,
        take_profit=candidate.take_profit,
        strategy_name=candidate.strategy_module,
        rationale="candidate_outcome_simulation",
    )
    broker.open_position(intent, bar_index=0, when=entry_candle.open_time)

    is_long = candidate.direction == SignalType.long
    mfe_r = _ZERO
    mae_r = _ZERO
    for offset, candle in enumerate(forward_candles):
        favourable = _excursion_r(entry_ref, candle, risk_per_unit, is_long, best=True)
        adverse = _excursion_r(entry_ref, candle, risk_per_unit, is_long, best=False)
        mfe_r = max(mfe_r, favourable)
        mae_r = min(mae_r, adverse)
        resolution = broker.resolve_exit(candle, offset)
        if resolution is not None:
            closed = broker.close_position(resolution, bar_index=offset)
            stop_first = closed.exit_reason.value == "stop_loss"
            return CandidateOutcome(
                realized_R=closed.r_multiple,
                MFE_R=mfe_r,
                MAE_R=mae_r,
                hit_stop_first=stop_first,
                positive_R=closed.r_multiple > 0,
                time_to_exit_bars=offset,
            )
        broker.update_high_water(candle)  # AFTER the exit check -> trailing stays no-lookahead

    # Never resolved within the window: close at the last candle's close, conservatively.
    last = forward_candles[-1]
    from crypto_trading_bot.backtest.models import ExitReason
    from crypto_trading_bot.execution.models import ExitResolution

    closed = broker.close_position(
        ExitResolution(last.close, ExitReason.time_exit, False), bar_index=len(forward_candles) - 1
    )
    return CandidateOutcome(
        realized_R=closed.r_multiple,
        MFE_R=mfe_r,
        MAE_R=mae_r,
        hit_stop_first=False,
        positive_R=closed.r_multiple > 0,
        time_to_exit_bars=len(forward_candles) - 1,
    )


def _excursion_r(
    entry: Decimal, candle: Kline, risk_per_unit: Decimal, is_long: bool, *, best: bool
) -> Decimal:
    """Favourable (``best``) or adverse excursion of a bar, expressed in R."""
    if is_long:
        price = candle.high if best else candle.low
        return (price - entry) / risk_per_unit
    price = candle.low if best else candle.high
    return (entry - price) / risk_per_unit


def candidate_to_event(
    candidate: CandidateSignal,
    *,
    bot_instance_id: str,
    session_id: str | None = None,
    trading_mode: str | None = None,
    outcome: CandidateOutcome | None = None,
) -> CandidateEvent:
    """Map a scored candidate (+ optional simulated outcome) onto a persistence row.

    Decision-time fields are copied verbatim; outcome labels are filled only when ``outcome`` is
    given, so a candidate can be persisted at generation time and updated once simulated.
    """
    scores = candidate.regime_scores
    event = CandidateEvent(
        bot_instance_id=bot_instance_id,
        session_id=session_id,
        candidate_id=candidate.candidate_id,
        timestamp=candidate.timestamp,
        symbol=candidate.symbol,
        strategy_module=candidate.strategy_module,
        direction=candidate.direction.value,
        trading_mode=trading_mode,
        entry_planned=candidate.entry_reference_price,
        stop_planned=candidate.stop_loss,
        tp_planned=candidate.take_profit,
        risk_R=candidate.risk_distance_pct,
        rr_planned=candidate.planned_rr,
        active_regime=candidate.active_regime,
        regime_confidence=candidate.regime_confidence,
        trend_score=_score(scores, "trend_up", "trend"),
        range_score=_score(scores, "range"),
        breakout_score=_score(scores, "breakout_expansion", "breakout"),
        chop_score=_score(scores, "no_trade_chop", "chop"),
        relative_strength_rank_1h=candidate.relative_strength_rank_1h,
        relative_strength_rank_4h=candidate.relative_strength_rank_4h,
        volume_rank=candidate.volume_rank,
        liquidity_rank=candidate.liquidity_rank,
        volatility_percentile=candidate.volatility_percentile,
        setup_quality=candidate.components.setup_quality,
        rules_score=candidate.rules_score,
        ml_expected_R=candidate.ml_expected_R,
        ml_probability_positive_R=candidate.ml_probability_positive_R,
        ml_probability_stop_first=candidate.ml_probability_stop_first,
        hybrid_score=candidate.final_score,
        selection_status=candidate.selection_status,
        selected_for_execution=candidate.selection_status == "selected",
        hard_rejection_reason=candidate.hard_rejection_reason,
        feature_snapshot=dict(candidate.feature_snapshot),
    )
    if outcome is not None:
        event.outcome_R = outcome.realized_R
        event.MFE_R = outcome.MFE_R
        event.MAE_R = outcome.MAE_R
        event.hit_stop_first = outcome.hit_stop_first
        event.positive_R = outcome.positive_R
        event.time_to_exit = outcome.time_to_exit_bars
    return event


def _score(scores: dict[str, str], *keys: str) -> Decimal | None:
    for key in keys:
        if key in scores:
            return Decimal(scores[key])
    return None
