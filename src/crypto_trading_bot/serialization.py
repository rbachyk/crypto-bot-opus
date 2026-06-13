"""Small serialization helpers shared across modules (no dependencies)."""

from __future__ import annotations

from decimal import Decimal


def decimal_str(value: Decimal | None) -> str | None:
    """Serialize a Decimal to a clean fixed-point string.

    Avoids scientific notation (e.g. ``Decimal('0E+27')`` rendering as ``"0E+27"``)
    which arises from Decimal division. ``None`` round-trips to ``None`` and an exact
    zero renders as ``"0"``.
    """
    if value is None:
        return None
    if value == 0:
        return "0"
    return format(value, "f")
