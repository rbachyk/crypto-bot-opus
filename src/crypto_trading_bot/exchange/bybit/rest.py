"""Authenticated Bybit v5 REST transport (signed GET/POST).

Low-level: builds signed requests, sends them via an injectable ``httpx.Client``
(so tests run offline with ``httpx.MockTransport``), and normalizes failures into
explicit errors. It never logs credentials and never swallows errors silently.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import httpx

from crypto_trading_bot.exchange.bybit.errors import BybitAPIError, BybitTransportError
from crypto_trading_bot.exchange.bybit.signing import sign_v5


def _query_string(params: dict[str, Any]) -> str:
    """Deterministic query string (sorted, ``None`` dropped) used for sign + URL."""
    items = sorted((k, v) for k, v in params.items() if v is not None)
    return urlencode(items)


class BybitRestClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        api_secret: str,
        recv_window_ms: int = 5000,
        http: httpx.Client | None = None,
        timeout: float = 10.0,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        if not api_key or not api_secret:
            raise ValueError("api_key and api_secret are required")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._api_secret = api_secret
        self.recv_window = str(recv_window_ms)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> BybitRestClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------- internal
    def _auth_headers(self, payload: str) -> dict[str, str]:
        timestamp = str(self._clock_ms())
        signature = sign_v5(
            api_secret=self._api_secret,
            timestamp=timestamp,
            api_key=self._api_key,
            recv_window=self.recv_window,
            payload=payload,
        )
        return {
            "X-BAPI-API-KEY": self._api_key,
            "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": self.recv_window,
            "X-BAPI-SIGN": signature,
        }

    def _send(self, request: httpx.Request, path: str) -> dict[str, Any]:
        try:
            response = self._http.send(request)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # Never include headers/credentials in the message.
            raise BybitTransportError(f"Bybit request to {path} failed: {exc}") from exc
        body: dict[str, Any] = response.json()
        ret_code = body.get("retCode")
        if ret_code not in (0, None):
            raise BybitAPIError(ret_code, body.get("retMsg"), path=path)
        return body

    # ----------------------------------------------------------------- api
    def signed_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = _query_string(params or {})
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        request = self._http.build_request("GET", url, headers=self._auth_headers(query))
        return self._send(request, path)

    def signed_post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = json.dumps(body or {}, separators=(",", ":"))
        headers = {**self._auth_headers(payload), "Content-Type": "application/json"}
        request = self._http.build_request(
            "POST", f"{self.base_url}{path}", headers=headers, content=payload
        )
        return self._send(request, path)
