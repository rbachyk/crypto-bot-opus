"""Public-only historical-data acquisition for the research workflow (P2H).

The first four workflow steps (symbol discovery -> selection -> 1m download -> download validation)
turn an empty ``data/historical/`` into a validated 50-symbol dataset, entirely from **public**
Bybit market data. No API key, no private account access, no orders.

Design:

* :class:`MarketClient` is a tiny protocol (list perpetuals + fetch 1m klines). The default
  implementation wraps the existing public Bybit adapter; tests inject a fake. This is the *only*
  research module that touches ``exchange.bybit`` - and only its public adapter.
* All the heavy logic (selection ranking, download with retry/backoff/resume, validation) lives here
  as pure-ish functions so :mod:`research.steps` just orchestrates and writes artifacts.
* If no client is available, discovery falls back to the static reviewed universe (marked
  ``source="fallback_static"`` so the dashboard shows WARN, never a false PASS).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from crypto_trading_bot.data.historical_csv import load_symbol_csv
from crypto_trading_bot.data.universe import load_fallback_universe
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# Conservative public-download settings (CLAUDE.md P2H §7).
REQUEST_DELAY_SECONDS = 0.25
MAX_RETRIES = 5
RETRY_BACKOFF_SECONDS = (1, 2, 4, 8, 16)
TIMEOUT_SECONDS = 20
MAX_SYMBOLS_PER_RUN = 50
DOWNLOAD_CONCURRENCY = 1
TARGET_UNIVERSE_SIZE = 50
MIN_DOWNLOAD_DAYS = 30
MARKET_CONTEXT_SYMBOLS = ("BTCUSDT", "ETHUSDT")
# Non-crypto perps to exclude from the universe: tokenized commodities (gold/silver/platinum/
# palladium incl. Tether-gold) and tokenized fiat. These are not crypto and behave nothing like it
# (the worst Gate-A losers were XAU/XAG/XAUT). Matched on base_coin (case-insensitive).
NON_CRYPTO_BASES = frozenset(
    {"XAU", "XAUT", "XAG", "XAGT", "XPT", "XPD", "PAXG", "EUR", "GBP", "JPY", "USD"}
)
# Established-crypto minimum: a symbol must have been listed at least this long ago to be eligible -
# excludes recently-listed memecoins, which dominate the noise. 0 disables the filter.
DEFAULT_MIN_LISTING_AGE_DAYS = 365
_CSV_COLUMNS = ("timestamp", "open", "high", "low", "close", "volume", "quote_volume")


@dataclass
class InstrumentInfo:
    symbol: str
    status: str = "Trading"
    base_coin: str = ""
    quote_coin: str = "USDT"
    launch_time: str | None = None
    quote_volume_24h: float | None = None

    @property
    def is_tradeable_usdt_perp(self) -> bool:
        return self.status == "Trading" and self.quote_coin == "USDT" and bool(self.symbol)


class MarketClient(Protocol):
    """Public market-data capabilities the acquisition steps need (no private access)."""

    def list_linear_perpetuals(self) -> list[InstrumentInfo]: ...

    def fetch_1m(
        self, symbol: str, *, start: datetime | None, end: datetime | None
    ) -> list[Kline]: ...


def default_market_client() -> MarketClient:
    """The real public Bybit adapter (public endpoints only; no API key)."""
    from crypto_trading_bot.research._bybit_public import BybitPublicAcquisitionClient

    return BybitPublicAcquisitionClient()


# --------------------------------------------------------------- discovery
def discover_symbols(client: MarketClient | None) -> dict[str, object]:
    """List USDT linear perpetuals from public metadata, or fall back to the static universe."""
    created_at = datetime.now(UTC).isoformat()
    if client is None:
        return _fallback_discovery(created_at, reason="no_public_client_configured")
    try:
        instruments = client.list_linear_perpetuals()
    except Exception as exc:
        return _fallback_discovery(created_at, reason=f"public_api_error: {type(exc).__name__}")

    usdt: list[InstrumentInfo] = []
    excluded: list[str] = []
    reasons: dict[str, str] = {}
    for inst in instruments:
        if inst.is_tradeable_usdt_perp:
            usdt.append(inst)
        else:
            excluded.append(inst.symbol)
            reasons[inst.symbol] = (
                "not_trading" if inst.status != "Trading" else "not_usdt_quoted"
            )
    return {
        "symbols_found": len(instruments),
        "usdt_perpetual_symbols": [i.symbol for i in usdt],
        "instruments": [_inst_dict(i) for i in usdt],
        "excluded_symbols": excluded,
        "exclusion_reasons": reasons,
        "public_metadata_source": "bybit_public_instruments_info",
        "source": "public_api",
        "created_at": created_at,
    }


def _fallback_discovery(created_at: str, *, reason: str) -> dict[str, object]:
    symbols = load_fallback_universe()
    return {
        "symbols_found": len(symbols),
        "usdt_perpetual_symbols": symbols,
        "instruments": [_inst_dict(InstrumentInfo(symbol=s)) for s in symbols],
        "excluded_symbols": [],
        "exclusion_reasons": {},
        "public_metadata_source": "fallback_universe_50.json",
        "source": "fallback_static",
        "fallback_reason": reason,
        "created_at": created_at,
    }


def _inst_dict(i: InstrumentInfo) -> dict[str, object]:
    return {
        "symbol": i.symbol, "status": i.status, "base_coin": i.base_coin,
        "quote_coin": i.quote_coin, "launch_time": i.launch_time,
        "quote_volume_24h": i.quote_volume_24h,
    }


# --------------------------------------------------------------- selection
def parse_launch_time(value: object) -> datetime | None:
    """Parse Bybit ``launchTime`` (epoch milliseconds, as a string) into a UTC datetime."""
    if value in (None, "", "0"):
        return None
    try:
        return datetime.fromtimestamp(int(str(value)) / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def select_symbols(
    discovery: dict[str, object],
    *,
    size: int = TARGET_UNIVERSE_SIZE,
    start: datetime | None = None,
    min_listing_age_days: int = DEFAULT_MIN_LISTING_AGE_DAYS,
    now: datetime | None = None,
) -> dict[str, object]:
    """Deterministically select exactly ``size`` symbols (BTC/ETH first), or fail with a reason.

    Exclusions, in order: non-crypto perps (tokenized commodities/fiat - see
    :data:`NON_CRYPTO_BASES`); symbols listed less than ``min_listing_age_days`` ago (keep only
    ESTABLISHED crypto, not recently-listed memecoins); and, when ``start`` is given, symbols whose
    Bybit ``launchTime`` is after ``start`` (they cannot cover the requested window). A symbol with
    no launch metadata is kept (we cannot prove it is too new).
    """
    now = now or datetime.now(UTC)
    raw = discovery.get("instruments", [])
    raw_list: list[dict[str, object]] = list(raw) if isinstance(raw, list) else []
    instruments = [
        InstrumentInfo(
            symbol=str(d["symbol"]), status=str(d.get("status", "Trading")),
            base_coin=str(d.get("base_coin", "")),
            quote_coin=str(d.get("quote_coin", "USDT")),
            quote_volume_24h=_as_float(d.get("quote_volume_24h")),
            launch_time=str(d["launch_time"]) if d.get("launch_time") else None,
        )
        for d in raw_list
    ]
    tradeable = [i for i in instruments if i.is_tradeable_usdt_perp]
    crypto = [i for i in tradeable if not _is_non_crypto(i)]
    excluded_non_crypto = sorted(i.symbol for i in tradeable if _is_non_crypto(i))
    established, excluded_too_recent = _filter_established(crypto, now, min_listing_age_days)
    eligible, excluded_too_new = _filter_listed_before(established, start)
    # Rank by 24h quote volume when present (desc), then symbol asc for determinism.
    eligible.sort(key=lambda i: (-(i.quote_volume_24h or 0.0), i.symbol))
    ordered = _prioritize_context(eligible)
    selected = [i.symbol for i in ordered[:size]]
    common: dict[str, object] = {
        "selected": selected, "selected_count": len(selected), "target_size": size,
        "eligible_count": len(eligible), "eligible_ranked": [i.symbol for i in ordered],
        "excluded_listed_after_start": excluded_too_new,
        "excluded_non_crypto": excluded_non_crypto,
        "excluded_recent_listings": excluded_too_recent,
        "min_listing_age_days": min_listing_age_days,
        "history_start": start.isoformat() if start else None,
        "source": discovery.get("source"),
    }
    if len(selected) < size:
        return {
            **common, "passed": False,
            "reason": (
                "fewer_than_50_symbols_with_history_from_start" if excluded_too_new
                else "fewer_than_50_eligible_symbols"
            ),
        }
    return {
        **common, "passed": True,
        "includes_btc": "BTCUSDT" in selected, "includes_eth": "ETHUSDT" in selected,
    }


def _is_non_crypto(inst: InstrumentInfo) -> bool:
    """A tokenized commodity / fiat perp (not crypto) - matched on its base coin."""
    return inst.base_coin.upper() in NON_CRYPTO_BASES


def _filter_established(
    instruments: Sequence[InstrumentInfo], now: datetime, min_age_days: int
) -> tuple[list[InstrumentInfo], list[str]]:
    """Split into (listed >= ``min_age_days`` ago = established, listed more recently).

    ``min_age_days <= 0`` disables the filter. A symbol with no launch metadata is kept (we cannot
    prove it is too recent).
    """
    if min_age_days <= 0:
        return list(instruments), []
    cutoff = now - timedelta(days=min_age_days)
    kept: list[InstrumentInfo] = []
    too_recent: list[str] = []
    for inst in instruments:
        launched = parse_launch_time(inst.launch_time)
        if launched is not None and launched > cutoff:
            too_recent.append(inst.symbol)
        else:
            kept.append(inst)
    return kept, sorted(too_recent)


def _filter_listed_before(
    instruments: Sequence[InstrumentInfo], start: datetime | None
) -> tuple[list[InstrumentInfo], list[str]]:
    """Split instruments into (listed at/before ``start``, listed after ``start``).

    A symbol with no/zero launch metadata is treated as old enough (kept). When ``start`` is
    None there is no range to cover, so nothing is filtered.
    """
    if start is None:
        return list(instruments), []
    kept: list[InstrumentInfo] = []
    too_new: list[str] = []
    for inst in instruments:
        launched = parse_launch_time(inst.launch_time)
        if launched is not None and launched > start:
            too_new.append(inst.symbol)
        else:
            kept.append(inst)
    return kept, too_new


def _prioritize_context(eligible: Sequence[InstrumentInfo]) -> list[InstrumentInfo]:
    by_symbol = {i.symbol: i for i in eligible}
    head = [by_symbol[s] for s in MARKET_CONTEXT_SYMBOLS if s in by_symbol]
    rest = [i for i in eligible if i.symbol not in MARKET_CONTEXT_SYMBOLS]
    return head + rest


# --------------------------------------------------------------- download
@dataclass
class DownloadConfig:
    start: datetime | None = None
    end: datetime | None = None
    request_delay_seconds: float = REQUEST_DELAY_SECONDS
    force: bool = False
    sleep: Callable[[float], None] = time.sleep


@dataclass
class SymbolDownload:
    symbol: str
    filename: str
    rows_written: int
    status: str  # "downloaded" | "resumed" | "skipped_complete" | "failed"
    reason: str | None = None


@dataclass
class DownloadReport:
    out_dir: str
    requested_start: str | None
    requested_end: str | None
    symbols: list[SymbolDownload] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.symbols) and all(s.status != "failed" for s in self.symbols)

    def to_dict(self) -> dict[str, object]:
        return {
            "out_dir": self.out_dir,
            "requested_start": self.requested_start,
            "requested_end": self.requested_end,
            "downloaded_symbols": sum(1 for s in self.symbols if s.status != "failed"),
            "failed_symbols": [s.symbol for s in self.symbols if s.status == "failed"],
            "per_symbol": [vars(s) for s in self.symbols],
        }


def historical_filename(symbol: str) -> str:
    return f"{symbol}_1m.csv"


def download_1m(
    client: MarketClient,
    symbols: Sequence[str],
    out_dir: Path,
    config: DownloadConfig,
    *,
    progress: Callable[[int, str], None] | None = None,
) -> DownloadReport:
    """Download 1m klines for ``symbols`` into ``out_dir`` as ``<SYMBOL>_1m.csv`` (public only)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    report = DownloadReport(
        out_dir=str(out_dir),
        requested_start=config.start.isoformat() if config.start else None,
        requested_end=config.end.isoformat() if config.end else None,
    )
    total = len(symbols)
    for idx, symbol in enumerate(symbols):
        if progress is not None:
            pct = 10 + int((idx / max(1, total)) * 85)
            progress(pct, f"Downloading {symbol} {idx + 1}/{total}")
        report.symbols.append(_download_one(client, symbol, out_dir, config))
        if config.request_delay_seconds > 0:
            config.sleep(config.request_delay_seconds)
    return report


