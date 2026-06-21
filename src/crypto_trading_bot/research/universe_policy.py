"""Stable, versioned universe policy (P2K §6-§9, §11).

Replaces "rank by 24h volume" thinking - which is fine for a smoke test but churns daily and is
not defensible for demo/live - with an explicit, **versioned and frozen** universe built from
stable 90-day liquidity. The selected 50 are decided once and recorded; daily checks only mark
*health* (see :mod:`crypto_trading_bot.research.universe_health`), they never re-select.

Three tiers, made explicit so downstream gates can reason about them:

* ``test_24h_liquidity``   - 24h volume; smoke/testing only; never demo/live eligible.
* ``research_30d`` / ``stable_30d_fallback`` - 30d liquidity; research only; not demo/live eligible.
* ``stable_90d_liquidity`` - 90d liquidity; the only source a demo/live universe may use.

Pure functions over already-loaded candles - no network, no private exchange access.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from crypto_trading_bot.domain.market_data import Kline

MARKET_CONTEXT_SYMBOLS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT")

# Demo/live eligibility thresholds (P2K §7).
DEMO_LIVE_MIN_LOOKBACK_DAYS = 90
MIN_CONTINUITY_90D = 0.995
_MINUTES_PER_DAY = 1440


class UniverseTier(StrEnum):
    """What the caller asked SYMBOL_SELECTION to build."""

    test_24h = "test_24h"
    research_30d = "research_30d"
    stable_90d = "stable_90d"


class UniverseSource(StrEnum):
    """The realised source recorded on the artifact (may differ from the request on fallback)."""

    test_24h_liquidity = "test_24h_liquidity"
    research_30d = "research_30d"
    stable_30d_fallback = "stable_30d_fallback"
    stable_90d_liquidity = "stable_90d_liquidity"


# liquidity_score weights (P2K §7). When no spread proxy is available its 0.05 is folded into the
# 90d quote-volume weight (-> 0.50), so the components always sum to 1.0.
_W_QV90 = 0.45
_W_QV30 = 0.25
_W_MEDIAN90 = 0.15
_W_CONTINUITY = 0.10
_W_SPREAD = 0.05


@dataclass(frozen=True)
class SymbolLiquidity:
    """Per-symbol liquidity stats derived from downloaded candles (never from a separate source)."""

    symbol: str
    quote_volume_90d: Decimal = Decimal(0)
    quote_volume_30d: Decimal = Decimal(0)
    median_daily_quote_volume_90d: Decimal = Decimal(0)
    continuity_score_90d: float = 0.0
    days_available: int = 0
    trading_active: bool = True
    spread_proxy_score: float | None = None


@dataclass
class UniverseVersion:
    """A frozen, versioned 50-symbol universe + the evidence behind it (the P2K artifact)."""

    universe_id: str
    created_at: str
    source: str
    lookback_days: int
    ranking_method: str
    symbols: list[str]
    included_symbols: list[str]
    excluded_symbols: list[str]
    exclusion_reasons: dict[str, str]
    liquidity_score_components: dict[str, dict[str, float]]
    btc_eth_included: bool
    is_demo_live_eligible: bool
    target_size: int
    selected_count: int
    passed: bool
    # Per-selected-symbol baseline median daily quote volume - the reference the daily health check
    # compares live 24h volume against (P2L). Stored so health needs no candle reload.
    liquidity_baselines: dict[str, float] = field(default_factory=dict)
    reason: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "universe_id": self.universe_id,
            "created_at": self.created_at,
            "source": self.source,
            "lookback_days": self.lookback_days,
            "ranking_method": self.ranking_method,
            "symbols": self.symbols,
            "included_symbols": self.included_symbols,
            "excluded_symbols": self.excluded_symbols,
            "exclusion_reasons": self.exclusion_reasons,
            "liquidity_score_components": self.liquidity_score_components,
            "liquidity_baselines": self.liquidity_baselines,
            "btc_eth_included": self.btc_eth_included,
            "is_demo_live_eligible": self.is_demo_live_eligible,
            "target_size": self.target_size,
            "selected_count": self.selected_count,
            "passed": self.passed,
            "reason": self.reason,
            "warnings": self.warnings,
        }


def liquidity_from_candles(
    symbol: str,
    candles: Sequence[Kline],
    *,
    now: datetime | None = None,
    lookback_days: int = 90,
    trading_active: bool = True,
) -> SymbolLiquidity:
    """Compute stable liquidity stats for one symbol from its 1m candles (pure)."""
    if not candles:
        return SymbolLiquidity(symbol=symbol, trading_active=trading_active)
    ordered = sorted(candles, key=lambda k: k.open_time)
    end = now or ordered[-1].close_time
    window_start_90 = end - timedelta(days=lookback_days)
    window_start_30 = end - timedelta(days=30)

    qv90 = Decimal(0)
    qv30 = Decimal(0)
    per_day: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    bars_in_window = 0
    for k in ordered:
        if k.open_time < window_start_90 or k.open_time > end:
            continue
        qv = _quote_volume(k)
        qv90 += qv
        bars_in_window += 1
        per_day[k.open_time.date().isoformat()] += qv
        if k.open_time >= window_start_30:
            qv30 += qv

    span_days = max(1, (ordered[-1].open_time - ordered[0].open_time).days + 1)
    expected_bars = lookback_days * _MINUTES_PER_DAY
    continuity = min(1.0, bars_in_window / expected_bars) if expected_bars else 0.0
    median_daily = _median(sorted(per_day.values())) if per_day else Decimal(0)
    return SymbolLiquidity(
        symbol=symbol,
        quote_volume_90d=qv90,
        quote_volume_30d=qv30,
        median_daily_quote_volume_90d=median_daily,
        continuity_score_90d=continuity,
        days_available=min(span_days, lookback_days),
        trading_active=trading_active,
    )


def build_universe(
    liquidities: Sequence[SymbolLiquidity],
    *,
    size: int = 50,
    tier: UniverseTier = UniverseTier.stable_90d,
    lookback_days: int | None = None,
    universe_id: str | None = None,
    now: datetime | None = None,
    market_context: Sequence[str] = MARKET_CONTEXT_SYMBOLS,
) -> UniverseVersion:
    """Build a frozen, versioned universe from per-symbol liquidity using the requested tier."""
    lookback = lookback_days if lookback_days is not None else _tier_lookback(tier)
    source = _resolve_source(tier, lookback)
    created = (now or datetime.now(UTC)).isoformat()
    uid = universe_id or f"{source.value}:{created}"

    has_spread = any(s.spread_proxy_score is not None for s in liquidities)
    scores, components = _score(liquidities, has_spread=has_spread)

    # Demo/live tiers must drop symbols that cannot back a real trade decision.
    eligible: list[SymbolLiquidity] = []
    excluded: dict[str, str] = {}
    for s in liquidities:
        reason = _ineligible_reason(s, source)
        if reason is None:
            eligible.append(s)
        else:
            excluded[s.symbol] = reason

    eligible.sort(key=lambda s: (-scores.get(s.symbol, 0.0), s.symbol))
    ordered = _context_first(eligible, market_context)
    selected = [s.symbol for s in ordered[:size]]

    demo_live = (
        source == UniverseSource.stable_90d_liquidity
        and len(selected) == size
        and all(sym in selected for sym in market_context if _active(sym, liquidities))
    )
    warnings: list[str] = []
    if source == UniverseSource.stable_30d_fallback:
        warnings.append("30d fallback is research-only, not demo/live eligible")

    passed = len(selected) == size
    reason = None if passed else "fewer_than_target_eligible_symbols"
    by_symbol = {s.symbol: s for s in liquidities}
    baselines = {
        sym: float(by_symbol[sym].median_daily_quote_volume_90d)
        for sym in selected if sym in by_symbol
    }
    return UniverseVersion(
        universe_id=uid, created_at=created, source=source.value, lookback_days=lookback,
        ranking_method=_ranking_method(has_spread),
        symbols=selected, included_symbols=selected,
        excluded_symbols=sorted(excluded), exclusion_reasons=excluded,
        liquidity_score_components={s: components[s] for s in selected if s in components},
        liquidity_baselines=baselines,
        btc_eth_included=all(sym in selected for sym in market_context),
        is_demo_live_eligible=demo_live, target_size=size, selected_count=len(selected),
        passed=passed, reason=reason, warnings=warnings,
    )


# --------------------------------------------------------------------- internals
def _quote_volume(k: Kline) -> Decimal:
    return k.turnover if k.turnover is not None else (k.volume * k.close)


def _median(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n == 0:
        return Decimal(0)
    mid = n // 2
    if n % 2 == 1:
        return values[mid]
    return (values[mid - 1] + values[mid]) / Decimal(2)


def _tier_lookback(tier: UniverseTier) -> int:
    return {UniverseTier.test_24h: 1, UniverseTier.research_30d: 30, UniverseTier.stable_90d: 90}[
        tier
    ]


def _resolve_source(tier: UniverseTier, lookback: int) -> UniverseSource:
    if tier == UniverseTier.test_24h:
        return UniverseSource.test_24h_liquidity
    if tier == UniverseTier.research_30d:
        return UniverseSource.research_30d
    # stable_90d requested, but if < 90 days were available it degrades to a research-only fallback.
    if lookback < DEMO_LIVE_MIN_LOOKBACK_DAYS:
        return UniverseSource.stable_30d_fallback
    return UniverseSource.stable_90d_liquidity


def _ranking_method(has_spread: bool) -> str:
    return "liquidity_score_v1_with_spread" if has_spread else "liquidity_score_v1_no_spread"


def _ineligible_reason(s: SymbolLiquidity, source: UniverseSource) -> str | None:
    if not s.trading_active:
        return "not_trading"
    if source == UniverseSource.stable_90d_liquidity:
        if s.days_available < DEMO_LIVE_MIN_LOOKBACK_DAYS:
            return "insufficient_history_for_90d"
        if s.continuity_score_90d < MIN_CONTINUITY_90D:
            return "continuity_below_0.995"
        if s.median_daily_quote_volume_90d <= 0:
            return "zero_median_daily_quote_volume"
    return None


def _active(symbol: str, liquidities: Sequence[SymbolLiquidity]) -> bool:
    return any(s.symbol == symbol and s.trading_active for s in liquidities)


def _context_first(
    eligible: Sequence[SymbolLiquidity], market_context: Sequence[str]
) -> list[SymbolLiquidity]:
    by_symbol = {s.symbol: s for s in eligible}
    head = [by_symbol[sym] for sym in market_context if sym in by_symbol]
    rest = [s for s in eligible if s.symbol not in market_context]
    return head + rest


def _score(
    liquidities: Sequence[SymbolLiquidity], *, has_spread: bool
) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    qv90_rank = _rank({s.symbol: float(s.quote_volume_90d) for s in liquidities})
    qv30_rank = _rank({s.symbol: float(s.quote_volume_30d) for s in liquidities})
    med_rank = _rank({s.symbol: float(s.median_daily_quote_volume_90d) for s in liquidities})
    w_qv90 = _W_QV90 if has_spread else _W_QV90 + _W_SPREAD  # fold spread weight in when absent
    scores: dict[str, float] = {}
    components: dict[str, dict[str, float]] = {}
    for s in liquidities:
        spread = (s.spread_proxy_score or 0.0) if has_spread else 0.0
        comp = {
            "quote_volume_90d_rank": qv90_rank[s.symbol],
            "quote_volume_30d_rank": qv30_rank[s.symbol],
            "median_daily_quote_volume_90d_rank": med_rank[s.symbol],
            "continuity_score_90d": s.continuity_score_90d,
            "spread_proxy_score": spread,
        }
        score = (
            w_qv90 * comp["quote_volume_90d_rank"]
            + _W_QV30 * comp["quote_volume_30d_rank"]
            + _W_MEDIAN90 * comp["median_daily_quote_volume_90d_rank"]
            + _W_CONTINUITY * comp["continuity_score_90d"]
            + (_W_SPREAD * spread if has_spread else 0.0)
        )
        scores[s.symbol] = score
        components[s.symbol] = {**comp, "liquidity_score": score}
    return scores, components


def _rank(values: dict[str, float]) -> dict[str, float]:
    """Percentile rank in [0, 1]; the most-liquid symbol scores 1.0 (ties share the higher rank)."""
    n = len(values)
    if n <= 1:
        return {k: 1.0 for k in values}
    ordered = sorted(values.values())
    out: dict[str, float] = {}
    for sym, v in values.items():
        below_or_equal = sum(1 for x in ordered if x <= v)
        out[sym] = below_or_equal / n
    return out
