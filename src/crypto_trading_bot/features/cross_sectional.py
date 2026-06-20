"""Cross-sectional feature scores over the active universe (CLAUDE.md §7, §11; CODE_REVIEW C2-2).

At each decision timestamp the runner has, for every *active* symbol, that symbol's candle history
up to the decision bar. This module turns that snapshot into the RulesScoreV1 quality components
that depend on the symbol's standing *relative to the rest of the universe*:

* ``relative_strength`` - is this symbol leading (for longs) or lagging (for shorts) over 1h / 4h?
* ``volume`` / ``liquidity`` - is it liquid enough to trade without paying up?
* ``volatility`` - is it in a usable volatility band (not dead, not chaotic)?
* ``market_alignment`` - is the BTC/ETH backdrop with or against the trade direction?

Everything is computed from **past/current** candles only (decision-time), normalised to ``[0, 1]``
by cross-sectional percentile rank, and falls back to the neutral ``0.5`` whenever a feature cannot
be computed (too little history, missing volume, single-symbol universe, no market context). The
ranks are direction-neutral; :func:`to_components` applies the trade direction. Nothing here is
fitted to outcomes - it is deterministic feature engineering, not optimisation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Kline, Timeframe
from crypto_trading_bot.scoring.rules_score import ScoreComponents
from crypto_trading_bot.strategies.base import SignalType

_HALF = Decimal("0.5")
_ZERO = Decimal("0")
_ONE = Decimal("1")

_WINDOW_1H_MS = 3_600_000
_WINDOW_4H_MS = 14_400_000
# Reference 1h move that maps a BTC/ETH backdrop to a full +/-1 market bias.
_MARKET_VOL_REF = Decimal("0.01")
# Volatility percentile the volatility score peaks at (usable, active - not dead, not chaotic).
_VOL_PEAK = Decimal("0.65")
# Default market-context symbols (CLAUDE.md §6).
DEFAULT_MARKET_SYMBOLS = ("BTCUSDT", "ETHUSDT")


@dataclass(frozen=True)
class UniverseScores:
    """Direction-neutral cross-sectional scores for one symbol, each in ``[0, 1]`` (0.5 = neutral).

    ``*_rank_pos`` are 1-based integer positions within the universe (1 = best), for persistence;
    they are ``None`` when the feature was unavailable.
    """

    symbol: str
    return_rank_1h: Decimal = _HALF
    return_rank_4h: Decimal = _HALF
    volume_rank: Decimal = _HALF
    volatility_score: Decimal = _HALF
    liquidity_rank: Decimal = _HALF
    rs_rank_pos_1h: int | None = None
    rs_rank_pos_4h: int | None = None
    volume_rank_pos: int | None = None
    liquidity_rank_pos: int | None = None


def _clamp01(value: Decimal) -> Decimal:
    if value < _ZERO:
        return _ZERO
    if value > _ONE:
        return _ONE
    return value


def bars_for_window(timeframe: Timeframe, window_ms: int) -> int:
    """How many closed candles of ``timeframe`` cover ``window_ms`` (at least 1)."""
    return max(1, window_ms // timeframe.milliseconds)


def _return_over(candles: Sequence[Kline], bars: int) -> Decimal | None:
    """Simple return over the last ``bars`` candles, or ``None`` if there is too little history."""
    if len(candles) <= bars:
        return None
    past = candles[-(bars + 1)].close
    if past <= 0:
        return None
    return (candles[-1].close / past) - _ONE


def last_bar_return(candles: Sequence[Kline]) -> Decimal | None:
    """Return over the last closed candle of a stream (e.g. the latest 1h or 4h bar), or None."""
    return _return_over(candles, 1)


def _quote_volume(candle: Kline) -> Decimal:
    """Quote (USDT) volume for a candle: ``turnover`` if present, else ``volume * close`` proxy."""
    if candle.turnover is not None:
        return candle.turnover
    return candle.volume * candle.close


def _quote_volume_over(candles: Sequence[Kline], bars: int) -> Decimal | None:
    if not candles:
        return None
    window = candles[-bars:]
    return sum((_quote_volume(c) for c in window), _ZERO)


def _atr_pct(candles: Sequence[Kline], bars: int) -> Decimal | None:
    """Mean (high-low)/close over the last ``bars`` candles - a simple realized-volatility proxy."""
    window = candles[-bars:]
    if not window:
        return None
    total = _ZERO
    used = 0
    for c in window:
        if c.close > 0:
            total += (c.high - c.low) / c.close
            used += 1
    return None if used == 0 else total / Decimal(used)


def _range_stability(candles: Sequence[Kline], bars: int) -> Decimal | None:
    """1 - coefficient of variation of bar ranges (steadier range = higher = more liquid feel)."""
    window = candles[-bars:]
    ranges = [c.high - c.low for c in window if c.high >= c.low]
    if len(ranges) < 2:
        return None
    mean = sum(ranges, _ZERO) / Decimal(len(ranges))
    if mean <= 0:
        return None
    var = sum(((r - mean) ** 2 for r in ranges), _ZERO) / Decimal(len(ranges))
    std = var.sqrt()
    cv = std / mean
    return _clamp01(_ONE - cv)


def _percentile_ranks(values: Mapping[str, Decimal]) -> dict[str, Decimal]:
    """Cross-sectional percentile rank in ``[0, 1]`` (higher value -> higher), ties averaged.

    A single value (or empty) maps to the neutral 0.5, so a one-symbol universe is never advantaged.
    """
    items = list(values.items())
    n = len(items)
    if n <= 1:
        return {s: _HALF for s, _ in items}
    out: dict[str, Decimal] = {}
    for sym, v in items:
        below = sum(1 for _, o in items if o < v)
        equal = sum(1 for _, o in items if o == v)
        out[sym] = _clamp01((Decimal(below) + Decimal(equal - 1) * _HALF) / Decimal(n - 1))
    return out


def _integer_positions(values: Mapping[str, Decimal], *, descending: bool) -> dict[str, int]:
    """1-based positions (1 = best) by value; ``descending`` True means higher value is rank 1."""
    ordered = sorted(values.items(), key=lambda kv: kv[1], reverse=descending)
    return {sym: i for i, (sym, _) in enumerate(ordered, start=1)}


def _volatility_score(percentile: Decimal) -> Decimal:
    """Map a volatility percentile to a usable-band score (peak at ``_VOL_PEAK``).

    Too low -> low score (dead market); active mid-high -> high; extreme/chaotic -> penalised.
    """
    if percentile <= _VOL_PEAK:
        return _clamp01(percentile / _VOL_PEAK) if _VOL_PEAK > 0 else _HALF
    # Above the peak: decay from 1.0 down to ~0.3 at the extreme.
    over = (percentile - _VOL_PEAK) / (_ONE - _VOL_PEAK)
    return _clamp01(_ONE - over * Decimal("0.7"))


def compute_universe_scores(
    active_windows: Mapping[str, Sequence[Kline]],
    *,
    timeframe: Timeframe,
    returns_1h: Mapping[str, Decimal] | None = None,
    returns_4h: Mapping[str, Decimal] | None = None,
) -> dict[str, UniverseScores]:
    """Cross-sectional ``[0, 1]`` scores for every symbol in the active-universe snapshot.

    ``returns_1h`` / ``returns_4h`` let the caller supply relative-strength returns from the
    **true** closed 1h / 4h streams (P1C multi-timeframe). When omitted, returns fall back to
    bar-windows over the decision stream (the single-stream behaviour).
    """
    bars_1h = bars_for_window(timeframe, _WINDOW_1H_MS)
    bars_4h = bars_for_window(timeframe, _WINDOW_4H_MS)

    ret_1h: dict[str, Decimal] = dict(returns_1h) if returns_1h is not None else {}
    ret_4h: dict[str, Decimal] = dict(returns_4h) if returns_4h is not None else {}
    qvol: dict[str, Decimal] = {}
    atr: dict[str, Decimal] = {}
    liq_raw: dict[str, Decimal] = {}

    for sym, candles in active_windows.items():
        if returns_1h is None:
            r1 = _return_over(candles, bars_1h)
            if r1 is not None:
                ret_1h[sym] = r1
        if returns_4h is None:
            r4 = _return_over(candles, bars_4h)
            if r4 is not None:
                ret_4h[sym] = r4
        qv = _quote_volume_over(candles, bars_1h)
        if qv is not None:
            qvol[sym] = qv
        a = _atr_pct(candles, bars_1h)
        if a is not None:
            atr[sym] = a

    rank_1h = _percentile_ranks(ret_1h)
    rank_4h = _percentile_ranks(ret_4h)
    vol_rank = _percentile_ranks(qvol)
    atr_pct_rank = _percentile_ranks(atr)
    pos_1h = _integer_positions(ret_1h, descending=True)
    pos_4h = _integer_positions(ret_4h, descending=True)
    pos_vol = _integer_positions(qvol, descending=True)

    # Liquidity = blend of quote-volume rank and range-stability rank.
    for sym, candles in active_windows.items():
        stability = _range_stability(candles, bars_1h)
        v = vol_rank.get(sym, _HALF)
        liq_raw[sym] = v if stability is None else (v + stability) / Decimal(2)
    liq_rank = _percentile_ranks(liq_raw)
    pos_liq = _integer_positions(liq_raw, descending=True)

    out: dict[str, UniverseScores] = {}
    for sym in active_windows:
        out[sym] = UniverseScores(
            symbol=sym,
            return_rank_1h=rank_1h.get(sym, _HALF),
            return_rank_4h=rank_4h.get(sym, _HALF),
            volume_rank=vol_rank.get(sym, _HALF),
            volatility_score=_volatility_score(atr_pct_rank.get(sym, _HALF)),
            liquidity_rank=liq_rank.get(sym, _HALF),
            rs_rank_pos_1h=pos_1h.get(sym),
            rs_rank_pos_4h=pos_4h.get(sym),
            volume_rank_pos=pos_vol.get(sym),
            liquidity_rank_pos=pos_liq.get(sym),
        )
    return out


def market_bias(
    market_windows: Mapping[str, Sequence[Kline]],
    *,
    timeframe: Timeframe,
    symbols: Sequence[str] = DEFAULT_MARKET_SYMBOLS,
) -> Decimal | None:
    """BTC/ETH 1h backdrop in ``[-1, 1]`` (up = positive), or ``None`` if context is unavailable."""
    bars_1h = bars_for_window(timeframe, _WINDOW_1H_MS)
    rets: list[Decimal] = []
    for sym in symbols:
        candles = market_windows.get(sym)
        if not candles:
            continue
        r = _return_over(candles, bars_1h)
        if r is not None:
            rets.append(r)
    if not rets:
        return None
    avg = sum(rets, _ZERO) / Decimal(len(rets))
    if _MARKET_VOL_REF <= 0:
        return _ZERO
    scaled = avg / _MARKET_VOL_REF
    return _clamp01_signed(scaled)


def _clamp01_signed(value: Decimal) -> Decimal:
    if value < Decimal("-1"):
        return Decimal("-1")
    if value > _ONE:
        return _ONE
    return value


def market_alignment_score(bias: Decimal | None, direction: SignalType) -> Decimal:
    """Direction-aware market-alignment score in ``[0, 1]`` (0.5 when no context)."""
    if bias is None:
        return _HALF
    if direction == SignalType.long:
        return _clamp01(_HALF + _HALF * bias)
    if direction == SignalType.short:
        return _clamp01(_HALF - _HALF * bias)
    return _HALF


def to_components(
    scores: UniverseScores,
    direction: SignalType,
    *,
    rr_score: Decimal,
    market_bias_value: Decimal | None,
    regime_confidence: Decimal = _HALF,
    setup_quality: Decimal = _HALF,
) -> ScoreComponents:
    """Build RulesScoreV1 components from universe scores + the trade direction.

    ``relative_strength`` is direction-aware: a long rewards leaders, a short rewards laggards.
    ``regime_confidence`` and ``setup_quality`` stay neutral here - they are filled by the regime
    router (P1B) and the alpha modules respectively.
    """
    rs_neutral = (scores.return_rank_1h + scores.return_rank_4h) / Decimal(2)
    rs = rs_neutral if direction == SignalType.long else _ONE - rs_neutral
    return ScoreComponents(
        regime_confidence=regime_confidence,
        setup_quality=setup_quality,
        relative_strength=_clamp01(rs),
        liquidity=scores.liquidity_rank,
        volatility=scores.volatility_score,
        rr=_clamp01(rr_score),
        market_alignment=market_alignment_score(market_bias_value, direction),
    )