def _download_one(
    client: MarketClient, symbol: str, out_dir: Path, config: DownloadConfig
) -> SymbolDownload:
    path = out_dir / historical_filename(symbol)
    if path.is_file() and not config.force and _file_covers(path, symbol, config):
        return SymbolDownload(symbol, path.name, _count_rows(path), "skipped_complete")
    klines: list[Kline] | None = None
    last_err = ""
    for attempt in range(MAX_RETRIES):
        try:
            klines = client.fetch_1m(symbol, start=config.start, end=config.end)
            break
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "kline_download_retry",
                symbol=symbol, attempt=attempt + 1, max_retries=MAX_RETRIES, error=last_err,
            )
            backoff = RETRY_BACKOFF_SECONDS[min(attempt, len(RETRY_BACKOFF_SECONDS) - 1)]
            config.sleep(backoff)
    if klines is None:
        logger.error(
            "kline_download_failed", symbol=symbol, retries=MAX_RETRIES,
            reason=last_err or "download_failed",
        )
        return SymbolDownload(symbol, path.name, 0, "failed", reason=last_err or "download_failed")
    resumed = path.is_file()
    _write_csv(path, klines)
    return SymbolDownload(
        symbol, path.name, len(klines), "resumed" if resumed else "downloaded"
    )


def _file_covers(path: Path, symbol: str, config: DownloadConfig) -> bool:
    """A complete-enough existing file: covers the requested range with no critical errors."""
    result = load_symbol_csv(path, symbol, start=config.start, end=config.end)
    q = result.quality
    return (
        q.invalid_ohlcv_rows == 0 and q.duplicate_timestamps == 0
        and q.missing_1m_percentage <= 0.5 and q.sufficient_for_requested_range
    )


