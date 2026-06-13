"""Persistence layer (Phase 2): SQLAlchemy models, repositories, and session helpers.

No execution logic lives here — these are operational *records* only. Every record
carries ``bot_instance_id`` and no secret values are ever stored.
"""

from __future__ import annotations

from crypto_trading_bot.db.base import Base, RecordBase, new_id, utcnow
from crypto_trading_bot.db.session import Database, build_engine
from crypto_trading_bot.db.types import DecimalType

__all__ = [
    "Base",
    "Database",
    "DecimalType",
    "RecordBase",
    "build_engine",
    "new_id",
    "utcnow",
]
