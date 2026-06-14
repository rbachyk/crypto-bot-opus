"""Authenticated dashboard & read API (Phase 7).

A FastAPI app over the persisted operational records: status, trade history with
filters, performance analytics (equity curve, drawdown, profit factor, expectancy),
and **authenticated** operational controls (pause/resume/emergency-stop/flatten).

It is **read-mostly**: it places no exchange orders and uses no Bybit private API.
Control routes only flip persisted control flags (consulted by a trading loop) and
record audit events. Secrets are never exposed. Mainnet remains disabled.
"""

from __future__ import annotations

from crypto_trading_bot.dashboard.app import create_app

__all__ = ["create_app"]
