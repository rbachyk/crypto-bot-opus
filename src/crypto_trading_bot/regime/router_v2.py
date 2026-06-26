"""RegimeRouterV2 - stable, score-based, multi-timeframe regime routing (CLAUDE.md §10).

The old detector returns one hard label with no confidence and can flip every candle. This router
fixes both problems:

* it scores **five** production regimes (``trend_up``, ``trend_down``, ``range``,
  ``breakout_expansion``, ``no_trade_chop``) from 15m + 1h features, each in ``[0, 1]``;
* it only *changes* the active regime through **hysteresis** (a candidate must score ``>= 0.67`` in
  3 of the last 5 evaluations), a **minimum dwell** (6 bars), and a **transition** buffer (2 bars
  of no new entries) when moving between materially different regimes;
* it applies **hard no-trade overrides** (insufficient history, extreme wickiness, chaotic
  volatility, conflicting timeframes, too many flips, gaps) that force ``no_trade_chop`` at once.

Stateful per symbol and **no-lookahead**: an evaluation at ``t`` uses only candles closed by ``t``.
``transition`` is an internal *state*, not a regime - during it, entries are blocked but the active
regime label is preserved. Scores are computed in ``float`` and exposed as ``Decimal`` for the
candidate components.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.regime import features as feat
from crypto_trading_bot.regime.ml_confidence import (
    MAX_CONFIDENCE_ADJUSTMENT,
    RegimeConfidenceScorer,
    regime_confidence_features,
)

# ------------------------------------------------------------------ thresholds
ENTER_THRESHOLD = 0.67
EXIT_THRESHOLD = 0.45
CONFIRMATION_WINDOW = 5
CONFIRMATION_REQUIRED = 3
# Fast-confirm path (EXIT-3): a *clearly strong* regime confirms after fewer bars, cutting detector
# lag so a fast move (esp. trend_down) is entered nearer its onset, not after it is spent. It only
# shortcuts when the score is well above the normal enter gate, so marginal signals still need the
# full 3-of-5 and jitter stays bounded (the >4-flips/2h override is the backstop).
STRONG_ENTER_THRESHOLD = 0.80
STRONG_CONFIRM_REQUIRED = 2
MIN_DWELL_BARS = 6
TRANSITION_BARS = 2

MIN_15M_BARS = 80
MIN_1H_BARS = 80
MAX_REGIME_FLIPS_1H = 3
EXTREME_WICK_BODY_RATIO = 2.5  # chop-SCORE wick normaliser (a soft component)
# Hard no-trade OVERRIDE wick threshold - separate and much higher. At 2.5 it fired on ~59% of
# BTC/ETH/SOL bars (crypto is inherently wicky) and forced no-trade, the dominant cause of the 76%
# chop. A genuine doji-storm (don't trade) is ~4x body across 10 bars, not normal price action.
OVERRIDE_WICK_BODY_RATIO = 4.0
EXTREME_VOLATILITY_PERCENTILE = 0.95

_TREND_PERIOD = 20
_RANGE_PERIOD = 20
_COMPRESSION_LOOKBACK = 50
_VOL_LOOKBACK = 60
# A breakout is transient: a `broke` flag set only on the single crossing bar can't satisfy the §10
# 3-of-5 dwell, so breakout_expansion never activated (probe: 0.08% of bars eligible). Treat it as a
# SUSTAINED state - a break within the last _BREAKOUT_WINDOW bars (channel from before that window),
# mirroring the compression module's gate - so the score holds >= ENTER long enough to confirm.
_BREAKOUT_WINDOW = 3

# Regime-score calibration (RegimeScoreV2). The previous composition put trend and range on
# incompatible scales: trend was a SUM of weak ATR-normalised slopes (real ceiling ~0.45) while
# range was a SUM of (1 - x) COMPLEMENTS (real floor ~0.65), so trend could never reach the 0.67
# enter gate and range won argmax ~96% of the time - empirically (run f7c242 + a 9,296-bar real-data
# audit) trend never once scored >= 0.67 on clean 4-15% moves. A direct audit of the inputs also
# found above_ema_fraction was INVERTED in trends (it compared closes to a price-hugging EMA), so it
# was dropped. RegimeScoreV2 builds trend direction from the signals that actually separate trend
# from range on real data: displacement of price from a slow EMA in ATR units (~+/-5 ATR in strong
# trends, ~0 in ranges) and the up/down bar structure, scaled by an efficiency-ratio magnitude.
# Range stays a complement blend but now uses the full-range trend_strength, so it correctly
# collapses during a real trend. The §10 0.67/0.45 thresholds are unchanged - they are simply now
# applied to comparable, calibrated scores (validated by synthetic fixtures + the real-data audit).
_TREND_BASELINE = 50  # slow-EMA baseline span for the htf_directional_bias displacement signal
_DISP_SCALE = 4.0  # ATRs of displacement that saturate the displacement signal to +/-1
_NET_SCALE = 4.0  # ATRs of NET directional travel over the window that saturate the trend signal
_TREND_GAIN = 1.4  # so a clear trend (~4 ATR net travel, ER ~0.45) clears the 0.67 gate solidly
# Higher-timeframe directional context - the SINGLE source of trade direction, used by the
# directional gate and the market_alignment score. Applied to the SYMBOL's OWN 15m + 1h (no coin
# tracks BTC/ETH closely enough for a market backdrop to gate it). A 5m decision system, so it reads
# 15m + 1h (§6), 1h-weighted (the slower frame leads): signed price displacement from a slow EMA in
# ATR units, blended and saturated to [-1, +1] (+ up, - down, ~0 = no clear trend).
_HTF_W_15M = 0.3
_HTF_W_1H = 0.7
_HTF_DISP_SCALE = 4.0


def htf_directional_bias(
    candles_15m: Sequence[Kline], candles_1h: Sequence[Kline]
) -> float:
    """A symbol's higher-timeframe trend in ``[-1, +1]`` (up positive), from its own 15m + 1h.

    The same robust direction signal RegimeScoreV2 uses (ATR-displacement of price from a slow EMA),
    blended ``0.3*15m + 0.7*1h`` so it leans on the slower frame, saturated at ``_HTF_DISP_SCALE``
    ATR. Unlike the regime CLASSIFICATION (range-biased), this is the raw displacement, so a mild
    drift the router labels ``range`` still reads clearly up/down here - the directional gate input.
    """
    disp15 = feat.ema_distance_atr(
        candles_15m, baseline_span=_TREND_BASELINE, atr_period=_TREND_PERIOD
    )
    disp1h = feat.ema_distance_atr(
        candles_1h, baseline_span=_TREND_BASELINE, atr_period=_TREND_PERIOD
    )
    blended = (_HTF_W_15M * disp15 + _HTF_W_1H * disp1h) / _HTF_DISP_SCALE
    return max(-1.0, min(1.0, blended))


class ProductionRegime(StrEnum):
    """The five regimes a strategy may be gated to. ``transition`` is a state, not a regime."""

    trend_up = "trend_up"
    trend_down = "trend_down"
    range = "range"
    breakout_expansion = "breakout_expansion"
    no_trade_chop = "no_trade_chop"


_TRADEABLE = frozenset(
    {
        ProductionRegime.trend_up,
        ProductionRegime.trend_down,
        ProductionRegime.range,
        ProductionRegime.breakout_expansion,
    }
)


@dataclass(frozen=True)
class RegimeScores:
    """Raw ``[0, 1]`` scores for the five regimes (trend split into up/down internally)."""

    trend_up: float
    trend_down: float
    range: float
    breakout: float
    chop: float

    def best(self) -> tuple[ProductionRegime, float]:
        options = (
            (ProductionRegime.trend_up, self.trend_up),
            (ProductionRegime.trend_down, self.trend_down),
            (ProductionRegime.range, self.range),
            (ProductionRegime.breakout_expansion, self.breakout),
            (ProductionRegime.no_trade_chop, self.chop),
        )
        return max(options, key=lambda kv: (kv[1], kv[0].value))

    def score_of(self, regime: ProductionRegime) -> float:
        return {
            ProductionRegime.trend_up: self.trend_up,
            ProductionRegime.trend_down: self.trend_down,
            ProductionRegime.range: self.range,
            ProductionRegime.breakout_expansion: self.breakout,
            ProductionRegime.no_trade_chop: self.chop,
        }[regime]


@dataclass(frozen=True)
class RegimeDecision:
    """The router's output for one symbol at one timestamp."""

    symbol: str
    timestamp: datetime
    active_regime: ProductionRegime
    candidate_regime: ProductionRegime
    regime_confidence: Decimal
    trend_score: Decimal
    trend_up_score: Decimal
    trend_down_score: Decimal
    range_score: Decimal
    breakout_score: Decimal
    chop_score: Decimal
    transition_state: bool
    no_trade_reason: str | None
    regime_dwell_bars: int
    regime_flip_count_1h: int
    # R7 (§10): bounded ML confidence overlay. 0.0 unless a model is injected AND the regime is a
    # settled tradeable one; always within ±MAX_CONFIDENCE_ADJUSTMENT. Never changes active_regime.
    ml_confidence_adjustment: Decimal = Decimal("0")

    @property
    def blocks_entry(self) -> bool:
        """Entries are blocked in a no-trade regime or during a transition."""
        return self.transition_state or self.active_regime == ProductionRegime.no_trade_chop


