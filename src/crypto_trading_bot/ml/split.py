"""Chronological train/validation/test split for candidate datasets (Phase 16).

**Time-ordered only — never shuffle a time series.** Default 60/20/20 (oldest→latest).
The test segment is the most recent data and must never be used for tuning.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from crypto_trading_bot.ml.dataset import LabeledCandidate


@dataclass(frozen=True)
class DatasetSplit:
    train: list[LabeledCandidate]
    validation: list[LabeledCandidate]
    test: list[LabeledCandidate]

    def sizes(self) -> dict[str, int]:
        return {
            "train": len(self.train),
            "validation": len(self.validation),
            "test": len(self.test),
        }

    @staticmethod
    def _period(rows: Sequence[LabeledCandidate]) -> dict[str, str | None]:
        if not rows:
            return {"start": None, "end": None}
        return {
            "start": rows[0].entry_time.isoformat(),
            "end": rows[-1].entry_time.isoformat(),
        }

    def periods(self) -> dict[str, dict[str, str | None]]:
        return {
            "train": self._period(self.train),
            "validation": self._period(self.validation),
            "test": self._period(self.test),
        }


def chronological_split(
    candidates: Sequence[LabeledCandidate],
    *,
    train_frac: float = 0.6,
    validation_frac: float = 0.2,
) -> DatasetSplit:
    """Split candidates in time order into train/validation/test (no shuffling)."""
    if not 0 < train_frac < 1 or not 0 <= validation_frac < 1:
        raise ValueError("fractions must be in range")
    if train_frac + validation_frac >= 1:
        raise ValueError("train_frac + validation_frac must leave a test segment")

    ordered = sorted(candidates, key=lambda c: c.entry_time)
    previous: datetime | None = None
    for c in ordered:
        if previous is not None and c.entry_time < previous:  # pragma: no cover - sorted
            raise ValueError("candidates must be chronological")
        previous = c.entry_time

    n = len(ordered)
    train_end = int(n * train_frac)
    val_end = int(n * (train_frac + validation_frac))
    return DatasetSplit(
        train=ordered[:train_end],
        validation=ordered[train_end:val_end],
        test=ordered[val_end:],
    )
