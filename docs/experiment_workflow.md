# Experiment Workflow (how to backtest, step by step)

A practical guide to the **Experiments** page — how to run backtests, what every button does, and
how to read the results. Open it any time you forget the flow.

> Experiments are **research only**. A good result here **never** enables a strategy for
> demo/live — promotion always stays gate-controlled (see `docs/validation_gates.md`).

---

## What an experiment is

One experiment = one strategy (or a cross-family *suite*) backtested across a **basket** of
symbols on the **multi-symbol combined base**, then split 70/30 in-sample/out-of-sample with the
conservative **Gate A** verdict applied to the *combined out-of-sample* metrics. Everything runs
**off the request** as a background job, one at a time, through a single serial worker.

Each run records: combined `trades / net / PF / expectancy-R / win% / max-DD`, the **OOS gate**
(PASS/FAIL), the timeframe, and the **regime detector** used (provenance).

---

## The controls on the form

| Control | What it does |
| --- | --- |
| **Strategy** dropdown | which strategy to run (or `suite` via the Suites row) |
| **Symbols** | the basket, comma-separated (default `BTCUSDT,ETHUSDT,SOLUSDT`) |
| **TF** | the **timeframe** to backtest on (`1m / 5m / 15m / 1h / 4h`; default **5m**) |
| **Regime** | the **regime-detector approach** that gates the strategy (see below) |
| **Capital $** | the **backtest starting equity** (default **100000**) — see note below |
| **config JSON** | optional strategy overrides, e.g. `{"reward_rr":"3"}` |

### Backtest capital vs. the $100 live-safety figure

Backtests default to **$100,000** of starting capital, **not** the `$100` real-money assumption.
That $100 figure is a *production safety* constraint; using it for a *measurement* backtest is
misleading, because at $100 the exchange minimum order size forces each position far above the
intended per-trade risk fraction. A few losers then blow most of the account, the total-drawdown
limit trips, and every subsequent entry is rejected — the run looks like it "stalls" and the result
reflects min-order-size distortion rather than the strategy's real edge. A large backtest equity
makes the minimum order size negligible, so sizing reflects the configured risk %. Set **Capital $**
per run if you want a different figure; real-money/demo trading still uses the conservative `$100`
setting.

### Regime gating (important)

A standalone strategy is **regime-gated by default**: it only trades in the regimes its family is
designed for (trend strategies in `trend_up`/`trend_down`, etc.). This is the honest way to test —
a naked strategy graded across all regimes fails by design. The **Regime** dropdown picks how the
regime is detected:

- `base` / `sensitive` / `strict` — the moving-average detector at three trend sensitivities.
- `adx` — ADX/DMI (directional movement), a non-MA second opinion.
- `choppiness` — Choppiness Index + Donchian channel, another non-MA approach.

Put `{"_detector":"none"}` in config to run a strategy **naked** (un-gated) for a comparison.

---

## The three ways to run

1. **Run experiment** — one strategy + config across the basket. Quick single test.
2. **Run sweep** — the same strategy fanned out over many values of **one parameter**
   (e.g. `reward_rr = 1.5, 2, 2.5, 3`). Tune one knob within a family.
3. **Screen variants → Run suites** — the recommended hunt:
   - **Screen variants** backtests each variant on its own (linear in the catalog), regime-gated.
   - **Run suites** then combines only the **top-N per family** (by out-of-sample net) into
     cross-family regime-routed suites — so the search never explodes (anti-exponential).

Tip: pick the **TF** and **Regime** first; they apply to whichever launcher you click.

---

## Worker controls

| Button | What it does |
| --- | --- |
| **Pause worker** | stops *new* backtests from starting; the in-flight one finishes. **Durable** — survives a redeploy, so the queue resumes exactly where you left it. Click **Resume** to continue. |
| **Stop all** | marks every **queued and running** job `cancelled`; a running backtest aborts at its next checkpoint (within ~a second). |
| **Clear all** | **deletes** every experiment row and empties the queue (a running one aborts). Irreversible — asks to confirm. |

### Reading the progress panel

- A bar split by status: **completed** (green) / **running** (amber, fills to the live %) /
  **queued** (grey) / **failed** (red) / **cancelled** (purple).
- Header shows `N/total finished · X% overall`, and per-run lines like `▶ trend_base: 47%`.
- The table's **OOS gate** column is the verdict: `PASS` = a validated out-of-sample edge (rare —
  that's the signal we hunt); `FAIL` just means "ran fine, no proven edge".

---

## Redeploy behaviour (so a restart never surprises you)

On a restart/redeploy, any in-flight or queued jobs are **re-queued but left paused** — a redeploy
**never auto-starts** a batch. You'll see `⏸ Paused / N held`; click **Resume** when ready.
Backtests aren't checkpointed, so a job that was mid-run **re-runs from 0** (deterministic, same
result); everything queued behind it is preserved.

To clear a stuck/unwanted batch entirely: **Clear all** (or **Stop all** to keep the rows but
cancel them).

---

## A typical session

1. Pick **TF = 5m**, **Regime = base** (or try `adx`).
2. Click **Screen variants** → wait for the screen to finish (watch the progress bar).
3. Click **Run suites** (top/family = 2) → the bounded survivor suites run through the OOS gate.
4. Sort the table by **OOS net** and read the **OOS gate** column.
5. Re-run under a different **Regime** approach to see if the edge is detector-robust.
6. Nothing promotes automatically — a PASS is evidence for a human review, not a green light.
