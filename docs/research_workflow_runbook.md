# Research Workflow Runbook — Real Dashboard-Controlled Historical Run

This runbook describes how to execute a real **50-symbol Bybit USDT-perpetual historical research
run** end-to-end from the dashboard, producing **Gate A** (pre-ML data & candidate evidence). It is
the operational companion to the in-app guidance.

> Research-only. This workflow **never** trades, never starts demo/mainnet, and never makes a live
> exchange call. ML training, demo, and mainnet remain locked.

---

## 1. What this workflow does

- Validates local historical 1m CSVs and date coverage.
- Selects exactly 50 eligible symbols by liquidity and continuity.
- Builds 5m/15m/1h/4h resampled data and checks warmup quality.
- Generates candidate signals + independently-labeled outcomes from historical data.
- Runs the dataset evidence gate, threshold diagnostics, and the ML-readiness gate.
- Computes and persists **Gate A** — proof the dataset is usable enough to *attempt* ML later.

## 2. What this workflow does NOT do

- It does **not** train ML, register models, or unlock ML training.
- It does **not** place orders, run paper/shadow/demo/mainnet, or call the exchange.
- It does **not** optimize strategies, thresholds, or risk.
- It does **not** auto-promote any step or stage.

## 3. Required local folder structure

```
data/
  historical/              # input: your 1m CSVs go here
    BTCUSDT_1m.csv
    ETHUSDT_1m.csv
    ...
  research_runs/           # output: per-run artifacts (git-ignored, created automatically)
    <run_id>/
      historical_quality_report.json
      universe_50.json
      timeframe_quality_report.json
      candidate_events.csv
      candidate_dataset_report.json
      ml_readiness_report.json
      gate_a_report.json
      jobs/<job_id>/job_result.json
```

## 4. Historical CSV filename formats

One file per symbol, any of:

```
<SYMBOL>_1m.csv
<SYMBOL>-1m.csv
<SYMBOL>.csv
```

## 5. Required CSV columns

```
timestamp, open, high, low, close, volume
```

Optional (improves liquidity ranking): `quote_volume`, `turnover` (`turnover` maps to quote volume).
`timestamp` may be epoch-ms, epoch-seconds, or an ISO-8601 datetime.

## 6. Recommended date range

- **Recommended minimum for a real run: 60 days.**
- **Hard ML-readiness minimum: 30 days** (Gate A requires `date_range_days >= 30`).
- More history and full 50-symbol coverage produce stronger evidence.

## 7. How to start the dashboard

```
uv run uvicorn crypto_trading_bot.dashboard.app:create_app --factory --port 8503
```

Log in with the dashboard password and open the **Research Workflow** page.

## 8. How to start the worker

Long steps (candidate generation) run as background jobs and need a worker:

```
uv run python scripts/run_research_worker.py --interval 2
```

## 9. How to start the reaper

The reaper demotes abandoned (stale-heartbeat) jobs so a dead worker never blocks a run:

```
uv run python scripts/reap_research_jobs.py --stale-after-seconds 300
```

Or run **worker + reaper together** with the supervisor (recommended):

```
uv run python scripts/run_research_ops.py
```

## 10. Exact dashboard sequence

1. Check the **Operational Readiness** panel — fix any `FAIL`; review `WARN`.
2. **Discover** historical files; review counts and timestamps.
3. **Coverage** for your `start`/`end` — confirm `can_build_universe_50` and `date_range_days`.
4. Choose mode **`historical_csv`** (fixes path to `data/historical`, universe to 50); set dates.
5. **Preflight** — all checks green.
6. **Create workflow**.
7. Run **Data Validation** → **Universe Selection** → **Multi-Timeframe Build**.
8. Optional: **Dry Run Candidate Generation** to estimate the workload (watch for `large`/`very_large`).
9. Run **Candidate Generation** (long — monitor progress; a worker must be active).
10. Run **Dataset Evidence Gate** → **Threshold Diagnostics** → **ML Readiness Gate**.
11. Inspect **`gate_a_report.json`** and the gate summary.

The dashboard always shows **one recommended next action** — follow it.

## 11. Meaning of each gate

- **Dataset Evidence Gate** — candidates exist, are labeled, and pass the leakage check.
- **Threshold Diagnostics** — score-bucket distributions (diagnostic only; thresholds are never tuned on this).
- **ML Readiness Gate** — whether the dataset is large/clean enough that ML *could* be attempted.
- **Gate A (Data & Candidate Evidence)** — the pre-ML gate. Passes only if: historical quality
  passed, eligible symbols ≥ 50, universe == 50, range ≥ 30 days, total candidates ≥ 3000,
  executed selected ≥ 300, labeled ≥ 300, no label leakage, timeframe quality passed.

## 12. What to do if a step fails

- Read the dashboard's recommended next action — it names the artifact to inspect.
- `DATA_VALIDATION` failed → inspect `historical_quality_report.json`; fix/replace CSV files.
- `UNIVERSE_SELECTION` failed → not enough eligible symbols; add more/longer history.
- `CANDIDATE_GENERATION` failed → inspect `candidate_dataset_report.json` and job error.
- Fix the cause, then **Rerun** the step (downstream steps become STALE and must be re-run).

## 13. What to do if a job becomes stale

A job stuck `RUNNING`/`CANCEL_REQUESTED` with an expired heartbeat is marked **STALE** by the
reaper (its step becomes STALE — never PASSED). Ensure a worker/supervisor is running, then
**Rerun** the affected step. Run the reaper manually with the **Reap stale jobs** button if needed.

## 14. What artifacts to inspect

| Artifact | Tells you |
| --- | --- |
| `historical_quality_report.json` | eligible vs rejected symbols, gaps, invalid rows |
| `universe_50.json` | the selected 50-symbol universe |
| `timeframe_quality_report.json` | warmup sufficiency, missing higher-TF buckets |
| `candidate_dataset_report.json` | candidate counts, labels, score buckets, embedded Gate A |
| `ml_readiness_report.json` | `ml_ready` and `ml_blockers` |
| `gate_a_report.json` | Gate A verdict + the evidence it judged |

Use the dashboard preview (path-safe, bounded) — it shows the key fields without raw JSON.

## 15. When ML remains locked

`ML_TRAINING` stays disabled while **either**:

- `gate_a_passed == false`, **or**
- `ml_ready == false`.

It is also blocked if the ML-readiness gate has not passed.

## 16. When ML may be unlocked later

In a **later phase**, once `gate_a_passed == true` **and** `ml_ready == true`, ML training can be
unlocked under its own validation gates. This runbook/phase does **not** unlock or run ML training.

## 17. Why demo/mainnet remain locked

Demo and mainnet are downstream promotion gates (Gates C–D) that require passing ML, backtest, and
paper gates first, plus explicit configuration and manual approval (CLAUDE.md §2). They are out of
scope for research evidence generation and stay locked here by design.
