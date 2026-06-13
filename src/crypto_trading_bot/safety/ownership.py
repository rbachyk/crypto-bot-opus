"""Client-order-ID ownership checks for instance isolation.

Each implementation owns a distinct client-order-ID prefix:

* Opus  -> ``CBOT_OPUS``
* Codex -> ``CBOT_CODEX``
* Claude -> ``CBOT_CLAUDE``

The bot must only ever manage orders carrying *its own* prefix and must reject
foreign prefixes. This prevents one implementation from cancelling/modifying
another's orders when (mis)configured against a shared account.
"""

from __future__ import annotations

import uuid

# Separator between the ownership prefix and the unique suffix.
_SEP = "-"


class OrderOwnershipError(Exception):
    """Raised when an order's client ID does not belong to this instance."""


def owns_client_order_id(client_order_id: str, prefix: str) -> bool:
    """Return True iff ``client_order_id`` belongs to ``prefix``.

    Matching is anchored to the prefix followed by the separator (or an exact
    match), so ``CBOT_OPUS`` never matches ``CBOT_OPUSX`` or ``CBOT_CODEX-...``.
    """
    if not prefix or not client_order_id:
        return False
    return client_order_id == prefix or client_order_id.startswith(prefix + _SEP)


def assert_owned_client_order_id(client_order_id: str, prefix: str) -> None:
    """Raise :class:`OrderOwnershipError` if the order is not owned by ``prefix``."""
    if not owns_client_order_id(client_order_id, prefix):
        raise OrderOwnershipError(
            f"client_order_id {client_order_id!r} is not owned by prefix {prefix!r}"
        )


def build_client_order_id(prefix: str, suffix: str | None = None) -> str:
    """Construct an owned client order ID. ``suffix`` defaults to a random hex."""
    if not prefix:
        raise ValueError("order client id prefix must not be empty")
    suffix = suffix or uuid.uuid4().hex
    return f"{prefix}{_SEP}{suffix}"
