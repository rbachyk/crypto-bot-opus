"""Multi-pair paper runner: BE stop management frees the open-risk budget end-to-end."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.models import SimPosition
from crypto_trading_bot.execution.portfolio_runner import (
    PortfolioPaperRunner,
    apply_breakeven_stop,
)
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _k(symbol: str, i: int, close: str) -> Kline:
    # Tight 0.5% wicks: narrower than the strategy's 1%-below stop, so a held position is not
    # stopped out by its own bar's wick (keeps the scenario deterministic).
    c = D(close)
    return Kline(
        exchange=Exchange.bybit,
        symbol=symbol,
        timeframe=Timeframe.h1,
        open_time=_T0 + timedelta(hours=i),
        close_time=_T0 + timedelta(hours=i + 1),
        open=c,
        high=c * D("1.005"),
        low=c * D("0.995"),
        close=c,
        volume=D("1"),
    )


class _AlwaysLong(Strategy):
    """Stub: always wants a long with a 1%-below stop (deterministic for the test)."""

    name = "stub_long"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        price = history[-1].close
        return Signal(SignalType.long, stop_loss=price * D("0.99"), take_profit=price * D("1.10"))


class _NeverTrade(Strategy):
    name = "stub_flat"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        return FLAT


# --- the breakeven helper ----------------------------------------------------


def _pos(side: PositionSide, entry: str, stop: str, rpu: str) -> SimPosition:
    return SimPosition(
        side=side,
        quantity=D("1"),
        entry_ref=D(entry),
        entry_fill=D(entry),
        stop=D(stop),
        target=None,
        risk_per_unit=D(rpu),
        planned_rr=D("0"),
        entry_index=0,
        entry_time=_T0,
        client_order_id="CBOT_OPUS-x",
    )


def test_breakeven_moves_stop_only_after_one_r() -> None:
    pos = _pos(PositionSide.long, entry="100", stop="99", rpu="1")
    assert apply_breakeven_stop(pos, D("100.5"), trigger_r=D("1")) is False  # only 0.5R
    assert pos.stop == D("99")
    assert apply_breakeven_stop(pos, D("101"), trigger_r=D("1")) is True  # 1R reached
    assert pos.stop == D("100")  # moved to breakeven
    assert apply_breakeven_stop(pos, D("102"), trigger_r=D("1")) is False  # already BE


def test_breakeven_short_side() -> None:
    pos = _pos(PositionSide.short, entry="100", stop="101", rpu="1")
    assert apply_breakeven_stop(pos, D("99"), trigger_r=D("1")) is True
    assert pos.stop == D("100")


# --- end-to-end portfolio budget --------------------------------------------


def _manager(*, at_risk_cap: int = 1) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    for sym in ("ETHUSDT", "BTCUSDT"):
        reg.upsert(
            replace(
                reg.get(sym),
                enabled=True,
                allowed_trading_modes=frozenset({TradingMode.backtest}),
            )
        )
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),  # engine count not the binding gate
        config=PortfolioRiskConfig(
            max_total_positions=at_risk_cap,
            max_total_open_positions=9,
            max_total_risk_pct=D("9"),
            max_correlated_risk_pct=D("9"),
        ),
    )


# Under ranked selection the alphabetically-first symbol wins the neutral tie-break, so the symbol
# that runs +1R is named AAAUSDT (ranked first) and the static one ZZZUSDT. Next-bar timing means a
# signal from a closed bar fills at the *following* bar's open, so prices/bar counts account for the
# one-bar delay before the +1R breakeven trigger.


def _aaa_manager(*, at_risk_cap: int = 1) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=["AAAUSDT", "ZZZUSDT"])
    for sym in ("AAAUSDT", "ZZZUSDT"):
        reg.upsert(
            replace(
                reg.get(sym), enabled=True, allowed_trading_modes=frozenset({TradingMode.backtest})
            )
        )
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=at_risk_cap,
            max_total_open_positions=9,
            max_total_risk_pct=D("9"),
            max_correlated_risk_pct=D("9"),
        ),
    )


def test_breakeven_winner_frees_a_slot_for_the_second_pair() -> None:
    # AAA opens first (ranked first) and blocks ZZZ under a 1-at-risk cap. AAA then runs +1R, its
    # stop moves to breakeven (risk 0), and ZZZ finally opens - the budget freed end-to-end.
    runner = PortfolioPaperRunner(
        manager=_aaa_manager(at_risk_cap=1),
        strategies={"AAAUSDT": _AlwaysLong(), "ZZZUSDT": _AlwaysLong()},
        trading_mode=TradingMode.backtest,
        be_trigger_r=D("1"),
    )
    # AAA: signal at bar0 close(100) -> fills bar1 open(101), stop ~99.99 (rpu ~1.01); rises to 103
    # so gain >= 1R triggers breakeven. ZZZ stays flat at 100 forever.
    aaa = [_k("AAAUSDT", i, c) for i, c in enumerate(["100", "101", "102", "103", "103"])]
    zzz = [_k("ZZZUSDT", i, "100") for i in range(5)]
    result = runner.run({"AAAUSDT": aaa, "ZZZUSDT": zzz})

    assert result.opened == 2  # both eventually opened
    assert result.breakeven_moves >= 1
    assert runner.brokers["AAAUSDT"].has_position()
    assert runner.brokers["ZZZUSDT"].has_position()


def test_without_breakeven_the_second_pair_stays_blocked() -> None:
    # Same setup but AAA never moves (no BE) -> it keeps the only at-risk slot -> ZZZ never opens.
    runner = PortfolioPaperRunner(
        manager=_aaa_manager(at_risk_cap=1),
        strategies={"AAAUSDT": _AlwaysLong(), "ZZZUSDT": _AlwaysLong()},
        trading_mode=TradingMode.backtest,
        be_trigger_r=D("1"),
    )
    aaa = [_k("AAAUSDT", i, "100") for i in range(5)]  # flat -> never reaches +1R
    zzz = [_k("ZZZUSDT", i, "100") for i in range(5)]
    result = runner.run({"AAAUSDT": aaa, "ZZZUSDT": zzz})

    assert result.opened == 1  # only AAA
    assert result.breakeven_moves == 0
    assert result.rejections_by_reason.get("too_many_positions", 0) > 0
    assert not runner.brokers["ZZZUSDT"].has_position()


def test_higher_at_risk_cap_allows_both_without_breakeven() -> None:
    runner = PortfolioPaperRunner(
        manager=_manager(at_risk_cap=2),
        strategies={"ETHUSDT": _AlwaysLong(), "BTCUSDT": _AlwaysLong()},
        trading_mode=TradingMode.backtest,
    )
    # 5 bars: with max 1 new entry per decision cycle + next-bar fills, the two symbols open on
    # successive cycles, so both are open by the end.
    eth = [_k("ETHUSDT", i, "100") for i in range(5)]
    btc = [_k("BTCUSDT", i, "100") for i in range(5)]
    result = runner.run({"ETHUSDT": eth, "BTCUSDT": btc})
    assert result.opened == 2
