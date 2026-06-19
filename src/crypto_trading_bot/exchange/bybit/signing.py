"""Bybit v5 request signing (HMAC-SHA256).

The signature is ``HMAC_SHA256(secret, timestamp + api_key + recv_window + payload)``
where ``payload`` is the raw query string (GET) or the raw JSON body (POST). The
secret is never logged.
"""

from __future__ import annotations

import hashlib
import hmac


def sign_v5(
    *, api_secret: str, timestamp: str, api_key: str, recv_window: str, payload: str
) -> str:
    """Return the hex HMAC-SHA256 signature for a Bybit v5 request."""
    message = f"{timestamp}{api_key}{recv_window}{payload}"
    return hmac.new(api_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_ws_auth(*, api_secret: str, expires: int) -> str:
    """Hex HMAC-SHA256 signature for a Bybit v5 **WebSocket** auth (``GET/realtime{expires}``)."""
    message = f"GET/realtime{expires}"
    return hmac.new(api_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
