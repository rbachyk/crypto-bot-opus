"""Per-run entry-quality breakdown by module and regime (research diagnostic, persisted).

For every labelled candidate we record its capped outcome (fixed stop + take-profit) AND a
no-target re-simulation (stop + time-exit only), so we can see how much edge the *entry* has apart
from the exit policy. Grouped by ``strategy_module`` and ``active_regime``, each group reports:

* ``n`` - labelled candidates;
* ``win_pct`` - share with capped R > 0;
* ``loser_mfe_r`` - avg max-favourable-excursion (R) of LOSING trades (high => entry was fine, the
  trade went favourable then was given back: a management problem, not an entry one);
* ``winner_mae_r`` - avg max-adverse-excursion (R) of WINNING trades (how much heat winners took);
* ``capped_exp_r`` - avg realised R with the fixed target;
* ``no_target_exp_r`` / ``no_target_win_pct`` / ``no_target_mfe_r`` - the same trades with NO
  take-profit (stop + time only): does letting winners run / removing the cap change the picture?

Pure functions; no I/O. The caller supplies the per-candidate records (it runs the two simulations).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class CandidateRecord:
    """One labelled candidate's outcomes for the entry-quality breakdown."""

    module: str
    regime: str
    capped_r: float
    mfe_r: float  # capped-sim max favourable excursion, in R
    mae_r: float  # capped-sim max adverse excursion, in R
    no_target_r: float
    no_target_mfe_r: float


def _avg(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _group_metrics(rows: Sequence[CandidateRecord]) -> dict[str, object]:
    n = len(rows)
    if n == 0:
        return {"n": 0}
    wins = [r for r in rows if r.capped_r > 0]
    losers = [r for r in rows if r.capped_r < 0]
    nt_wins = sum(1 for r in rows if r.no_target_r > 0)
    return {
        "n": n,
        "win_pct": round(100.0 * len(wins) / n, 2),
        "loser_mfe_r": _avg([r.mfe_r for r in losers]),
        "winner_mae_r": _avg([r.mae_r for r in wins]),
        "capped_exp_r": _avg([r.capped_r for r in rows]),
        "no_target_exp_r": _avg([r.no_target_r for r in rows]),
        "no_target_win_pct": round(100.0 * nt_wins / n, 2),
        "no_target_mfe_r": _avg([r.no_target_mfe_r for r in rows]),
    }


def entry_quality_breakdown(records: Sequence[CandidateRecord]) -> dict[str, object]:
    """Group the records by module and by regime and compute the metrics for each group."""
    by_module: dict[str, list[CandidateRecord]] = {}
    by_regime: dict[str, list[CandidateRecord]] = {}
    for r in records:
        by_module.setdefault(r.module, []).append(r)
        by_regime.setdefault(r.regime, []).append(r)
    return {
        "candidate_count": len(records),
        "by_module": {
            k: _group_metrics(v)
            for k, v in sorted(by_module.items(), key=lambda kv: -len(kv[1]))
        },
        "by_regime": {
            k: _group_metrics(v)
            for k, v in sorted(by_regime.items(), key=lambda kv: -len(kv[1]))
        },
        "metric_legend": {
            "loser_mfe_r": "avg favourable R reached by losing trades (high => mgmt, not entry)",
            "winner_mae_r": "avg adverse R taken by winning trades",
            "no_target_*": "same trades with stop+time exit only (no take-profit)",
        },
    }


def format_breakdown(breakdown: dict[str, object]) -> str:
    """Human-readable table (for logs / scripts)."""
    cols = ("n", "win_pct", "loser_mfe_r", "winner_mae_r", "capped_exp_r",
            "no_target_exp_r", "no_target_win_pct", "no_target_mfe_r")
    lines: list[str] = []
    header = f"{'group':32s} " + " ".join(f"{c:>15s}" for c in cols)
    for section in ("by_module", "by_regime"):
        groups = breakdown.get(section)
        if not isinstance(groups, dict):
            continue
        lines.append(f"\n=== {section} ===")
        lines.append(header)
        for name, m in groups.items():
            if not isinstance(m, dict):
                continue
            cells = " ".join(f"{('' if m.get(c) is None else m[c])!s:>15s}" for c in cols)
            lines.append(f"{name:32s} {cells}")
    return "\n".join(lines)
