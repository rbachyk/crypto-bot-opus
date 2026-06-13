# Validation Gates (Opus)

> **Claude Opus implementation.** Status: **partially enforced today.**

**Enforced now:**

- **Safety (Phase 1):** mainnet hard gates, instance-isolation requirements,
  order-ownership prefix checks, dashboard-auth requirements, and the deterministic
  pre-trade entry gates — all covered by `tests/`. See [`safety.md`](safety.md).
- **Data quality (Phase 3):** duplicate, gap, and stale-data detection over stored
  klines (`data/quality.py`), used by `scripts/validate_market_data.py`.
- **Backtest metrics (Phase 4):** deterministic, after-cost performance metrics
  (expectancy, expectancy in R, profit factor, planned vs realized RR, drawdown,
  equity curve) computed from a deterministic, reproducible replay.

## Backtest as a validation gate (Phase 4)

The backtester is a **framework for validation, not a profitability claim**. It is
deliberately conservative so it never flatters a strategy:

- Net results only — **after fees + spread + slippage** (adverse costs only).
- **No lookahead** — signals fill at the next bar's open.
- **Intrabar stop/target ambiguity** is resolved to the **stop** (worst case) and
  flagged `ambiguous`.
- **Deterministic** — identical output on identical fixture/stored data.

> A positive backtest does **not** prove live profitability. OHLCV backtesting has
> real limitations: realistic 1m execution needs spread, best bid/ask, trades, or
> order-book data beyond OHLCV.

## Planned

Promotion gates between modes (backtest → paper → shadow → demo → mainnet),
walk-forward validation, and champion/challenger acceptance criteria arrive in
later phases. **Phase 4 includes no risk engine, paper/shadow/demo/live trading,
Bybit private API, or order placement.**
