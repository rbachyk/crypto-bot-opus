# Strategy Experiments — multi-symbol combined backtests & comparison

> Status: **implemented (first slice)**. The canonical backtest base is now **multi-symbol,
> combined across symbols**, and strategies/configs are compared by running them from the
> dashboard as **background jobs** whose results are stored and shown read-only.

## Why

A strategy judged on a single symbol over one window tells you almost nothing — it overfits and
ignores how the strategy behaves as part of a *book*. The new base runs the full
**signal → portfolio risk → executor** path across a **basket** of symbols and **combines the
closed trades across symbols** into one performance picture. Comparing strategies and configs on
that base is how we separate "looks reasonable" from "has a measured edge."

This mirrors the regime-detector lesson: do not *assume* a strategy works — **measure** it.

## The canonical base — `backtest/multi_symbol.py`

`run_multi_symbol_backtest(...)` drives a basket through:

* **signal** — each symbol's `Strategy.evaluate(history)` proposes an entry;
* **risk** — the centralized `PortfolioRiskManager` (Phase 17) approves/sizes, applying the
  breakeven-aware open-risk budget (see `docs/open_risk_budget.md`);
* **executor** — one `SimulatedBroker` per symbol fills (conservative, stop-first intrabar).

It then **combines every closed trade across symbols, interleaved by exit time**, into one
`PerformanceMetrics` (the same `analytics.metrics.compute_metrics` the whole project trusts) and
a per-symbol breakdown. Output: `MultiSymbolBacktestResult` (combined + per-symbol + the run).
Deterministic; paper only. This is "our true base from now on."

The `PortfolioPaperRunner` (`execution/portfolio_runner.py`) emits a full `BacktestTrade` per
close, so combined metrics are identical in shape to Gate A and the dashboard.

## Strategy factory — `strategies/factory.py`

`build_strategy(name, overrides)` instantiates any registered strategy with config overrides
coerced to each parameter's declared type (Decimal / int / float / bool), so a config can arrive
as strings from a form. `STRATEGY_FAMILIES` groups them:

| family | strategies |
| --- | --- |
| trend | `ma_trend_pullback`, `regime_trend_continuation` |
| breakout | `vol_expansion_breakout` |
| range | `range_mean_reversion_vwap` |

Unknown names / override keys are rejected loudly.

## Regime-gated standalone testing (and the 5m default)

A standalone strategy backtested **naked** trades in *every* regime — a trend strategy is graded
on range chop it was never built for, so it fails by design and the comparison is meaningless. So
**single strategies are regime-gated by default**: `build_experiment_strategy` wraps any one
strategy in a single-member `RegimeRoutedStrategy` (`strategies/regime_gating.py`) gated to its
family's allowed regimes — the same routing the live combination uses. This applies to the
variant *screen* too, so the screen-then-combine selection is finally based on each variant run
*the way it would actually trade*.

* **Detector approaches** (`REGIME_APPROACHES`): `base`, `sensitive` (calls trends earlier), and
  `strict` (only strong moves) — the regime detector is a research variable, not a constant. Pick
  one per run via the `_detector` config key (default `base`); `_detector="none"` runs the
  strategy naked for an explicit gated-vs-naked comparison.
* **Timeframe**: experiments now default to **5m** (the primary strategy timeframe), not 1h.
* `FAMILY_GATE` is the single source of truth for family → allowed regimes, shared by the
  standalone gate and the cross-family suites.

## Experiment store + background execution

* **Model** `StrategyExperiment` (`strategy_experiments`, migration `0008`) — one strategy +
  config run across a basket; **combined** headline columns (`trade_count`, `net_profit`,
  `profit_factor`, `expectancy_r`, `win_rate`, `max_drawdown_pct`) for comparison + the full
  `result` JSON (combined + per-symbol). `StrategyExperimentRepository`.
* **Executor** `dashboard/experiment_jobs.py::execute_strategy_experiment` — fetches klines for
  the basket, builds the strategy via the factory, runs `run_multi_symbol_backtest`, stores the
  combined metrics. The kline fetch is injectable (tests use synthetic data — no network).
* **Scheduler** `ExperimentScheduler` — runs jobs **off the request** through a **single serial
  worker** (a lazily-started daemon thread; inline in tests). Backtests are CPU-bound pure Python
  so the GIL serializes them regardless — one FIFO worker avoids thread thrash and lets a big
  batch sit genuinely `queued` so it can be cancelled before it starts. Status moves
  `queued → running → completed | failed`, or `queued → cancelled` (see below).
* **Cancellation** `POST /experiments/cancel` ("Stop pending" button) marks every still-`queued`
  experiment `cancelled`; a job already `running` is left to finish, so the status never
  overstates what stopped. The executor also re-checks and skips a row cancelled while queued.

The experiment portfolio caps are deliberately **loosened** (`_manager_for`: one position per
symbol, risk budget effectively uncapped) so a result reflects the strategy's combined *signal
quality*, not the risk budget. The per-trade risk engine still sizes each entry conservatively.
Realistic risk-constrained sizing is a separate, later concern.

## Dashboard (authenticated, background-triggered)

| Method & path | Purpose |
| --- | --- |
| `GET /strategies/families` | strategies grouped by family (to pick one) |
| `GET /experiments` | stored experiments + combined metrics (comparison table) |
| `POST /experiments/run?strategy=&symbols=&timeframe=&start=` | launch a background experiment |
| `POST /experiments/sweep?strategy=&param=&values=` | fan out one run per parameter value (within a family) |
| `POST /experiments/variants/screen?symbols=` | screen each variant individually (anti-exponential step 1) |
| `POST /experiments/suites/run?top=` | run the bounded cross-family suites |
| `POST /experiments/cancel` | cancel every still-queued experiment (running ones finish) |

