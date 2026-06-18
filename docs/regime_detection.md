# Regime Detection — measurement, the stable detector, and lag

> Status: **measured + redesigned**. The base detector was never validated for
> *predictiveness*; we built a measurement harness, found it jitters and that its directional
> labels carry no taker edge (its volatility labels do), and added a hysteresis layer.

## The base detector (`features/regime.py`)

`RegimeDetector` is a deterministic, rule-based classifier over a trailing window: SMA(5)/SMA(20)
trend, ATR(14), EMA(20) slope, realized vol, range ratios, volume z-score → one of `trend_up`,
`trend_down`, `range`, `volatility_expansion/compression`, several `*_no_trade` regimes. It is
**memoryless** (each bar is labelled independently) — which is the root of its jitter.

## Measurement harness (`analytics/regime_eval.py`, `scripts/run_regime_eval.py`)

`evaluate_regimes` measures, per regime, what the label says about the *future*: distribution,
mean/median **dwell time**, the bar-to-bar **flip rate** (jitter), and **conditional forward
return & realized vol** over the next *k* bars. Headline `signals` answer: does `trend_up`
precede higher forward return than `trend_down`? does `volatility_expansion` precede higher vol
than `compression`? Using future bars here is correct — we are *evaluating* predictiveness.

**Measured on ETH 1h, 30,335 bars** (`run_regime_eval.py --symbol ETHUSDT --timeframe 1h`):

* **23.5% flip rate**; `range`/vol labels flip every 1–2 bars (unusable as-is).
* **Directional regimes carry no exploitable edge:** `trend_up` fwd +4.9 bps, `trend_down`
  fwd **+2.1 bps (positive!)**, `range` has the **highest** fwd return (+6.7 bps). ETH drifted
  up over the window, so every regime is positive — the trend labels do not predict direction.
  The `trend_up − trend_down` spread is +2.8 bps, tiny vs the ~17 bps cost wall.
* **The volatility axis *is* predictive:** forward vol cleanly ordered (high_vol_chop > trends >
  range > compression; expansion > compression).

**Implication:** do not build a directional strategy on the trend labels. The **volatility axis**
is the trustworthy signal — use it for sizing / gating / vol-targeting.

## Stable detector (`features/regime_stable.py`)

`StableRegimeDetector` wraps the base with **confirmation hysteresis**: a new regime is adopted
only after it is seen `confirm_bars` consecutive times, so one-bar flips are ignored. It is a
drop-in (`.regime`, `.config`) and also exposes a first-class `VolatilityState`
(compression/normal/expansion/high). The base detector is **untouched** (its tests/uses intact).

Re-measured (ETH 1h, `--stable --confirm-bars 3`): **flip rate 23.5% → 7.6%** (a 3× jitter
reduction); dwell times rise (range 1–2 → 7 bars, compression 1 → 6, trends 9–10 → 15).

## Lag (`measure_transition_lag`, `run_regime_eval.py --lag`)

It is a **confirmation** detector, not early-warning. By design it adds **+`confirm_bars` bars of
latency** (3h on the 1h chart) on top of the base detector's own SMA/ATR lag — so it does **not**
catch the exact start of a trend.

But the confirmation is **not too late**, and there is a real finding here. On ETH 1h, confirm 3:

* **+3 bars** design latency; **68% noise suppression** (2,298 of 7,138 raw transitions survive).
* **post-confirmation forward return: `trend_up` +6.6 bps, `trend_down` −13.3 bps** (12 bars) —
  the **correct signs**, and larger than the unconditional in-regime returns (`trend_down` was
  wrong-signed +2.1 bps unconditionally, but −13.3 bps at the confirmed onset).

**Key insight:** the regime **transition / onset** carries more directional information than the
steady state. The play, if any, is to trade the *confirmed onset*, not the average in-regime bar.
**Caveat:** still small vs the ~17 bps cost wall (the short side is most promising), one symbol /
one period — a **promising signal, not a validated edge**. It must pass the multi-symbol combined
base + walk-forward / OOS (see `docs/strategy_experiments.md`) before it is believed.
