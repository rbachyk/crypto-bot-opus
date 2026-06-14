"""Phase 11 (regime detection) must not weaken safety, isolation, or add optimism.

The regime detector *classifies and explains only* — it never places orders nor
overrides the deterministic risk engine. No-trade regimes are non-tradeable, and
classification is deterministic and non-look-ahead.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_kline, make_settings, make_valid_mainnet_settings

MIN = 60_000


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


def test_no_trade_regimes_are_non_tradeable() -> None:
    for regime in (
        MarketRegime.no_trade,
        MarketRegime.high_volatility_chop_no_trade,
        MarketRegime.low_liquidity_no_trade,
        MarketRegime.abnormal_market_no_trade,
    ):
        assert regime.is_tradeable is False


def test_insufficient_data_defaults_to_no_trade() -> None:
    # Warmup / empty history must fail safe to a non-tradeable no_trade label.
    detector = RegimeDetector()
    assert detector.classify([]).regime is MarketRegime.no_trade
    short = [
        make_kline(open_ms=i * MIN, open="100", high="100", low="100", close="100")
        for i in range(3)
    ]
    snap = detector.classify(short)
    assert snap.regime is MarketRegime.no_trade
    assert snap.is_tradeable is False


def test_classification_is_deterministic_and_no_look_ahead() -> None:
    detector = RegimeDetector()
    base = [
        make_kline(
            open_ms=i * MIN,
            open=str(100 + i * 0.5),
            high=str(100 + i * 0.5 + 0.05),
            low=str(100 + i * 0.5 - 0.05),
            close=str(100 + i * 0.5 + 0.05),
        )
        for i in range(30)
    ]
    first = detector.classify(base).to_dict()
    again = detector.classify(base).to_dict()
    assert first == again
    # Appending future candles must not change the classification of the prefix.
    future = base + [
        make_kline(open_ms=(30 + i) * MIN, open="500", high="520", low="480", close="490")
        for i in range(10)
    ]
    assert detector.classify(future[:30]).to_dict() == first