def _write_csv(path: Path, klines: Sequence[Kline]) -> None:
    lines = [",".join(_CSV_COLUMNS)]
    for k in klines:
        qv = k.turnover if k.turnover is not None else (k.volume * k.close)
        lines.append(
            ",".join(
                [
                    str(int(k.open_time.timestamp() * 1000)),
                    str(k.open), str(k.high), str(k.low), str(k.close),
                    str(k.volume), str(qv),
                ]
            )
        )
    path.write_text("\n".join(lines) + "\n")


def _count_rows(path: Path) -> int:
    with path.open() as fh:
        return max(0, sum(1 for _ in fh) - 1)


# --------------------------------------------------------------- validation
def validate_download(
    out_dir: Path,
    symbols: Sequence[str],
    *,
    start: datetime | None,
    end: datetime | None,
    require_range_coverage: bool = True,
) -> dict[str, object]:
    """Verify every selected symbol has a complete, integral ``<SYMBOL>_1m.csv`` for the range.

    ``require_range_coverage=False`` skips the full-range coverage check (offline/synthetic test
    downloads are not real evidence, so they need only integrity, not 30-60 days of bars).
    """
    per_symbol: list[dict[str, object]] = []
    failing: list[str] = []
    range_required = require_range_coverage and start is not None and end is not None
    for symbol in symbols:
        path = out_dir / historical_filename(symbol)
        if not path.is_file():
            per_symbol.append({"symbol": symbol, "passed": False, "reason": "file_missing"})
            failing.append(symbol)
            continue
        result = load_symbol_csv(path, symbol, start=start, end=end)
        q = result.quality
        reason = _validation_reason(q, range_required=range_required)
        per_symbol.append(
            {
                "symbol": symbol, "passed": reason is None, "reason": reason,
                "rows": q.total_1m_bars, "missing_1m_percentage": round(q.missing_1m_percentage, 4),
                "invalid_ohlcv_rows": q.invalid_ohlcv_rows,
                "duplicate_timestamps": q.duplicate_timestamps,
            }
        )
        if reason is not None:
            failing.append(symbol)
    return {
        "expected_symbols": len(symbols),
        "validated_symbols": len(symbols) - len(failing),
        "failing_symbols": failing,
        "per_symbol": per_symbol,
        "passed": not failing and bool(symbols),
    }


