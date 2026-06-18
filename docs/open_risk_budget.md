# Breakeven-Aware Open-Risk Budget

> Status: **implemented**. The centralized portfolio risk manager now gates new entries by
> **aggregate open risk**, and a position trailed to breakeven (or better) is treated as
> **out of risk** — freeing both the risk budget and a position slot.

## Problem

With signals appearing on *any* symbol (multi-symbol), gating new entries purely by a **count**
of open positions is wrong: a position whose stop has been moved to breakeven carries **no
remaining risk**, yet a count cap would still block opening another. Real discretionary traders
scale out / move stops to breakeven precisely so they can take more positions while total
at-risk stays bounded. The risk manager should reflect that.

## Design (`portfolio/risk_manager.py`)

* **`remaining_risk_at_stop(side, entry, stop, quantity)`** — the position's *remaining* dollar
  risk-at-stop. A long with `stop ≥ entry` (or a short with `stop ≤ entry`) returns **0**. It can
  only ever *lower* risk to zero, never raise it (no escalation — the anti-martingale guarantee
  is preserved).
* **`OpenPositionRisk.from_stop(...)`** + **`.is_at_risk`** — build a position's exposure from its
  *current* stop, so a trailed/scaled-out position correctly reports zero.
* **`PortfolioState.at_risk_count()`** — open positions that still carry risk (BE+ excluded).

The `PortfolioRiskManager` gates a new entry on:

1. **at-risk position cap** (`max_total_positions`) — counts only positions that still carry risk,
   so a BE+ position **frees a slot**;
2. an **operational ceiling** (`max_total_open_positions`, default 5) on *all* open positions
   (risk-free included) so they cannot stack without bound;
3. the **open-risk budget** (`max_total_risk_pct`) — `total_risk()` already excludes BE+
   positions (their `risk_amount` is 0), so a BE+ position **frees budget** for a new entry;
4. per-symbol risk + correlated-exposure caps (unchanged).

The shipped conservative defaults are unchanged (`max_total_positions = 1`), so safety is not
weakened; the capability is opt-in via config. The caller (a runner) must build
`OpenPositionRisk` via `from_stop` after a stop moves, so remaining risk stays current. This is
the **directional** path; the carry path (`evaluate_carry`) has no stop and is unaffected.

## Exercised end-to-end (`execution/portfolio_runner.py`)

`PortfolioPaperRunner` manages **stop-to-breakeven** (`apply_breakeven_stop`: move the stop to
entry once a position has run `be_trigger_r` R) and, each bar, rebuilds `PortfolioState` from
every open position's *current* stop. A winner trailed to breakeven therefore frees room for
another pair to open — demonstrated in tests (and, without the BE move, the second pair stays
blocked). This runner is also the engine of the multi-symbol combined backtest
(`docs/strategy_experiments.md`).
