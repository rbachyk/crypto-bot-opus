"""Phase 10 must not weaken safety, defaults, isolation, or introduce optimism."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_settings, make_valid_mainnet_settings


def test_opus_instance_defaults_unchanged() -> None:
    s = Settings(_env_file=None)
    assert s.bot_instance_id == "opus"
    assert s.order_client_id_prefix == "CBOT_OPUS"
    assert s.api_port == 8003
    assert s.dashboard_port == 8503
    assert s.public_dashboard_url == "https://crypto-bot-opus.datonum.com"


def test_mainnet_disabled_by_default() -> None:
    s = Settings(_env_file=None)
    assert s.enable_mainnet_trading is False
    assert s.mainnet_trading_allowed is False


def test_unsafe_mainnet_config_rejected() -> None:
    with pytest.raises(ValidationError):
        make_valid_mainnet_settings(enable_mainnet_trading=False)


def test_foreign_prefix_ownership_rejected() -> None:
    assert owns_client_order_id("CBOT_OPUS-1", "CBOT_OPUS") is True
    assert owns_client_order_id("CBOT_CODEX-1", "CBOT_OPUS") is False
    assert owns_client_order_id("CBOT_CLAUDE-1", "CBOT_OPUS") is False


def test_secrets_not_exposed() -> None:
    s = make_settings(bybit_demo_api_key="SECRETK", bybit_demo_api_secret="SECRETS")
    assert "SECRETK" not in str(s.safe_public_config())


def test_net_pnl_is_after_all_costs_not_optimistic() -> None:
    # A backtest with non-zero costs must report net < gross (costs only ever hurt).
    from collections.abc import Sequence

    from crypto_trading_bot.backtest.costs import ConservativeCostModel
    from crypto_trading_bot.backtest.engine import BacktestEngine
    from crypto_trading_bot.backtest.models import BacktestConfig
    from crypto_trading_bot.domain.market_data import Kline
    from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy
    from tests.conftest import make_kline

    class OneShot(Strategy):
        name = "oneshot"

        def __init__(self, sig: Signal) -> None:
            self.sig = sig

        @property
        def warmup(self) -> int:
            return 1

        def evaluate(self, history: Sequence[Kline]) -> Signal:
            return self.sig if len(history) == 1 else FLAT

    sig = Signal(SignalType.long, Decimal("95"), Decimal("110"), "x")
    candles = [
        make_kline(open_ms=0, open="100", high="100", low="100", close="100"),
        make_kline(open_ms=60_000, open="100", high="110", low="100", close="105"),
    ]
    res = BacktestEngine(
        OneShot(sig),
        cost_model=ConservativeCostModel.from_bps(funding_bps_per_8h="10"),
        config=BacktestConfig(starting_equity=Decimal("100")),
    ).run(candles)
    t = res.trades[0]
    assert t.net_pnl < t.gross_pnl  # costs reduce the result; never flattered
    assert t.fees > 0 and t.spread_cost > 0 and t.slippage_cost > 0 and t.funding > 0
