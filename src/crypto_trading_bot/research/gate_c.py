"""Gate C - shadow -> demo readiness evaluation (CLAUDE.md §14).

Aggregates accumulated shadow sessions and the upstream gates. It NEVER unlocks demo/mainnet -
those steps stay unimplemented; this only produces the evidence a human reviews.

Required (CLAUDE.md §14, Gate C):
* shadow trades/signals >= 100 (accumulated);
* order intents valid;
* risk engine stable / emergency stop works;
* config safe / instance isolation checks pass;
* Gate B passed (prerequisite).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from crypto_trading_bot.domain.models import GateContext
from crypto_trading_bot.safety.gates import evaluate_entry_gates

SHADOW_SIGNALS_MIN = 100
_FOREIGN_PREFIXES = ("CBOT_CODEX", "CBOT_CLAUDE")


@dataclass
class GateCResult:
    passed: bool
    blockers: list[str]
    shadow_signals_total: int
    sessions_recorded: int
    invalid_intents_total: int
    gate_b_passed: bool
    emergency_stop_works: bool
    instance_isolation_ok: bool
    demo_unlocked: bool  # always False in this phase - demo stays locked

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "blockers": self.blockers,
            "shadow_signals_total": self.shadow_signals_total,
            "shadow_signals_required": SHADOW_SIGNALS_MIN,
            "sessions_recorded": self.sessions_recorded,
            "invalid_intents_total": self.invalid_intents_total,
            "gate_b_passed": self.gate_b_passed,
            "emergency_stop_works": self.emergency_stop_works,
            "instance_isolation_ok": self.instance_isolation_ok,
            "demo_unlocked": self.demo_unlocked,
        }


def emergency_stop_works() -> bool:
    """Deterministic proof the emergency stop blocks entries (and clears when inactive)."""
    blocked = not evaluate_entry_gates(GateContext(emergency_stop_active=True)).allowed
    clear = evaluate_entry_gates(GateContext()).allowed
    return blocked and clear


def instance_isolation_ok(bot_instance_id: str, order_client_id_prefix: str | None = None) -> bool:
    """Instance isolation holds: a non-empty instance id and no foreign order-client prefix."""
    if not bot_instance_id.strip():
        return False
    prefix = (order_client_id_prefix or "").strip()
    return prefix.upper() not in _FOREIGN_PREFIXES


def evaluate_gate_c(
    sessions: Sequence[dict[str, object]],
    *,
    gate_b_passed: bool,
    bot_instance_id: str,
    order_client_id_prefix: str | None = None,
) -> GateCResult:
    """Evaluate Gate C over accumulated shadow sessions + upstream gates. Never unlocks demo."""
    signals_total = sum(_int(s.get("shadow_signals")) for s in sessions)
    invalid_total = sum(_int(s.get("invalid_intents")) for s in sessions)
    em_ok = emergency_stop_works()
    iso_ok = instance_isolation_ok(bot_instance_id, order_client_id_prefix)

    blockers: list[str] = []
    if not sessions:
        blockers.append("no_shadow_sessions_recorded")
    if signals_total < SHADOW_SIGNALS_MIN:
        blockers.append(f"shadow_signals_below_{SHADOW_SIGNALS_MIN}")
    if invalid_total > 0:
        blockers.append("invalid_order_intents_present")
    if not gate_b_passed:
        blockers.append("gate_b_not_passed")
    if not em_ok:
        blockers.append("emergency_stop_not_working")
    if not iso_ok:
        blockers.append("instance_isolation_failed")

    return GateCResult(
        passed=not blockers, blockers=blockers, shadow_signals_total=signals_total,
        sessions_recorded=len(sessions), invalid_intents_total=invalid_total,
        gate_b_passed=gate_b_passed, emergency_stop_works=em_ok,
        instance_isolation_ok=iso_ok, demo_unlocked=False,
    )


def _int(value: object) -> int:
    return int(value) if isinstance(value, int | float) else 0
