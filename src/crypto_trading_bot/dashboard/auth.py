"""HTTP Basic authentication for the dashboard / API.

App-level auth complements (does not replace) Caddy Basic Auth at the edge. When
``DASHBOARD_AUTH_ENABLED`` is true, every route except ``/health`` requires valid
credentials. Verification is constant-time; a bcrypt
``DASHBOARD_AUTH_PASSWORD_HASH`` (e.g. from ``caddy hash-password``) is preferred,
with a plaintext ``DASHBOARD_AUTH_PASSWORD`` as a fallback. Credentials are never
logged or returned.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from crypto_trading_bot.config.settings import Settings

_basic = HTTPBasic(auto_error=False)


def verify_password(settings: Settings, password: str) -> bool:
    """Constant-time-ish password check against hash (preferred) or plaintext."""
    if settings.dashboard_auth_password_hash:
        try:
            return bcrypt.checkpw(
                password.encode("utf-8"), settings.dashboard_auth_password_hash.encode("utf-8")
            )
        except (ValueError, TypeError):
            return False
    if settings.dashboard_auth_password is not None:
        return secrets.compare_digest(password, settings.dashboard_auth_password.get_secret_value())
    return False


def make_auth_dependency(settings: Settings) -> Callable[..., None]:
    """Build an auth dependency bound to ``settings``."""

    def require_auth(credentials: HTTPBasicCredentials | None = Depends(_basic)) -> None:
        if not settings.dashboard_auth_enabled:
            return  # local dev only; demo/mainnet deployments require auth via Settings
        unauthorized = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )
        if credentials is None:
            raise unauthorized
        user_ok = secrets.compare_digest(credentials.username, settings.dashboard_auth_username)
        pass_ok = verify_password(settings, credentials.password)
        if not (user_ok and pass_ok):
            raise unauthorized

    return require_auth
