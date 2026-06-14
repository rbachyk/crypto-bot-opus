"""Explicit Bybit error types (no secrets in messages)."""

from __future__ import annotations


class BybitError(Exception):
    """Base class for Bybit adapter errors."""


class BybitAuthError(BybitError):
    """Missing/invalid credentials or an unsafe environment for the demo client."""


class BybitTransportError(BybitError):
    """A network / HTTP transport failure (no exchange business response)."""


class BybitAPIError(BybitError):
    """A non-zero ``retCode`` business error returned by the exchange."""

    def __init__(self, ret_code: int | str | None, ret_msg: str | None, *, path: str | None = None):
        self.ret_code = ret_code
        self.ret_msg = ret_msg
        self.path = path
        super().__init__(f"Bybit API error retCode={ret_code} retMsg={ret_msg!r} path={path!r}")
