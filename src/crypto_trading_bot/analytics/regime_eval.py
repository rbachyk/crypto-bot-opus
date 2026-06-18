"""Measure whether the regime detector actually carries forward information.

The detector has only ever had *fixture* tests (does a hand-crafted uptrend label as
``trend_up``?). That proves the rules fire — not that the regimes are **predictive**. This
module is the missing measurement: it runs the detector across real klines and, per regime,
computes whether the label says anything about what happens *next*.

It reports, per regime:

* **distribution** — how often the regime fires;
* **persistence / jitter** — mean/median dwell time (consecutive bars in the regime) and the
  bar-to-bar flip rate (a memoryless detector with no hysteresis jitters; this quantifies it);
* **conditional forward stats** — mean/median forward return and mean forward realized vol over
  the next ``forward_bars`` bars *given* the regime. This is the crux: if ``trend_up`` does not
  precede a higher forward return than ``trend_down``, or ``volatility_expansion`` does not
  precede higher forward vol, the regime carries no tradeable information.

Plus a regime **transition matrix** and a few headline ``signals`` (e.g. trend_up minus
trend_down forward return) so the verdict is readable.

Using future bars here is correct: we are *evaluating* predictiveness, not trading. Pure and
deterministic; statistics are plain ``float`` (this is measurement, not money/P&L).
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Protocol

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeConfig, RegimeDetector
from crypto_trading_bot.features.regime_stable import StableRegimeDetector


class RegimeClassifier(Protocol):
    """Structural type for anything the harness can measure (base or stable detector)."""

    @property
    def config(self) -> RegimeConfig: ...

    def classify(self, history: Sequence[Kline]) -> Any: ...  # returns a snapshot with `.regime`


@dataclass(frozen=True)
class RegimeStats:
    regime: str
    count: int
    fraction: float
    mean_dwell: float
    median_dwell: float
    # conditional forward statistics over the next ``forward_bars`` bars
    forward_samples: int
    mean_forward_return: float | None
    median_forward_return: float | None
    mean_forward_vol: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime,
            "count": self.count,
            "fraction": round(self.fraction, 4),
            "mean_dwell": round(self.mean_dwell, 2),
            "median_dwell": round(self.median_dwell, 2),
            "forward_samples": self.forward_samples,
            "mean_forward_return": _r(self.mean_forward_return),
            "median_forward_return": _r(self.median_forward_return),
            "mean_forward_vol": _r(self.mean_forward_vol),
        }


@dataclass(frozen=True)
class RegimeEvalReport:
    symbol: str
    timeframe: str
    bars_classified: int
    forward_bars: int
    flip_rate: float  # fraction of bars where the regime changed from the prior bar
    regimes: list[RegimeStats]
    transitions: dict[str, dict[str, int]]
    signals: dict[str, float | None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "bars_classified": self.bars_classified,
            "forward_bars": self.forward_bars,
            "flip_rate": round(self.flip_rate, 4),
            "regimes": [r.to_dict() for r in self.regimes],
            "transitions": self.transitions,
            "signals": {k: _r(v) for k, v in self.signals.items()},
        }


def _r(value: float | None) -> float | None:
    return round(value, 6) if value is not None else None


def _runs(labels: Sequence[str]) -> dict[str, list[int]]:
    """Per-label list of consecutive-run lengths (dwell times)."""
    out: dict[str, list[int]] = {}
    if not labels:
        return out
    current = labels[0]
    length = 1
    for label in labels[1:]:
        if label == current:
            length += 1
        else:
            out.setdefault(current, []).append(length)
            current, length = label, 1
    out.setdefault(current, []).append(length)
    return out


def evaluate_regimes(
    candles: Sequence[Kline],
    *,
    detector: RegimeClassifier | None = None,
    forward_bars: int = 12,
) -> RegimeEvalReport:
    """Classify every eligible bar and measure regime predictiveness. Pure/deterministic.

    ``detector`` may be the base :class:`RegimeDetector` or the stateful
    :class:`~crypto_trading_bot.features.regime_stable.StableRegimeDetector` (drop-in).
    """
    det: RegimeClassifier = detector or RegimeDetector()
    window = det.config.min_bars
    n = len(candles)
    if n <= window:
        raise ValueError(f"need more than {window} candles to evaluate; got {n}")

    closes = [float(k.close) for k in candles]
    # Per-bar log-ish simple returns for forward-vol windows.
    bar_returns = [0.0] + [
        (closes[i] - closes[i - 1]) / closes[i - 1] if closes[i - 1] else 0.0 for i in range(1, n)
    ]

    labels: list[str] = []
    label_index: list[int] = []  # candle index for each classified label
    for i in range(window - 1, n):
        history = candles[max(0, i + 1 - window) : i + 1]
        labels.append(str(det.classify(history).regime))
        label_index.append(i)

    # Distribution + dwell times.
    runs = _runs(labels)
    total = len(labels)
    flips = sum(1 for a, b in pairwise(labels) if a != b)
    flip_rate = flips / (total - 1) if total > 1 else 0.0

    # Conditional forward stats keyed by regime.
    fwd_returns: dict[str, list[float]] = {}
    fwd_vols: dict[str, list[float]] = {}
    for label, idx in zip(labels, label_index, strict=False):
        j = idx + forward_bars
        if j >= n:
            continue
        fwd_returns.setdefault(label, []).append((closes[j] - closes[idx]) / closes[idx])
        fwd_vols.setdefault(label, []).append(_stdev(bar_returns[idx + 1 : j + 1]))

    regimes: list[RegimeStats] = []
    for regime in sorted(set(labels)):
        dwell = runs.get(regime, [])
        rets = fwd_returns.get(regime, [])
        vols = fwd_vols.get(regime, [])
        regimes.append(
            RegimeStats(
                regime=regime,
                count=labels.count(regime),
                fraction=labels.count(regime) / total,
                mean_dwell=statistics.fmean(dwell) if dwell else 0.0,
                median_dwell=float(statistics.median(dwell)) if dwell else 0.0,
                forward_samples=len(rets),
                mean_forward_return=statistics.fmean(rets) if rets else None,
                median_forward_return=float(statistics.median(rets)) if rets else None,
                mean_forward_vol=statistics.fmean(vols) if vols else None,
            )
        )

    transitions: dict[str, dict[str, int]] = {}
    for a, b in pairwise(labels):
        transitions.setdefault(a, {})
        transitions[a][b] = transitions[a].get(b, 0) + 1

    signals = _headline_signals(fwd_returns, fwd_vols)
    tf = str(candles[0].timeframe)
    return RegimeEvalReport(
        symbol=candles[0].symbol,
        timeframe=tf,
        bars_classified=total,
        forward_bars=forward_bars,
        flip_rate=flip_rate,
        regimes=regimes,
        transitions=transitions,
        signals=signals,
    )


def measure_transition_lag(
    candles: Sequence[Kline], *, confirm_bars: int = 3, forward_bars: int = 12
) -> dict[str, Any]:
    """Quantify the hysteresis lag/benefit trade-off and whether confirmations are 'too late'.

    Hysteresis adds exactly ``confirm_bars`` bars of *design latency* to any sustained regime
    change (the cost). The benefit is jitter removed (``noise_suppression``). The key question —
    *does the late label still catch the move?* — is answered by ``post_confirm_fwd_return_*``:
    the mean forward return over the next ``forward_bars`` bars **after** the stable label first
    flips into a trend. If it is still clearly positive (long) / negative (short), the trend
    continues past confirmation and the detector catches it late but not uselessly; if it is ~0,
    the confirmation arrives after the move is over. Pure/deterministic.
    """
    base = RegimeDetector()
    window = base.config.min_bars
    n = len(candles)
    if n <= window:
        raise ValueError(f"need more than {window} candles; got {n}")
    closes = [float(k.close) for k in candles]
    stable_det = StableRegimeDetector(RegimeDetector(), confirm_bars=confirm_bars)

    raw_labels: list[str] = []
    stable_labels: list[str] = []
    idxs: list[int] = []
    for i in range(window - 1, n):
        snap = stable_det.classify(candles[max(0, i + 1 - window) : i + 1])
        raw_labels.append(str(snap.raw_regime))
        stable_labels.append(str(snap.regime))
        idxs.append(i)

    raw_transitions = sum(1 for a, b in pairwise(raw_labels) if a != b)
    stable_transitions = sum(1 for a, b in pairwise(stable_labels) if a != b)

    def fwd(idx: int) -> float | None:
        j = idx + forward_bars
        return (closes[j] - closes[idx]) / closes[idx] if j < n else None

    def post_confirm(regime: str) -> list[float]:
        out: list[float] = []
        for k in range(1, len(stable_labels)):
            if stable_labels[k] == regime and stable_labels[k - 1] != regime:
                r = fwd(idxs[k])
                if r is not None:
                    out.append(r)
        return out

    up = post_confirm("trend_up")
    down = post_confirm("trend_down")
    return {
        "confirm_bars": confirm_bars,
        "design_latency_bars": confirm_bars,
        "raw_transitions": raw_transitions,
        "confirmed_transitions": stable_transitions,
        "noise_suppression": (
            round(1 - stable_transitions / raw_transitions, 4) if raw_transitions else 0.0
        ),
        "trend_up_confirmations": len(up),
        "trend_down_confirmations": len(down),
        "post_confirm_fwd_return_trend_up": _r(statistics.fmean(up)) if up else None,
        "post_confirm_fwd_return_trend_down": _r(statistics.fmean(down)) if down else None,
    }


def _headline_signals(
    fwd_returns: dict[str, list[float]], fwd_vols: dict[str, list[float]]
) -> dict[str, float | None]:
    """A few readable yes/no-ish numbers: does the detector separate regimes as intended?"""

    def mean(d: dict[str, list[float]], key: str) -> float | None:
        vals = d.get(key)
        return statistics.fmean(vals) if vals else None

    up = mean(fwd_returns, "trend_up")
    down = mean(fwd_returns, "trend_down")
    exp_vol = mean(fwd_vols, "volatility_expansion")
    comp_vol = mean(fwd_vols, "volatility_compression")
    return {
        # Expect > 0 if trend regimes are directional-predictive.
        "trend_up_minus_down_fwd_return": (
            (up - down) if up is not None and down is not None else None
        ),
        # Expect > 0 if expansion really precedes higher forward vol than compression.
        "expansion_minus_compression_fwd_vol": (
            (exp_vol - comp_vol) if exp_vol is not None and comp_vol is not None else None
        ),
    }


def _stdev(values: Sequence[float]) -> float:
    return statistics.pstdev(values) if len(values) > 1 else 0.0
