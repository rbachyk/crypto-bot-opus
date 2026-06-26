"""P2H dashboard-controlled historical data acquisition: discovery, selection, download, validation.

Offline only - a FakeMarketClient stands in for the public Bybit adapter; no real network call is
made. The four new steps gate DATA_VALIDATION; ML/demo/mainnet stay locked.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.acquisition import InstrumentInfo
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.workflow import (
    DEPENDENCIES,
    IMPLEMENTED_STEPS,
    StepStatus,
    WorkflowStep,
    new_run,
)

W = WorkflowStep
pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


class FakeMarketClient:
    """Deterministic offline public-client stand-in (no network)."""

    def __init__(self, *, n_symbols: int = 60, bars: int = 200, calls: list[str] | None = None):
        self.n_symbols = n_symbols
        self.bars = bars
        self.calls = calls if calls is not None else []

    def list_linear_perpetuals(self) -> list[InstrumentInfo]:
        self.calls.append("list")
        out = [InstrumentInfo(symbol="BTCUSDT", quote_volume_24h=9e9),
               InstrumentInfo(symbol="ETHUSDT", quote_volume_24h=8e9)]
        for i in range(self.n_symbols - 2):
            out.append(InstrumentInfo(symbol=f"SYM{i:03d}USDT", quote_volume_24h=float(1000 - i)))
        # A non-trading + non-USDT entry that must be excluded.
        out.append(InstrumentInfo(symbol="DEADUSDT", status="Closed"))
        out.append(InstrumentInfo(symbol="BTCUSDC", quote_coin="USDC"))
        return out

    def fetch_1m(
        self, symbol: str, *, start: datetime | None, end: datetime | None
    ) -> list[Kline]:
        self.calls.append(f"klines:{symbol}")
        out: list[Kline] = []
        for i in range(self.bars):
            t = _T0 + timedelta(minutes=i)
            out.append(
                Kline(
                    exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                    open_time=t, close_time=t + timedelta(minutes=1),
                    open=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
                    close=Decimal("100"), volume=Decimal("5"), turnover=Decimal("500"),
                )
            )
        return out


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'p2h.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    hist = tmp_path / "historical"
    hist.mkdir()
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, synthetic_symbols=2,
        historical_dir=hist, download_universe_size=3, min_download_days=1,
        allow_synthetic_download=True,
    )
    try:
        yield ResearchWorkflowService(
            db, artifacts_dir=tmp_path / "runs", context=ctx, inline_jobs=True,
            required_universe_size=2,
            historical_root=hist,
        )
    finally:
        db.dispose()


def _read(service: ResearchWorkflowService, run_id: str, name: str) -> dict:
    import json

    return json.loads((service.artifacts_dir / run_id / name).read_text())


# --- dependency graph --------------------------------------------------------


def test_workflow_starts_with_symbol_discovery_and_data_validation_disabled() -> None:
    run = new_run("r", datetime.now(UTC))
    assert run.steps[W.symbol_discovery].enabled is True
    assert run.steps[W.data_validation].enabled is False
    assert run.steps[W.data_validation].blocked_reason == "requires_DOWNLOAD_VALIDATION_passed"


def test_acquisition_dependency_chain() -> None:
    assert DEPENDENCIES[W.symbol_selection] == W.symbol_discovery
    assert DEPENDENCIES[W.historical_download] == W.symbol_selection
    assert DEPENDENCIES[W.download_validation] == W.historical_download
    assert DEPENDENCIES[W.data_validation] == W.download_validation
    assert {W.symbol_discovery, W.symbol_selection, W.historical_download,
            W.download_validation} <= IMPLEMENTED_STEPS


# --- discovery + selection (logic) -------------------------------------------


def test_discovery_uses_public_client_and_lists_usdt_perps() -> None:
    disc = acq.discover_symbols(FakeMarketClient(n_symbols=60))
    assert disc["source"] == "public_api"
    assert "BTCUSDT" in disc["usdt_perpetual_symbols"]
    assert "DEADUSDT" in disc["excluded_symbols"]  # not trading
    assert "BTCUSDC" in disc["excluded_symbols"]   # not USDT-quoted


def test_discovery_falls_back_to_static_universe_without_client() -> None:
    disc = acq.discover_symbols(None)
    assert disc["source"] == "fallback_static"
    assert len(disc["usdt_perpetual_symbols"]) == 50


def test_selection_outputs_exactly_50_with_btc_eth() -> None:
    disc = acq.discover_symbols(FakeMarketClient(n_symbols=60))
    sel = acq.select_symbols(disc, size=50)
    assert sel["passed"] is True and sel["selected_count"] == 50
    assert sel["includes_btc"] is True and sel["includes_eth"] is True
    assert sel["selected"][:2] == ["BTCUSDT", "ETHUSDT"]  # context symbols first


def test_selection_fails_with_fewer_than_50_eligible() -> None:
    disc = acq.discover_symbols(FakeMarketClient(n_symbols=10))
    sel = acq.select_symbols(disc, size=50)
    assert sel["passed"] is False
    assert sel["reason"] == "fewer_than_50_eligible_symbols"


def _ms(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000))


def test_selection_excludes_symbols_listed_after_window_start() -> None:
    # OLD listed before the window; NEW listed mid-window -> NEW cannot cover the range and must
    # be dropped so it is never selected/downloaded only to fail DOWNLOAD_VALIDATION.
    start = datetime(2024, 3, 1, tzinfo=UTC)
    disc = {
        "instruments": [
            {"symbol": "OLDUSDT", "status": "Trading", "quote_coin": "USDT",
             "quote_volume_24h": 10.0, "launch_time": _ms(datetime(2023, 1, 1, tzinfo=UTC))},
            {"symbol": "NEWUSDT", "status": "Trading", "quote_coin": "USDT",
             "quote_volume_24h": 9999.0, "launch_time": _ms(datetime(2024, 4, 1, tzinfo=UTC))},
        ],
        "source": "public_api",
    }
    sel = acq.select_symbols(disc, size=1, start=start)
    # NEW outranks OLD by volume but is excluded for being too new, so OLD is selected instead.
    assert sel["selected"] == ["OLDUSDT"]
    assert sel["excluded_listed_after_start"] == ["NEWUSDT"]


def test_selection_keeps_symbols_without_launch_metadata() -> None:
    # No launch_time -> cannot prove it is too new -> kept (the FakeMarketClient path).
    start = datetime(2024, 3, 1, tzinfo=UTC)
    disc = {
        "instruments": [
            {"symbol": "FOOUSDT", "status": "Trading", "quote_coin": "USDT",
             "quote_volume_24h": 5.0},
        ],
        "source": "public_api",
    }
    sel = acq.select_symbols(disc, size=1, start=start)
    assert sel["selected"] == ["FOOUSDT"] and sel["excluded_listed_after_start"] == []


def test_selection_excludes_tokenized_commodities_and_fiat() -> None:
    # Tokenized gold/silver perps (XAU/XAUT/XAG) and fiat are not crypto and must be dropped even
    # though their volume would rank them in - matched on base_coin, not the symbol string.
    disc = {
        "instruments": [
            {"symbol": "XAUTUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "XAUT",
             "quote_volume_24h": 9999.0, "launch_time": _ms(datetime(2022, 1, 1, tzinfo=UTC))},
            {"symbol": "XAGUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "XAG",
             "quote_volume_24h": 9998.0, "launch_time": _ms(datetime(2022, 1, 1, tzinfo=UTC))},
            {"symbol": "BTCUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "BTC",
             "quote_volume_24h": 50.0, "launch_time": _ms(datetime(2020, 1, 1, tzinfo=UTC))},
        ],
        "source": "public_api",
    }
    sel = acq.select_symbols(disc, size=1, now=datetime(2024, 1, 1, tzinfo=UTC))
    assert sel["selected"] == ["BTCUSDT"]
    assert sel["excluded_non_crypto"] == ["XAGUSDT", "XAUTUSDT"]


def test_selection_excludes_recently_listed_symbols() -> None:
    # An established coin (listed years ago) is kept; a recently-listed memecoin is dropped despite
    # far higher volume, because only ESTABLISHED crypto is eligible (default 365-day minimum age).
    now = datetime(2024, 6, 1, tzinfo=UTC)
    disc = {
        "instruments": [
            {"symbol": "MEMEUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "MEME",
             "quote_volume_24h": 9999.0, "launch_time": _ms(datetime(2024, 5, 1, tzinfo=UTC))},
            {"symbol": "ETHUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "ETH",
             "quote_volume_24h": 10.0, "launch_time": _ms(datetime(2021, 1, 1, tzinfo=UTC))},
        ],
        "source": "public_api",
    }
    sel = acq.select_symbols(disc, size=1, now=now)
    assert sel["selected"] == ["ETHUSDT"]
    assert sel["excluded_recent_listings"] == ["MEMEUSDT"]
    assert sel["min_listing_age_days"] == acq.DEFAULT_MIN_LISTING_AGE_DAYS


def test_selection_min_listing_age_disabled_keeps_recent() -> None:
    # min_listing_age_days=0 disables the established filter (recent symbols pass the age gate).
    now = datetime(2024, 6, 1, tzinfo=UTC)
    disc = {
        "instruments": [
            {"symbol": "NEWUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "NEW",
             "quote_volume_24h": 9999.0, "launch_time": _ms(datetime(2024, 5, 1, tzinfo=UTC))},
        ],
        "source": "public_api",
    }
    sel = acq.select_symbols(disc, size=1, now=now, min_listing_age_days=0)
    assert sel["selected"] == ["NEWUSDT"] and sel["excluded_recent_listings"] == []


# --- download (logic) --------------------------------------------------------


def test_downloader_writes_symbol_1m_csv_with_quote_volume(tmp_path: Path) -> None:
    client = FakeMarketClient(bars=120)
    out = tmp_path / "hist"
    cfg = acq.DownloadConfig(request_delay_seconds=0.0)
    report = acq.download_1m(client, ["BTCUSDT", "ETHUSDT"], out, cfg)
    assert report.passed is True
    btc = out / "BTCUSDT_1m.csv"
    assert btc.is_file()
    header = btc.read_text().splitlines()[0]
    assert header == "timestamp,open,high,low,close,volume,quote_volume"


def test_downloader_uses_public_client_only_and_respects_delay(tmp_path: Path) -> None:
    delays: list[float] = []
    client = FakeMarketClient(bars=10)
    cfg = acq.DownloadConfig(request_delay_seconds=0.25, sleep=delays.append)
    acq.download_1m(client, ["BTCUSDT", "ETHUSDT"], tmp_path / "h", cfg)
    assert delays == [0.25, 0.25]  # one inter-request delay per symbol
    assert all(c.startswith("klines:") for c in client.calls)  # only kline fetches


def test_downloader_skips_complete_file_but_resumes_incomplete(tmp_path: Path) -> None:
    out = tmp_path / "h"
    cfg = acq.DownloadConfig(request_delay_seconds=0.0)
    acq.download_1m(FakeMarketClient(bars=120), ["BTCUSDT"], out, cfg)
    # Second run: the complete file is skipped (no new fetch).
    client2 = FakeMarketClient(bars=120)
    rep = acq.download_1m(client2, ["BTCUSDT"], out, cfg)
    assert rep.symbols[0].status == "skipped_complete"
    assert client2.calls == []
    # Truncate the file -> incomplete -> re-fetched (resumed).
    (out / "BTCUSDT_1m.csv").write_text("timestamp,open,high,low,close,volume,quote_volume\n")
    client3 = FakeMarketClient(bars=120)
    rep3 = acq.download_1m(client3, ["BTCUSDT"], out, cfg)
    assert rep3.symbols[0].status == "resumed" and client3.calls


# --- validation (logic) ------------------------------------------------------


def test_validation_passes_for_complete_files(tmp_path: Path) -> None:
    out = tmp_path / "h"
    cfg = acq.DownloadConfig(request_delay_seconds=0.0)
    acq.download_1m(FakeMarketClient(bars=120), ["BTCUSDT", "ETHUSDT"], out, cfg)
    report = acq.validate_download(out, ["BTCUSDT", "ETHUSDT"], start=None, end=None)
    assert report["passed"] is True and report["validated_symbols"] == 2


def test_validation_fails_when_symbol_missing(tmp_path: Path) -> None:
    out = tmp_path / "h"
    cfg = acq.DownloadConfig(request_delay_seconds=0.0)
    acq.download_1m(FakeMarketClient(bars=120), ["BTCUSDT"], out, cfg)
    report = acq.validate_download(out, ["BTCUSDT", "ETHUSDT"], start=None, end=None)
    assert report["passed"] is False and "ETHUSDT" in report["failing_symbols"]


def test_validation_fails_on_excessive_missing_bars(tmp_path: Path) -> None:
    out = tmp_path / "h"
    out.mkdir()
    # A file with a large gap -> missing_1m_percentage > 0.5%.
    lines = ["timestamp,open,high,low,close,volume,quote_volume"]
    base = int(_T0.timestamp() * 1000)
    for i in list(range(50)) + list(range(500, 600)):  # 100-minute gap
        lines.append(f"{base + i * 60000},100,101,99,100,5,500")
    (out / "BTCUSDT_1m.csv").write_text("\n".join(lines) + "\n")
    report = acq.validate_download(out, ["BTCUSDT"], start=None, end=None)
    assert report["passed"] is False


# --- workflow steps (offline, through the executor) --------------------------


def _ctx_with_client(service: ResearchWorkflowService, client: FakeMarketClient) -> None:
    service.context.market_client_factory = lambda: client


def test_full_acquisition_chain_enables_data_validation(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    # A real historical_csv run (input_data_path set) so the public client path is used.
    client = FakeMarketClient(n_symbols=60, bars=2000)
    _ctx_with_client(service, client)
    service.context.download_universe_size = 3
    run = service.create_run(
        input_data_path=str(service.historical_root),
        start_date="2024-01-01", end_date="2024-02-20",  # 30+ day range (P2J-fix)
    )
    for step in (W.symbol_discovery, W.symbol_selection, W.historical_download,
                 W.download_validation):
        service.enqueue_step(run.run_id, step)
        service.executor.drain()
        assert service.get(run.run_id).steps[step].status == StepStatus.passed
    fresh = service.get(run.run_id)
    assert fresh.steps[W.data_validation].enabled is True
    # Downloaded canonical files exist.
    assert (service.historical_root / "BTCUSDT_1m.csv").is_file()
    disc = _read(service, run.run_id, "symbol_discovery.json")
    assert disc["source"] == "public_api"


def test_download_blocked_when_date_range_under_30_days(
    service: ResearchWorkflowService,
) -> None:
    service.context.min_download_days = 30
    client = FakeMarketClient(bars=200)
    _ctx_with_client(service, client)
    run = service.create_run(
        input_data_path=str(service.historical_root),
        start_date="2024-01-01", end_date="2024-01-10",  # 9 days < 30
    )
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.symbol_selection)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.historical_download)
    service.executor.drain()
    job = service.list_jobs(run.run_id)[0]
    assert job.step_id == "HISTORICAL_DOWNLOAD"
    assert job.error_message == "date_range_less_than_30_days"


def test_download_validation_blocks_data_validation_when_failed(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    import crypto_trading_bot.research.steps as steps_mod

    client = FakeMarketClient(n_symbols=60, bars=200)
    _ctx_with_client(service, client)
    run = service.create_run(input_data_path=str(service.historical_root))
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.symbol_selection)
    service.executor.drain()
    # Make HISTORICAL_DOWNLOAD "pass" without writing any files -> validation must then fail.
    monkeypatch.setitem(
        steps_mod.EXECUTORS, W.historical_download,
        lambda run, ctx, prog: steps_mod.StepResult(passed=True, summary={}),
    )
    service.enqueue_step(run.run_id, W.historical_download)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.download_validation)
    service.executor.drain()
    fresh = service.get(run.run_id)
    assert fresh.steps[W.download_validation].status == StepStatus.failed
    assert fresh.steps[W.data_validation].enabled is False


def test_data_validation_eligible_matches_downloaded_count(
    service: ResearchWorkflowService,
) -> None:
    # Regression: download/validation counted 50 but DATA_VALIDATION used a separate synthetic
    # universe and reported 3. They must now agree - DATA_VALIDATION reads the downloaded files.
    from tests.conftest import run_acquisition_prereqs

    service.context.download_universe_size = 2  # offline: 2 symbols downloaded
    run = service.create_run()  # synthetic (no input path) -> offline download path
    run_acquisition_prereqs(service, run.run_id)
    dlv = _read(service, run.run_id, "download_validation_report.json")
    service.enqueue_step(run.run_id, W.data_validation)
    service.executor.drain()
    fresh = service.get(run.run_id)
    assert fresh.steps[W.data_validation].status == StepStatus.passed
    dv = _read(service, run.run_id, "historical_quality_report.json")
    assert dlv["validated_symbols"] == 2
    assert dv["eligible_symbols"] == 2  # coherent with what was downloaded/validated


# --- next action + readiness -------------------------------------------------


def test_next_action_recommends_symbol_discovery_first(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    assert service.next_action(run.run_id)["target_step"] == "SYMBOL_DISCOVERY"


def test_readiness_points_to_download_steps_when_data_missing(
    service: ResearchWorkflowService,
) -> None:
    service.historical_root.rmdir()
    items = {i["name"]: i for i in service.operational_readiness()["items"]}
    assert items["symbol_discovery_available"]["status"] == "PASS"
    assert items["historical_download_available"]["status"] == "PASS"
    folder = items["historical_data_folder_exists"]
    assert folder["status"] == "WARN" and "Historical Download" in folder["message"]


def test_api_exposes_new_steps_and_guidance(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    steps = {s["step"]: s for s in service.get(run.run_id).to_dict()["steps"]}
    for step in ("SYMBOL_DISCOVERY", "SYMBOL_SELECTION", "HISTORICAL_DOWNLOAD",
                 "DOWNLOAD_VALIDATION"):
        assert step in steps
        assert {"purpose", "next_if_passed", "blocked_if"} <= set(steps[step]["guidance"])


# --- safety ------------------------------------------------------------------


def test_acquisition_uses_only_public_client_no_private_access() -> None:
    import crypto_trading_bot.research._bybit_public as pub
    import crypto_trading_bot.research.acquisition as acquisition

    pub_src = Path(pub.__file__).read_text()  # type: ignore[arg-type]
    # The real adapter wraps the PUBLIC client and never the private/demo ones.
    assert "BybitPublicMarketData" in pub_src
    assert "BybitDemoExecutionClient" not in pub_src
    assert "BybitPrivateWebSocket" not in pub_src
    assert "api_key" not in pub_src.lower() and "apikey" not in pub_src.lower()
    # acquisition.py itself does not import an exchange client directly (only via _bybit_public).
    acq_src = Path(acquisition.__file__).read_text()  # type: ignore[arg-type]
    assert "from crypto_trading_bot.exchange" not in acq_src
    assert "import crypto_trading_bot.exchange" not in acq_src


def test_steps_and_service_do_not_import_exchange_bybit() -> None:
    import crypto_trading_bot.research.service as svc
    import crypto_trading_bot.research.steps as steps

    for mod in (steps, svc):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "exchange.bybit" not in src
        assert "BybitDemoExecutionClient" not in src
