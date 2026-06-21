"""Typed, validated application settings.

The :class:`Settings` object is the single source of truth for configuration and
enforces the non-negotiable safety rules from CLAUDE.md *at construction time*:

* mainnet trading is disabled by default and requires every hard gate to pass;
* instance isolation (``bot_instance_id``) is required outside of backtests;
* an order-ownership prefix is required for any order-placing mode;
* dashboard authentication is required for demo/mainnet-style deployments.

Money/risk values use :class:`decimal.Decimal` to avoid binary float error.
Secrets use :class:`pydantic.SecretStr` and are never emitted by
:meth:`Settings.safe_public_config`.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Any

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from crypto_trading_bot.domain.enums import Environment, TradingMode

# Exact phrase an operator must set to acknowledge real-money risk.
REQUIRED_MAINNET_ACKNOWLEDGEMENT = "I understand this can lose real money"

# Conservative upper bounds that mainnet risk config must respect. These are
# *safety ceilings*, not recommended values; the defaults below are well inside.
_MAINNET_MAX_RISK_PER_TRADE_PCT = Decimal("2.0")
_MAINNET_MAX_LEVERAGE = Decimal("10")
_MAINNET_MAX_DAILY_LOSS_PCT = Decimal("10.0")
_MAINNET_MAX_TOTAL_DRAWDOWN_PCT = Decimal("30.0")


def _secret_present(value: SecretStr | None) -> bool:
    return value is not None and bool(value.get_secret_value().strip())


class Settings(BaseSettings):
    """Validated configuration loaded from environment / ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # Validate again on assignment so post-construction tweaks stay safe.
        validate_assignment=True,
    )

    # --- Environment & mode -------------------------------------------------
    environment: Environment = Environment.development
    trading_mode: TradingMode = TradingMode.paper

    # --- Market scope -------------------------------------------------------
    exchange: str = "bybit"
    default_symbol: str = "ETHUSDT"
    symbols: list[str] = Field(default_factory=lambda: ["ETHUSDT"])

    # --- Instance isolation -------------------------------------------------
    bot_instance_id: str = "opus"
    bot_name: str = "crypto-trading-bot-opus"
    order_client_id_prefix: str = "CBOT_OPUS"

    # --- Capital & risk (conservative defaults for ~$100) -------------------
    account_starting_capital_usd: Decimal = Decimal("100")
    risk_per_trade_pct: Decimal = Decimal("0.5")
    max_daily_loss_pct: Decimal = Decimal("3.0")
    max_weekly_loss_pct: Decimal = Decimal("6.0")
    max_total_drawdown_pct: Decimal = Decimal("15.0")
    max_leverage: Decimal = Decimal("2")

    # --- Mainnet hard gates -------------------------------------------------
    enable_mainnet_trading: bool = False
    mainnet_acknowledgement: str = ""
    emergency_stop_active: bool = False
    # --- Demo gate (P2P) — demo is a safe mode but still disabled by default --
    enable_demo_trading: bool = False

    # --- Exchange credentials (mainnet; never logged) ----------------------
    bybit_api_key: SecretStr | None = None
    bybit_api_secret: SecretStr | None = None

    # --- Bybit DEMO execution credentials (Phase 8; never logged) ----------
    # Separate from mainnet keys: demo never uses mainnet credentials and mainnet
    # never uses demo credentials. Keys must NOT have withdrawal permission.
    bybit_demo_api_key: SecretStr | None = None
    bybit_demo_api_secret: SecretStr | None = None
    bybit_demo_base_url: str = "https://api-demo.bybit.com"
    bybit_recv_window_ms: int = 5000

    # --- Dashboard / API security ------------------------------------------
    dashboard_auth_enabled: bool = True
    dashboard_auth_username: str = "admin"
    dashboard_auth_password: SecretStr | None = None
    dashboard_auth_password_hash: str | None = None
    api_port: int = Field(default=8003, ge=1, le=65535)
    dashboard_port: int = Field(default=8503, ge=1, le=65535)
    public_dashboard_url: str = "https://crypto-bot-opus.datonum.com"

    # --- Logging ------------------------------------------------------------
    log_level: str = "INFO"
    log_json: bool = True

    # --- Database (Phase 2) -------------------------------------------------
    # A full SQLAlchemy URL, e.g.
    #   postgresql+psycopg://user:pass@localhost:5432/crypto_bot_opus
    # Treated as a secret because it may embed a password; never persisted or
    # returned by safe_public_config().
    database_url: SecretStr | None = None
    database_echo: bool = False

    # ----------------------------------------------------------------- props
    @property
    def requires_instance_isolation(self) -> bool:
        return self.trading_mode.requires_instance_isolation

    @property
    def requires_order_prefix(self) -> bool:
        return self.trading_mode.requires_order_prefix

    @property
    def requires_dashboard_auth(self) -> bool:
        """Demo/mainnet environments and order-placing modes must be authenticated."""
        return (
            self.environment in (Environment.demo, Environment.mainnet)
            or self.trading_mode.requires_order_prefix
        )

    @property
    def is_mainnet_context(self) -> bool:
        return (
            self.environment == Environment.mainnet
            or self.trading_mode == TradingMode.live_mainnet
            or self.enable_mainnet_trading
        )

    @property
    def mainnet_trading_allowed(self) -> bool:
        """True only when *every* hard gate passes. False by default."""
        return not self.mainnet_gate_failures()

    # ----------------------------------------------------------------- gates
    def _risk_safety_failures(self) -> list[str]:
        failures: list[str] = []
        if not (Decimal("0") < self.risk_per_trade_pct <= _MAINNET_MAX_RISK_PER_TRADE_PCT):
            failures.append(
                f"RISK_PER_TRADE_PCT={self.risk_per_trade_pct} outside safe range "
                f"(0, {_MAINNET_MAX_RISK_PER_TRADE_PCT}]"
            )
        if self.max_leverage > _MAINNET_MAX_LEVERAGE:
            failures.append(
                f"MAX_LEVERAGE={self.max_leverage} exceeds ceiling {_MAINNET_MAX_LEVERAGE}"
            )
        if self.max_daily_loss_pct > _MAINNET_MAX_DAILY_LOSS_PCT:
            failures.append(
                f"MAX_DAILY_LOSS_PCT={self.max_daily_loss_pct} exceeds ceiling "
                f"{_MAINNET_MAX_DAILY_LOSS_PCT}"
            )
        if self.max_total_drawdown_pct > _MAINNET_MAX_TOTAL_DRAWDOWN_PCT:
            failures.append(
                f"MAX_TOTAL_DRAWDOWN_PCT={self.max_total_drawdown_pct} exceeds ceiling "
                f"{_MAINNET_MAX_TOTAL_DRAWDOWN_PCT}"
            )
        return failures

    def mainnet_gate_failures(self) -> list[str]:
        """Return human-readable reasons mainnet trading is NOT permitted.

        An empty list means all hard gates pass. This never raises, so callers
        can surface the full set of problems at once.
        """
        failures: list[str] = []
        if self.environment != Environment.mainnet:
            failures.append("ENVIRONMENT must be 'mainnet'")
        if self.trading_mode != TradingMode.live_mainnet:
            failures.append("TRADING_MODE must be 'live_mainnet'")
        if not self.enable_mainnet_trading:
            failures.append("ENABLE_MAINNET_TRADING must be true")
        if self.mainnet_acknowledgement != REQUIRED_MAINNET_ACKNOWLEDGEMENT:
            failures.append("MAINNET_ACKNOWLEDGEMENT is missing or incorrect")
        if not _secret_present(self.bybit_api_key) or not _secret_present(self.bybit_api_secret):
            failures.append("Valid mainnet API key and secret are required")
        if self.emergency_stop_active:
            failures.append("Emergency stop is active")
        if not self.dashboard_auth_enabled:
            failures.append("Dashboard authentication must be enabled")
        failures.extend(self._risk_safety_failures())
        return failures

    # ------------------------------------------------------------ validation
    @model_validator(mode="after")
    def _validate_safety_invariants(self) -> Settings:
        # Basic risk-config sanity for ALL modes (defence against footguns).
        if self.account_starting_capital_usd <= 0:
            raise ValueError("ACCOUNT_STARTING_CAPITAL_USD must be positive")
        if self.risk_per_trade_pct <= 0:
            raise ValueError("RISK_PER_TRADE_PCT must be positive")
        for name in ("max_daily_loss_pct", "max_weekly_loss_pct", "max_total_drawdown_pct"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name.upper()} must not be negative")
        if self.max_leverage < 1:
            raise ValueError("MAX_LEVERAGE must be >= 1")

        # Instance isolation: required for every non-backtest mode.
        if self.requires_instance_isolation and not self.bot_instance_id.strip():
            raise ValueError(
                f"BOT_INSTANCE_ID is required for trading_mode={self.trading_mode.value}"
            )

        # Order ownership prefix: required for any order-placing mode.
        if self.requires_order_prefix and not self.order_client_id_prefix.strip():
            raise ValueError(
                f"ORDER_CLIENT_ID_PREFIX is required for trading_mode={self.trading_mode.value}"
            )

        # Dashboard auth: must be enabled *and* have credentials for exposed deploys.
        if self.requires_dashboard_auth:
            if not self.dashboard_auth_enabled:
                raise ValueError(
                    "DASHBOARD_AUTH_ENABLED must be true for demo/mainnet/order-placing deployments"
                )
            if not self.dashboard_auth_username.strip():
                raise ValueError("DASHBOARD_AUTH_USERNAME is required when auth is enabled")
            has_password = _secret_present(self.dashboard_auth_password)
            if not (has_password or self.dashboard_auth_password_hash):
                raise ValueError(
                    "DASHBOARD_AUTH_PASSWORD or DASHBOARD_AUTH_PASSWORD_HASH is required "
                    "when auth is enabled"
                )

        # Mainnet hard gates: if anything signals mainnet intent, ALL gates must pass.
        if self.is_mainnet_context:
            failures = self.mainnet_gate_failures()
            if failures:
                raise ValueError(
                    "Mainnet trading is gated and the following hard checks failed: "
                    + "; ".join(failures)
                )

        return self

    # -------------------------------------------------------- safe rendering
    def safe_public_config(self) -> dict[str, Any]:
        """Configuration safe to expose in status endpoints / logs.

        Secrets (API keys, dashboard password/hash, the acknowledgement phrase)
        are deliberately excluded. Credentials are reported only as booleans.
        """
        return {
            "bot_instance_id": self.bot_instance_id,
            "bot_name": self.bot_name,
            "order_client_id_prefix": self.order_client_id_prefix,
            "environment": self.environment.value,
            "trading_mode": self.trading_mode.value,
            "exchange": self.exchange,
            "default_symbol": self.default_symbol,
            "symbols": list(self.symbols),
            "account_starting_capital_usd": str(self.account_starting_capital_usd),
            "risk_per_trade_pct": str(self.risk_per_trade_pct),
            "max_daily_loss_pct": str(self.max_daily_loss_pct),
            "max_weekly_loss_pct": str(self.max_weekly_loss_pct),
            "max_total_drawdown_pct": str(self.max_total_drawdown_pct),
            "max_leverage": str(self.max_leverage),
            "enable_mainnet_trading": self.enable_mainnet_trading,
            "mainnet_trading_allowed": self.mainnet_trading_allowed,
            "emergency_stop_active": self.emergency_stop_active,
            "dashboard_auth_enabled": self.dashboard_auth_enabled,
            "dashboard_auth_configured": bool(
                _secret_present(self.dashboard_auth_password) or self.dashboard_auth_password_hash
            ),
            "api_port": self.api_port,
            "dashboard_port": self.dashboard_port,
            "public_dashboard_url": self.public_dashboard_url,
            "has_exchange_credentials": _secret_present(self.bybit_api_key)
            and _secret_present(self.bybit_api_secret),
            # Only whether DEMO credentials are configured — never the values.
            "has_demo_credentials": self.has_demo_credentials,
            # Only whether a database is configured — never the URL/credentials.
            "has_database_url": self.database_url is not None,
        }

    @property
    def has_demo_credentials(self) -> bool:
        return _secret_present(self.bybit_demo_api_key) and _secret_present(
            self.bybit_demo_api_secret
        )

    def demo_credentials(self) -> tuple[str, str]:
        """Return (api_key, api_secret) for Bybit DEMO. Raises if not configured.

        Demo credentials are never the mainnet keys and are never included in
        :meth:`safe_public_config`.
        """
        if not self.has_demo_credentials:
            raise ValueError("Bybit demo credentials are not configured")
        assert self.bybit_demo_api_key is not None
        assert self.bybit_demo_api_secret is not None
        return (
            self.bybit_demo_api_key.get_secret_value(),
            self.bybit_demo_api_secret.get_secret_value(),
        )

    def database_dsn(self) -> str:
        """Return the configured SQLAlchemy database URL.

        Raises if no database is configured. The raw value (which may contain a
        password) is intentionally only available through this explicit call and
        is never included in :meth:`safe_public_config`.
        """
        if self.database_url is None:
            raise ValueError("DATABASE_URL is not configured")
        return self.database_url.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached, process-wide :class:`Settings` instance."""
    return Settings()