The dashboard panel has a strategy dropdown + a symbols box + a **Run experiment** button; the
table auto-refreshes and lets you compare strategies/families/configs side by side by combined
net / PF / expectancy-R / win% / max-DD. A **progress panel** shows the last launched batch as a
segmented bar (completed / running / queued / failed / cancelled) with a live `done/total` count
and per-status chips in the table. Per the dashboard rule, the heavy backtest runs **off
the request** and the page only reads stored results. **Research/comparison only — a good result
does NOT enable a strategy for demo/live** (promotion stays gate-controlled).

## Roadmap (next slices)

1. **Config sweeps (done)** — `POST /experiments/run?config=<json>` runs one config; `POST
   /experiments/sweep?param=&values=` fans out one background run per value (≤20). The dashboard
   has a config box + a sweep box; the comparison table shows each run's `config` + metrics, so
   you compare configs within a family side by side.
2. **Strategy combinations across families (done)** — `strategies/combination.py::
   RegimeRoutedStrategy` holds one member per family and the **regime detector picks which member
   applies** per bar (detected-regime → strategy → executor); no-trade regimes stay flat.
   `build_default_combination` (trend/range/breakout, gated to each member's contract regimes) is
   registered in the factory as `regime_router_default`, so it runs as a normal experiment across
   the basket and compares against single strategies. Uses the memoryless base detector (the
   backtest runner only evaluates flat bars, so a stateful detector would go stale).
3. **Validation gates on the combined base (done)** — `backtest/multi_symbol.py::
   run_multi_symbol_oos` splits each symbol chronologically (default 30% out-of-sample), runs
   full / in-sample / out-of-sample combined backtests, and applies the conservative **Gate A**
   criteria (`backtest/gate_a.py`) to the **combined out-of-sample** metrics. Every experiment now
   stores the OOS verdict (`oos_passed` + OOS net/PF/expectancy-R/maxDD/trades, migration `0009`),
   and the dashboard shows an **OOS gate** PASS/FAIL column. A pass is research evidence for a
   human review of promotion — never an automatic enablement.

## Strategy variants & suites (`strategies/suites.py`)

To *investigate* strategies systematically, each family has a curated list of **variants** —
named parameter sets (a proposal to test), grounded in the measured finding that OHLCV direction
for a taker dies on the ~17 bps cost wall and on overtrading: beyond a baseline, each family gets
a **higher reward/risk** and/or **more selective** variant.

| family | variants |
| --- | --- |
| trend | `trend_base`, `trend_high_rr` (target_rr 2.5), `trend_selective` (higher expected-move + cost buffer), `trend_fast` (swing_lookback 10), `ma_trend` (MA pullback, reward_rr 2.5) |
| range | `range_base`, `range_high_rr` (min_rr 1.5), `range_selective` |
| breakout | `breakout_base`, `breakout_high_rr` (target_rr 3.0), `breakout_wide` (breakout_window 30), `breakout_selective` |

A **suite** is one variant from each family wired into a `RegimeRoutedStrategy` (the regime
detector routes to the eligible member per bar). `enumerate_suites()` is the **cartesian
product** — every combination — so each can be backtested on the combined, OOS-gated base and
compared. The experiment executor builds a suite via `build_experiment_strategy` when
`strategy_name == "suite"` and stores it under `family = "suite"`, so suites compare alongside
single strategies (with the OOS gate column).

### Anti-exponential: screen-then-combine

The catalog can grow freely, but the cartesian product would explode (`5×3×4 = 60` today,
`10×10×10 = 1000` later). The fix is to **never combine bad variants**:

1. **Screen** each variant on its own — `POST /experiments/variants/screen` ("Screen variants"
   button) fans out one single-strategy combined-OOS backtest per variant. This is **linear** in
   the catalog. Each screen run is tagged with its `variant` (DB column, migration `0010`) so its
   result maps back.
2. **Select** the survivors — `select_viable_variants(results, per_family=top)` keeps only the
   top-`top` variants per family by out-of-sample net profit (dropping any with zero OOS trades).
   `DashboardService.viable_variants` derives this from the latest completed screen per variant.
3. **Combine** only the survivors — `enumerate_suites(only=viable, max_per_family=top)` takes the
   product over the small viable set, so it is at most `top ** 3` regardless of catalog size.

`POST /experiments/suites/run?top=N` ("Run suites" button) runs this bounded set; `GET
/experiments/suites` shows the viable set + the suites that would run. Three independent bounds
protect the product: the `enabled=False` flag (manual exclusion), `max_per_family` (hard cap),
and the screened `viable` set (data-driven). The CLI mirror is
`scripts/run_suites.py --screen --top N` (fetches data once, screens, then runs the survivors).

Adding a variant is a one-line entry in `FAMILY_VARIANTS`. None of this enables anything for
demo/live — a suite is promoted only after a human reviews a passing combined out-of-sample gate.

## Validation gate (out-of-sample on the combined base)

The promotion question is asked on the **multi-symbol combined** number, not a single symbol.
`run_multi_symbol_oos` re-runs the deterministic combined backtest on the in-sample and
out-of-sample chronological segments and evaluates Gate A (≥30 OOS trades, positive OOS net +
expectancy-R, profit factor ≥ 1.1, drawdown ≤ 35%) against the combined OOS metrics. The
experiment row carries the OOS headline metrics + `oos_passed`; the full / in-sample / OOS
breakdown + the per-check gate reasons live in the `result` JSON.
