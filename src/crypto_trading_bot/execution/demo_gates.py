"""Demo execution hard gates (P2P, CLAUDE.md §2/§5).

Bybit demo is a *safe* mode (demo/test orders only), but it still places real orders on Bybit's
demo environment, so the canonical demo runner refuses to place anything unless EVERY gate here
passes. Demo is **disabled by default** (``enable_demo_trading`` defaults False) and can never be
mainnet.

These are deterministic, pure checks - no I/O. The runner calls :func:`evaluate_demo_gates` and
will not touch the adapter when ``allowed`` is False.
"""

from __future__ import annotations

from dataclasses import dataclass

from crypto_trading_bot.domain.enums import Environment, TradingMode

_OWN_PREFIX = "CBOT_OPUS"
_FOREIGN_PREFIXES = ("CBOT_CODEX", "CBOT_CLAUDE")


@dataclass
class DemoGateResult:
    allowed: bool
    blockers: list[str]

    def to_dict(self) -> dict[str, object]:
        return {"allowed": self.allowed, "blockers": self.blockers}


def evaluate_demo_gates(
    *,
    trading_mode: TradingMode,
    environment: Environment,
    enable_demo_trading: bool,
    has_demo_credentials: bool,
    order_client_id_prefix: str,
    bot_instance_id: str,
    emergency_stop_active: bool,
    gate_c_passed: bool,
    universe_demo_eligible: bool,
) -> DemoGateResult:
    """Return whether the canonical demo runner may place demo orders. Never permits mainnet."""
    blockers: list[str] = []

    # Hardest first: mainnet is categorically refused on the demo path.
    if environment == Environment.mainnet or trading_mode == TradingMode.live_mainnet:
        blockers.append("mainnet_not_allowed_on_demo_path")
    if trading_mode != TradingMode.bybit_demo:
        blockers.append(f"trading_mode_not_bybit_demo:{trading_mode.value}")
    if not enable_demo_trading:
        blockers.append("demo_trading_disabled")  # disabled by default
    if not has_demo_credentials:
        blockers.append("demo_credentials_missing")
    prefix = (order_client_id_prefix or "").strip()
    if prefix != _OWN_PREFIX:
        blockers.append(
            "foreign_order_client_prefix" if prefix.upper() in _FOREIGN_PREFIXES
            else "order_client_prefix_not_cbot_opus"
        )
    if not bot_instance_id.strip():
        blockers.append("bot_instance_id_missing")
    if emergency_stop_active:
        blockers.append("emergency_stop_active")
    if not gate_c_passed:
        blockers.append("gate_c_not_passed")
    if not universe_demo_eligible:
        blockers.append("universe_not_demo_live_eligible")

    return DemoGateResult(allowed=not blockers, blockers=blockers)
