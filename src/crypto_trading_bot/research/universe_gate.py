"""Universe Gate (P2K §11).

A research-evidence gate over a built :class:`~crypto_trading_bot.research.universe_policy.
UniverseVersion`. It passes for research when the universe is a full 50 from an allowed source
(stable 90d, or research 30d when research-only is permitted). Demo/live eligibility is *stricter*:
the source must be ``stable_90d_liquidity`` and the universe must be flagged demo/live eligible.

This module never enables demo - it only reports whether the universe *would* satisfy the demo
universe requirement. The demo workflow step stays locked elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass

from crypto_trading_bot.research.universe_policy import UniverseSource, UniverseVersion

# Sources acceptable for the research Universe Gate (demo/live is stricter - see demo_universe_*).
RESEARCH_ALLOWED_SOURCES: frozenset[str] = frozenset(
    {UniverseSource.stable_90d_liquidity.value, UniverseSource.research_30d.value}
)
DEMO_LIVE_REQUIRED_SOURCE: str = UniverseSource.stable_90d_liquidity.value


@dataclass
class UniverseGateResult:
    passed: bool
    blockers: list[str]
    universe_source: str
    selected_count: int
    required_size: int
    is_demo_live_eligible: bool
    demo_universe_ready: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "blockers": self.blockers,
            "universe_source": self.universe_source,
            "selected_count": self.selected_count,
            "required_size": self.required_size,
            "is_demo_live_eligible": self.is_demo_live_eligible,
            "demo_universe_ready": self.demo_universe_ready,
        }


def evaluate_universe_gate(
    universe: UniverseVersion,
    *,
    required_size: int = 50,
    allow_research_30d: bool = True,
) -> UniverseGateResult:
    """Evaluate the research Universe Gate; also report demo/live readiness (never enables demo)."""
    blockers: list[str] = []
    if universe.selected_count != required_size:
        blockers.append("selected_symbols_count_not_50")
    allowed = set(RESEARCH_ALLOWED_SOURCES)
    if not allow_research_30d:
        allowed.discard(UniverseSource.research_30d.value)
    if universe.source not in allowed:
        blockers.append(f"universe_source_not_allowed:{universe.source}")
    if not universe.passed:
        blockers.append("universe_selection_not_passed")

    passed = not blockers
    demo_ready = demo_universe_ready(universe, required_size=required_size)
    return UniverseGateResult(
        passed=passed, blockers=blockers, universe_source=universe.source,
        selected_count=universe.selected_count, required_size=required_size,
        is_demo_live_eligible=universe.is_demo_live_eligible, demo_universe_ready=demo_ready,
    )


def demo_universe_ready(universe: UniverseVersion, *, required_size: int = 50) -> bool:
    """True only when the universe could back a demo/live run (P2K §11). Never enables demo."""
    return (
        universe.source == DEMO_LIVE_REQUIRED_SOURCE
        and universe.is_demo_live_eligible
        and universe.selected_count == required_size
        and universe.passed
    )