@dataclass
class _SymbolState:
    active: ProductionRegime = ProductionRegime.no_trade_chop
    dwell: int = 0
    confirm: deque[tuple[ProductionRegime, float]] = field(
        default_factory=lambda: deque(maxlen=CONFIRMATION_WINDOW)
    )
    flips: deque[datetime] = field(default_factory=deque)
    transition_target: ProductionRegime | None = None
    transition_remaining: int = 0


def _d(value: float) -> Decimal:
    return Decimal(str(round(value, 6)))


class RegimeRouterV2:
    """Per-symbol stateful regime router. Call :meth:`update` once per closed 15m decision bar.

    ``ml_confidence`` (R7, §10) is an optional, **disabled-by-default** overlay that may nudge the
    deterministic ``regime_confidence`` by at most ±0.10 for a settled tradeable regime. It never
    changes the active regime, converts a no-trade regime to tradeable, or bypasses any gate.
    """

    def __init__(self, ml_confidence: RegimeConfidenceScorer | None = None) -> None:
        self._states: dict[str, _SymbolState] = {}
        self._ml_confidence = ml_confidence

    def state_for(self, symbol: str) -> _SymbolState:
        return self._states.setdefault(symbol, _SymbolState())

    # --------------------------------------------------------------- scoring
    def score(
        self, candles_15m: Sequence[Kline], candles_1h: Sequence[Kline], flip_count_1h: int
    ) -> RegimeScores:
        slope15 = feat.slope_norm(candles_15m, _TREND_PERIOD)
        slope1h = feat.slope_norm(candles_1h, _TREND_PERIOD)
        er = max(
            feat.efficiency_ratio(candles_15m, _TREND_PERIOD),
            feat.efficiency_ratio(candles_1h, _TREND_PERIOD),
        )
        # Signed direction in [-1, 1]. MAGNITUDE = net directional travel over the window in ATR
        # units (15m + 1h): LARGE in any sustained move (~several ATR) and ~0 in a range. The old
        # signals failed on crypto - EMA-displacement stays ~0 in a steady trend, and efficiency
        # ratio is inherently low (~0.45 even in a 7%/day move). QUALITY = efficiency ratio damps a
        # high-net-move that was actually a round trip. (Measured: a 7.2%/day move scored 0.43 trend
        # / 78% chop before; the net-move magnitude lifts it above the 0.67 gate.)
        nm15 = feat.net_move_atr(candles_15m, _TREND_PERIOD)
        nm1h = feat.net_move_atr(candles_1h, _TREND_PERIOD)
        net_dir = _signed_clip((0.5 * nm15 + 0.5 * nm1h) / _NET_SCALE)
        direction = net_dir * (0.5 + 0.5 * er)  # quality factor: 0.5..1.0 with efficiency
        dir_up = _clip(direction)
        dir_down = _clip(-direction)
        # Gain so a clear trend (~4 ATR net travel, ER ~0.45) reaches ~0.80 (activates); a range
        # (~0.5 ATR net, ER ~0.2) stays ~0.09, well below the 0.45 exit.
        trend_up = _clip(dir_up * _TREND_GAIN)
        trend_down = _clip(dir_down * _TREND_GAIN)
        trend_strength = max(trend_up, trend_down)

        vol_exp = self._vol_expansion(candles_15m)
        wick = min(1.0, feat.wick_body_ratio(candles_15m, _TREND_PERIOD) / EXTREME_WICK_BODY_RATIO)
        # A clean range is low-efficiency, NOT trending, non-expanding and orderly. trend_strength
        # now reaches ~0.8 on real trends, so (1 - trend_strength) collapses there - range no longer
        # floors high during trends.
        range_score = (
            0.35 * (1 - er)
            + 0.30 * (1 - trend_strength)
            + 0.20 * (1 - vol_exp)
            + 0.15 * (1 - wick)
        )

        breakout = self._breakout_score(candles_15m, vol_exp)

        flips_frac = min(1.0, flip_count_1h / max(1, MAX_REGIME_FLIPS_1H))
        conflict = self._timeframe_conflict(slope15, slope1h)
        # Chop = disorganised (wicky, low-ER, flipping, conflicted) AND not trending: a clear
        # trend is never chop however wicky, so suppress it by (1 - trend_strength). Wick weight cut
        # from 0.40 (it over-triggered on normal crypto wicks -> 71% chop) to 0.30.
        chop = (
            0.30 * wick + 0.25 * flips_frac + 0.25 * conflict + 0.20 * (1 - er)
        ) * (1 - trend_strength)

        return RegimeScores(
            trend_up=_clip(trend_up),
            trend_down=_clip(trend_down),
            range=_clip(range_score),
            breakout=_clip(breakout),
            chop=_clip(chop),
        )

    @staticmethod
    def _vol_expansion(candles: Sequence[Kline]) -> float:
        fast = feat.atr(candles, 5)
        slow = feat.atr(candles, 20)
        if slow <= 0:
            return 0.0
        return _clip((fast / slow) - 1.0)

    @staticmethod
    def _breakout_score(candles: Sequence[Kline], vol_exp: float) -> float:
        if len(candles) < _RANGE_PERIOD + _BREAKOUT_WINDOW + 1:
            return 0.0
        prior = candles[:-1]
        prior_compression = 1 - feat.compression_percentile(
            prior, _RANGE_PERIOD, _COMPRESSION_LOOKBACK
        )
        last = candles[-1]
        body = feat.body_strength(last)
        clv = feat.close_location_value(last)
        directional_close = max(clv, 1 - clv)
        # Lag-aware break: any close in the last _BREAKOUT_WINDOW bars cleared the Donchian channel
        # taken from BEFORE that window, so the score sustains for ~3 bars (clears the §10 dwell)
        # instead of spiking for one. (A/B probe: activation-eligible 0.08% -> 0.41%, no flip.)
        channel = candles[-(_RANGE_PERIOD + _BREAKOUT_WINDOW): -_BREAKOUT_WINDOW]
        hi, lo = feat.donchian(channel, _RANGE_PERIOD)
        recent_closes = [float(c.close) for c in candles[-_BREAKOUT_WINDOW:]]
        broke = 1.0 if (max(recent_closes) > hi or min(recent_closes) < lo) else 0.0
        return (
            0.25 * prior_compression
            + 0.25 * vol_exp
            + 0.20 * body
            + 0.15 * directional_close
            + 0.15 * broke
        )

    @staticmethod
    def _timeframe_conflict(slope15: float, slope1h: float) -> float:
        if slope15 == 0 or slope1h == 0:
            return 0.0
        if (slope15 > 0) == (slope1h > 0):
            return 0.0
        return _clip((abs(slope15) + abs(slope1h)) / 2)

    # --------------------------------------------------------------- update
    def update(
        self,
        symbol: str,
        timestamp: datetime,
        candles_15m: Sequence[Kline],
        candles_1h: Sequence[Kline],
        candles_5m: Sequence[Kline] | None = None,
    ) -> RegimeDecision:
        st = self.state_for(symbol)
        flip_count = self._flip_count_1h(st, timestamp)

        override = self._hard_override(candles_15m, candles_1h, flip_count)
        scores = self.score(candles_15m, candles_1h, flip_count)

        if override is not None:
            changed = st.active != ProductionRegime.no_trade_chop
            st.active = ProductionRegime.no_trade_chop
            st.transition_target = None
            st.transition_remaining = 0
            if changed:
                self._register_flip(st, timestamp)
                st.dwell = 0
            else:
                st.dwell += 1
            zero_conf = ("insufficient_history", "gap_or_missing_recent_candles")
            confidence = 0.0 if override in zero_conf else scores.chop
            return self._decision(
                symbol, timestamp, st, scores, False, override, flip_count, confidence
            )

        candidate_regime, candidate_score = scores.best()
        st.confirm.append((candidate_regime, candidate_score))

        # In transition: count down, then commit to the pending target regime.
        if st.transition_remaining > 0:
            st.transition_remaining -= 1
            if st.transition_remaining <= 0 and st.transition_target is not None:
                st.active = st.transition_target
                st.transition_target = None
                self._register_flip(st, timestamp)
                st.dwell = 0
                committed = scores.score_of(st.active)
                return self._decision(
                    symbol, timestamp, st, scores, False, None, flip_count, committed
                )
            st.dwell += 1
            return self._decision(
                symbol, timestamp, st, scores, True, "regime_transition", flip_count,
                scores.score_of(st.active),
            )

        st.dwell += 1
        confirmed = self._confirmed_regime(st)
        active_score = scores.score_of(st.active)
        transition = False
        reason: str | None = None

        if st.active in _TRADEABLE:
            if confirmed is not None and confirmed != st.active and st.dwell >= MIN_DWELL_BARS:
                # Material switch between tradeable regimes goes through a transition buffer.
                st.transition_target = confirmed
                st.transition_remaining = TRANSITION_BARS
                transition = True
                reason = "regime_transition"
            elif active_score < EXIT_THRESHOLD:
                st.active = ProductionRegime.no_trade_chop
                self._register_flip(st, timestamp)
                st.dwell = 0
                reason = "low_regime_score"
        else:  # currently no_trade_chop: a confirmed tradeable regime enters directly.
            if confirmed is not None and confirmed in _TRADEABLE:
                st.active = confirmed
                self._register_flip(st, timestamp)
                st.dwell = 0

        confidence = scores.score_of(st.active)
        if st.active == ProductionRegime.no_trade_chop and reason is None:
            reason = "low_regime_score"
        return self._decision(
            symbol, timestamp, st, scores, transition, reason, flip_count, confidence
        )

    # --------------------------------------------------------------- helpers
    def _hard_override(
        self, candles_15m: Sequence[Kline], candles_1h: Sequence[Kline], flip_count: int
    ) -> str | None:
        if len(candles_15m) < MIN_15M_BARS or len(candles_1h) < MIN_1H_BARS:
            return "insufficient_history"
        if self._has_recent_gap(candles_15m):
            return "gap_or_missing_recent_candles"
        if flip_count > MAX_REGIME_FLIPS_1H:
            return "too_many_regime_flips"
        if feat.wick_body_ratio(candles_15m, 10) >= OVERRIDE_WICK_BODY_RATIO:
            return "extreme_wickiness"
        if self._atr_percentile(candles_15m) >= EXTREME_VOLATILITY_PERCENTILE:
            return "extreme_chaotic_volatility"
        if self._timeframe_conflict(
            feat.slope_norm(candles_15m, _TREND_PERIOD), feat.slope_norm(candles_1h, _TREND_PERIOD)
        ) >= 0.6:
            return "conflicting_timeframes"
        return None

    @staticmethod
    def _has_recent_gap(candles: Sequence[Kline]) -> bool:
        recent = candles[-12:]
        if len(recent) < 3:
            return False
        spacings = [
            (recent[i].open_time - recent[i - 1].open_time).total_seconds()
            for i in range(1, len(recent))
        ]
        modal = min(spacings)
        return any(s > modal * 1.5 for s in spacings) if modal > 0 else False

    @staticmethod
    def _atr_percentile(candles: Sequence[Kline]) -> float:
        # Normalise true range by price so a rising market is not mistaken for rising volatility.
        trs = feat.true_ranges(candles)
        norm = [tr / float(c.close) for tr, c in zip(trs, candles, strict=False) if c.close > 0]
        if len(norm) < 10:
            return 0.0
        recent = sum(norm[-5:]) / 5
        hist = norm[-_VOL_LOOKBACK:]
        below = sum(1 for v in hist if v < recent)
        return below / len(hist)

    def _confirmed_regime(self, st: _SymbolState) -> ProductionRegime | None:
        cand, _ = st.confirm[-1] if st.confirm else (None, 0.0)
        if cand is None:
            return None
        # Standard gate: candidate score >= 0.67 for 3 of the last 5 closed bars (CLAUDE.md §10).
        if len(st.confirm) >= CONFIRMATION_REQUIRED:
            hits = sum(1 for r, s in st.confirm if r == cand and s >= ENTER_THRESHOLD)
            if hits >= CONFIRMATION_REQUIRED:
                return cand
        # Fast gate (EXIT-3): the last STRONG_CONFIRM_REQUIRED bars all score the SAME candidate
        # >= STRONG_ENTER_THRESHOLD - a clearly strong move confirms a bar sooner (less lag).
        recent = list(st.confirm)[-STRONG_CONFIRM_REQUIRED:]
        if len(recent) >= STRONG_CONFIRM_REQUIRED and all(
            r == cand and s >= STRONG_ENTER_THRESHOLD for r, s in recent
        ):
            return cand
        return None

    def _register_flip(self, st: _SymbolState, timestamp: datetime) -> None:
        st.flips.append(timestamp)
        self._trim_flips(st, timestamp)

    @staticmethod
    def _trim_flips(st: _SymbolState, now: datetime) -> None:
        cutoff = now - timedelta(hours=1)
        while st.flips and st.flips[0] < cutoff:
            st.flips.popleft()

    def _flip_count_1h(self, st: _SymbolState, now: datetime) -> int:
        self._trim_flips(st, now)
        return len(st.flips)

    def _decision(
        self,
        symbol: str,
        timestamp: datetime,
        st: _SymbolState,
        scores: RegimeScores,
        transition: bool,
        reason: str | None,
        flip_count: int,
        confidence: float,
    ) -> RegimeDecision:
        # R7 (§10): apply the bounded ML confidence overlay ONLY to a settled tradeable regime - not
        # during a no-trade override, a transition, or while in no_trade_chop - so it can never
        # convert no-trade->tradeable or bypass a gate. The active regime is already fixed; the
        # overlay only nudges the confidence number, clamped to ±MAX_CONFIDENCE_ADJUSTMENT.
        adjustment = 0.0
        if (
            self._ml_confidence is not None
            and st.active in _TRADEABLE
            and not transition
            and reason is None
        ):
            adjustment = self._ml_confidence.adjustment(
                regime_confidence_features(
                    trend_up=scores.trend_up, trend_down=scores.trend_down,
                    range_score=scores.range, breakout=scores.breakout, chop=scores.chop,
                    confidence=confidence, dwell_bars=st.dwell, flip_count_1h=flip_count,
                )
            )
            adjustment = max(-MAX_CONFIDENCE_ADJUSTMENT, min(MAX_CONFIDENCE_ADJUSTMENT, adjustment))
        return RegimeDecision(
            symbol=symbol,
            timestamp=timestamp,
            active_regime=st.active,
            candidate_regime=scores.best()[0],
            regime_confidence=_d(_clip(confidence + adjustment)),
            trend_score=_d(max(scores.trend_up, scores.trend_down)),
            trend_up_score=_d(scores.trend_up),
            trend_down_score=_d(scores.trend_down),
            range_score=_d(scores.range),
            breakout_score=_d(scores.breakout),
            chop_score=_d(scores.chop),
            transition_state=transition,
            no_trade_reason=reason,
            regime_dwell_bars=st.dwell,
            regime_flip_count_1h=flip_count,
            ml_confidence_adjustment=_d(adjustment),
        )


def _clip(value: float) -> float:
    return max(0.0, min(1.0, value))


def _signed_clip(value: float) -> float:
    return max(-1.0, min(1.0, value))
