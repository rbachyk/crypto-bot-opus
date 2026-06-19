"""Performance analytics + trade-history filters."""

from __future__ import annotations

from sqlalchemy.orm import Session

from crypto_trading_bot.domain.market_data import utc_from_millis
from tests.dashboard.conftest import MIN, DashboardHarness, make_closed_trade


def _seed_mixed(session: Session) -> None:
    # net: +20, -10, +30, -10  -> profit factor 50/20 = 2.5, expectancy 7.5, avg R 0.75
    make_closed_trade(session, net_pnl="20", r_multiple="2", closed_at=utc_from_millis(1 * MIN))
    make_closed_trade(session, net_pnl="-10", r_multiple="-1", closed_at=utc_from_millis(2 * MIN))
    make_closed_trade(session, net_pnl="30", r_multiple="3", closed_at=utc_from_millis(3 * MIN))
    make_closed_trade(session, net_pnl="-10", r_multiple="-1", closed_at=utc_from_millis(4 * MIN))


_DAY = 86_400_000


def test_timeseries_groups_by_grain_with_cumulative_equity(dash: DashboardHarness) -> None:
    dash.seed(
        lambda s: (
            make_closed_trade(s, net_pnl="10", closed_at=utc_from_millis(1 * _DAY)),
            make_closed_trade(s, net_pnl="-4", closed_at=utc_from_millis(2 * _DAY)),
            make_closed_trade(s, net_pnl="6", closed_at=utc_from_millis(40 * _DAY)),  # next month
        )
    )
    day = dash.client.get("/performance/timeseries?grain=day", auth=dash.auth).json()
    assert day["grain"] == "day" and len(day["buckets"]) == 3
    assert [b["cum_equity"] for b in day["buckets"]] == ["110", "106", "112"]

    month = dash.client.get("/performance/timeseries?grain=month", auth=dash.auth).json()
    assert len(month["buckets"]) == 2  # two days in month 1, one in month 2
    assert month["buckets"][0]["net_pnl"] == "6"  # 10 - 4
    assert month["buckets"][1]["net_pnl"] == "6"


def test_timeseries_respects_date_and_symbol_filters(dash: DashboardHarness) -> None:
    def _seed(s: Session) -> None:
        make_closed_trade(s, symbol="ETHUSDT", net_pnl="10", closed_at=utc_from_millis(1 * _DAY))
        make_closed_trade(s, symbol="BTCUSDT", net_pnl="99", closed_at=utc_from_millis(1 * _DAY))
        make_closed_trade(s, symbol="ETHUSDT", net_pnl="5", closed_at=utc_from_millis(9 * _DAY))

    dash.seed(_seed)
    eth = dash.client.get("/performance/timeseries?grain=day&symbol=ETHUSDT", auth=dash.auth).json()
    assert [b["net_pnl"] for b in eth["buckets"]] == ["10", "5"]  # BTC's 99 excluded
    win = dash.client.get(
        "/performance/timeseries?grain=day&symbol=ETHUSDT&start=1970-01-05", auth=dash.auth
    ).json()
    assert [b["net_pnl"] for b in win["buckets"]] == ["5"]  # date window trims the first day


def test_summary_metrics(dash: DashboardHarness) -> None:
    dash.seed(_seed_mixed)
    p = dash.client.get("/performance/summary", auth=dash.auth).json()
    assert p["trade_count"] == 4
    assert p["net_profit"] == "30"  # 20-10+30-10
    assert p["gross_profit"] == "50"
    assert p["gross_loss"] == "-20"
    assert p["profit_factor"] == "2.5"
    assert p["win_rate"] == "0.5"
    assert p["expectancy"] == "7.5"
    assert p["expectancy_r"] == "0.75"
    assert p["average_planned_rr"] == "2"


def test_equity_and_drawdown_curves(dash: DashboardHarness) -> None:
    dash.seed(_seed_mixed)
    eq = dash.client.get("/performance/equity-curve", auth=dash.auth).json()
    # seed + 4 trades -> 5 points, ending at 100+50
    assert [pt["equity"] for pt in eq["points"]] == ["100", "120", "110", "140", "130"]

    dd = dash.client.get("/performance/drawdown", auth=dash.auth).json()
    assert dd["max_drawdown"] == "10"  # peak 120 -> 110
    assert len(dd["points"]) == 5


def test_empty_performance_is_safe(dash: DashboardHarness) -> None:
    p = dash.client.get("/performance/summary", auth=dash.auth).json()
    assert p["trade_count"] == 0
    assert p["net_profit"] == "0"
    assert p["profit_factor"] is None


def test_trade_date_filters(dash: DashboardHarness) -> None:
    dash.seed(_seed_mixed)
    # Window covering minutes 2..3 only -> 2 trades. Use params= for correct encoding.
    params = {
        "start": utc_from_millis(2 * MIN).isoformat(),
        "end": utc_from_millis(3 * MIN).isoformat(),
    }
    rows = dash.client.get("/trades", params=params, auth=dash.auth).json()
    assert len(rows) == 2


def test_invalid_date_filter_returns_400(dash: DashboardHarness) -> None:
    r = dash.client.get("/trades", params={"start": "not-a-date"}, auth=dash.auth)
    assert r.status_code == 400


def test_trade_symbol_and_mode_filters(dash: DashboardHarness) -> None:
    def seed(session: Session) -> None:
        make_closed_trade(session, symbol="ETHUSDT", trading_mode="paper")
        make_closed_trade(session, symbol="BTCUSDT", trading_mode="shadow")

    dash.seed(seed)
    assert len(dash.client.get("/trades?symbol=ETHUSDT", auth=dash.auth).json()) == 1
    assert len(dash.client.get("/trades?mode=shadow", auth=dash.auth).json()) == 1
    assert len(dash.client.get("/trades", auth=dash.auth).json()) == 2


def _seed_breakdown(session: Session) -> None:
    make_closed_trade(
        session,
        side="long",
        symbol="ETHUSDT",
        net_pnl="20",
        r_multiple="2",
        strategy_name="trend",
        trading_mode="paper",
        regime="trend_up",
        closed_at=utc_from_millis(1 * MIN),
    )
    make_closed_trade(
        session,
        side="short",
        symbol="BTCUSDT",
        net_pnl="-10",
        r_multiple="-1",
        strategy_name="range",
        trading_mode="paper",
        regime="range",
        closed_at=utc_from_millis(2 * MIN),
    )


def test_performance_breakdowns(dash: DashboardHarness) -> None:
    dash.seed(_seed_breakdown)
    b = dash.client.get("/performance/breakdowns", auth=dash.auth).json()
    assert set(b) == {"by_side", "by_strategy", "by_regime", "by_mode", "by_session"}
    assert "long" in b["by_side"] and "short" in b["by_side"]
    assert "trend" in b["by_strategy"] and "range" in b["by_strategy"]


def test_performance_daily(dash: DashboardHarness) -> None:
    dash.seed(_seed_breakdown)
    days = dash.client.get("/performance/daily", auth=dash.auth).json()
    assert len(days) >= 1
    assert all({"date", "net_pnl", "trades"} <= set(d) for d in days)


def test_performance_breakdowns_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/performance/breakdowns").status_code == 401
    assert dash.client.get("/performance/daily").status_code == 401
