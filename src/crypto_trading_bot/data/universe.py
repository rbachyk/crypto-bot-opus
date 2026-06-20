"""UniverseBuilderV1 - deterministic 50-symbol trade universe selection (CLAUDE.md §6, P2A).

The trade universe is **exactly 50** Bybit USDT *linear perpetual* symbols. This module selects them
from per-symbol historical data quality, ranking by a fixed liquidity proxy and dropping anything
that is delisted, an inverse contract, or short on 1m history. When real volume metadata is not
available in offline mode, it falls back to an explicit, reviewable
``fallback_universe_50.json`` - never a scattered hardcoded list.

Liquidity proxy (fixed weights, not fitted):

    0.70 * quote_volume_7d_rank + 0.20 * quote_volume_30d_rank + 0.10 * candle_continuity_score
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from crypto_trading_bot.data.historical_csv import SymbolDataQuality

UNIVERSE_SIZE = 50
CONTEXT_SYMBOLS = ("BTCUSDT", "ETHUSDT")
W_QV_7D = 0.70
W_QV_30D = 0.20
W_CONTINUITY = 0.10
_FALLBACK_PATH = Path(__file__).parent / "fallback_universe_50.json"


@dataclass(frozen=True)
class UniverseSelection:
    """The selected trade universe plus the rejected symbols and their liquidity scores."""

    selected: list[str]
    context_only: list[str]  # BTC/ETH kept for market context if outside the top N (not a slot)
    rejected: dict[str, str]
    scores: dict[str, float]
    size: int

    def to_dict(self) -> dict[str, object]:
        return {
            "selected": self.selected,
            "selected_universe_size": len(self.selected),
            "context_only": self.context_only,
            "rejected": self.rejected,
            "scores": {s: round(v, 6) for s, v in self.scores.items()},
            "requested_size": self.size,
        }


def _percentile_ranks(values: Mapping[str, Decimal]) -> dict[str, float]:
    """Cross-sectional percentile rank in ``[0, 1]`` (higher value -> higher), ties averaged."""
    items = list(values.items())
    n = len(items)
    if n <= 1:
        return {s: 0.5 for s, _ in items}
    out: dict[str, float] = {}
    for sym, v in items:
        below = sum(1 for _, o in items if o < v)
        equal = sum(1 for _, o in items if o == v)
        out[sym] = max(0.0, min(1.0, (below + (equal - 1) * 0.5) / (n - 1)))
    return out


def _continuity(quality: SymbolDataQuality) -> float:
    return max(0.0, min(1.0, 1.0 - quality.missing_1m_percentage / 100.0))


def build_universe(
    quality_by_symbol: Mapping[str, SymbolDataQuality], *, size: int = UNIVERSE_SIZE
) -> UniverseSelection:
    """Select the top ``size`` eligible symbols by the liquidity proxy (CLAUDE.md §6)."""
    eligible = {s: q for s, q in quality_by_symbol.items() if q.is_eligible}
    rejected = {
        s: (q.rejection_reason or "ineligible")
        for s, q in quality_by_symbol.items()
        if not q.is_eligible
    }
    rank_7d = _percentile_ranks({s: q.quote_volume_7d for s, q in eligible.items()})
    rank_30d = _percentile_ranks({s: q.quote_volume_30d for s, q in eligible.items()})
    scores = {
        s: W_QV_7D * rank_7d[s] + W_QV_30D * rank_30d[s] + W_CONTINUITY * _continuity(q)
        for s, q in eligible.items()
    }
    ordered = sorted(eligible, key=lambda s: (-scores[s], s))
    selected = ordered[:size]
    context_only = [c for c in CONTEXT_SYMBOLS if c in eligible and c not in selected]
    return UniverseSelection(
        selected=selected, context_only=context_only, rejected=rejected, scores=scores, size=size
    )


def load_fallback_universe(path: Path | None = None) -> list[str]:
    """Load the explicit fallback universe (exactly 50 symbols) from JSON."""
    data = json.loads((path or _FALLBACK_PATH).read_text())
    symbols = list(data["symbols"])
    if len(symbols) != UNIVERSE_SIZE:
        raise ValueError(f"fallback universe must list exactly {UNIVERSE_SIZE} symbols")
    return symbols