def _validation_reason(q: object, *, range_required: bool) -> str | None:
    inv = getattr(q, "invalid_ohlcv_rows", 0)
    dup = getattr(q, "duplicate_timestamps", 0)
    miss = getattr(q, "missing_1m_percentage", 0.0)
    in_range = getattr(q, "sufficient_for_requested_range", True)
    if getattr(q, "total_1m_bars", 0) == 0:
        return "no_rows"
    if inv > 0:
        return "invalid_ohlcv_rows"
    if dup > 0:
        return "duplicate_timestamps"
    if miss > 0.5:
        return "excessive_missing_bars"
    if range_required and not in_range:
        return "incomplete_range_coverage"
    return None


def _as_float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------- synthetic (offline)
def synthetic_1m(symbol: str, n: int, drift: float, t0: datetime) -> list[Kline]:
    """Deterministic synthetic 1m klines for offline tests/dev (never used as real evidence)."""
    from decimal import Decimal

    from crypto_trading_bot.domain.market_data import Exchange, Timeframe

    out: list[Kline] = []
    p = 100.0
    for i in range(n):
        nxt = p * (1 + drift)
        t = t0 + timedelta(minutes=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                open_time=t, close_time=t + timedelta(minutes=1),
                open=Decimal(str(round(p, 4))), high=Decimal(str(round(max(p, nxt) * 1.0003, 4))),
                low=Decimal(str(round(min(p, nxt) * 0.9997, 4))), close=Decimal(str(round(nxt, 4))),
                volume=Decimal(str(1 + i % 10)), turnover=Decimal("100"),
            )
        )
        p = nxt
    return out
