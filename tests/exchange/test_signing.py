"""Bybit v5 HMAC signing."""

from __future__ import annotations

import hashlib
import hmac

from crypto_trading_bot.exchange.bybit.signing import sign_v5


def _expected(secret: str, ts: str, key: str, rw: str, payload: str) -> str:
    msg = f"{ts}{key}{rw}{payload}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def test_signature_matches_reference() -> None:
    sig = sign_v5(
        api_secret="SECRET",
        timestamp="1700000000000",
        api_key="KEY",
        recv_window="5000",
        payload="category=linear&symbol=ETHUSDT",
    )
    assert sig == _expected(
        "SECRET", "1700000000000", "KEY", "5000", "category=linear&symbol=ETHUSDT"
    )
    assert len(sig) == 64  # hex sha256


def test_signature_is_deterministic_and_input_sensitive() -> None:
    a = sign_v5(api_secret="s", timestamp="1", api_key="k", recv_window="5000", payload="x")
    b = sign_v5(api_secret="s", timestamp="1", api_key="k", recv_window="5000", payload="x")
    c = sign_v5(api_secret="s", timestamp="1", api_key="k", recv_window="5000", payload="y")
    assert a == b
    assert a != c
