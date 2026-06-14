# Strategy Contract (Opus) — Phase 4

> **Claude Opus implementation.** Status: **interface + one baseline strategy
> implemented (Phase 4).** Strategies **propose**; they never size risk, place
> orders, or contact an exchange.

## Interface

`crypto_trading_bot.strategies.base`:

```python
class Strategy(ABC):
    name: str
    version: str                                      # strategy version (recorded on trades)
    def params(self) -> dict[str, str]: ...           # tunable params (config-version + sensitivity)
    @property
    def warmup(self) -> int: ...                      # candles needed before signals
    def evaluate(self, history: Sequence[Kline]) -> Signal: ...
```

`version` and `params()` feed the deterministic **config version** recorded on every
backtest trade/result (`backtest/versioning.py`), so results are attributable to an
exact configuration and tested configs can be tracked (overfitting hygiene).

- `history` is ordered oldest→newest and ends at the **current closed candle**.
- `evaluate` must be **deterministic** (same history ⇒ same `Signal`) and must not
  look ahead.
- A `Signal` is a proposal: `type` (`long` / `short` / `flat`), absolute
  `stop_loss` and `take_profit` for entries, and a `rationale`.

```python
@dataclass(frozen=True)
class Signal:
    type: SignalType            # long | short | flat
    stop_loss: Decimal | None
    take_profit: Decimal | None
    rationale: str
```

The strategy proposes; the backtest engine (and, later, the deterministic risk
engine which has **final authority**) decides sizing and execution. Strategies do
**not** size positions or place orders. The `RejectReason` catalogue in
`domain.enums` remains the shared rejection vocabulary for later phases.

## Baseline strategy

`MovingAverageTrendPullback` (`strategies/baseline.py`) — a **baseline for system
validation only**, deliberately simple and easy to inspect:

- **Trend filter:** fast SMA vs slow SMA (uptrend if fast > slow).
- **Pullback entry (long):** in an uptrend, enter long when the latest close dips
  to/under the fast SMA. Short is the mirror image (optional via `allow_short`).
- **Stop/target:** fixed fractional stop (`stop_pct`) and a target at `reward_rr` ×
  the stop distance.

> This baseline is **not tuned for profitability** and **positive backtest results
> do not imply a live edge.** It exists to exercise the backtest framework.

## Execution semantics in the backtester

- A signal computed on the close of bar *i* is executed at the **open of bar i+1**
  (no lookahead).
- Only one position at a time; no pyramiding, averaging, or reversal.
- Exits are by stop, target, optional time limit, or end-of-data.
- **Intrabar ambiguity:** if a candle touches both the stop and the target, the
  order is unknown, so the engine assumes the **stop filled first** (worst case)
  and flags the trade `ambiguous`. There is **no** target-first assumption. See
  [`data_model.md`](data_model.md) and [`architecture.md`](architecture.md).

## Cost & measurement assumptions (Phase 10)

- **Costs are explicit and configurable** (`ConservativeCostModel.from_bps`): maker
  fee, taker fee, spread (bps), slippage (bps), and an optional **funding** estimate
  (bps per 8h). All adjustments are **adverse** (never favorable).
- **Net P&L** = gross − fees − spread − slippage − **funding**. Expectancy and
  reports are computed **after** these estimated costs.
- **Funding** is conservatively pro-rated over holding time and modeled as a cost
  regardless of direction (direction is unknown in a backtest); default 0 until set.
- **R multiple** = `net_pnl / initial_risk_at_stop` — **never** from gross P&L or
  arbitrary notional. If risk-at-stop is invalid, R is reported as **unavailable**
  (`null`) and excluded from average-R.
- **Exit reasons** include `stop_loss`, `take_profit`, `time_exit`, `signal_exit`,
  `end_of_data` (and `order_not_filled`/`order_timeout`, reserved for limit/timeout
  fill models — **planned**). Conservative stop-first ambiguity = `stop_loss` +
  `ambiguous=True`.
- **Validation foundations:** chronological in-sample/out-of-sample split and
  expanding walk-forward (never shuffled); a parameter-sensitivity grid (a
  diagnostic, **not** an optimizer); breakdowns by side/strategy/version/session.
  `by_regime` is populated as of Phase 11 (regime tagged at the decision bar).

> **OHLCV limitations** remain: realistic 1m fills need spread/bid-ask/trades/order-
> book data beyond OHLCV. Positive backtests do **not** prove live profitability, and
> a strategy is never enabled for demo/live by default.

## Market regimes (Phase 11)

The rule-based `RegimeDetector` (`features/regime.py`) classifies market state from
OHLCV only and **classifies/explains — it never places orders or overrides the risk
engine**. It is deterministic and **no-look-ahead**: a classification uses only the
candle slice passed to it, so appending future candles never changes a past label.
Empty / sub-`min_bars` history fails safe to a non-tradeable `no_trade`
(`insufficient_data`).

| Regime | Tradeable | Meaning |
| --- | --- | --- |
| `trend_up` / `trend_down` | yes | SMA-fast vs SMA-slow separation beyond `trend_threshold` |
| `range` | yes | directionless (`|trend|` small) with bounded realized vol |
| `volatility_expansion` | yes | current bar range ≫ recent average (`expansion_ratio`) |
| `volatility_compression` | yes | very low ATR% or narrowing range |
| `high_volatility_chop_no_trade` | no | high vol + weak direction + large wicks |
| `low_liquidity_no_trade` | no | recent mean volume at/below the floor |
| `abnormal_market_no_trade` | no | extreme one-bar gap (worst case) |
| `no_trade` | no | warmup / insufficient data / no confident classification |

`MarketRegime.is_tradeable` expresses the gate. A `RegimeSnapshot` carries the regime,
`is_tradeable`, `reason_codes`, and the full analytical `features` dict (returns,
realized vol, ATR/ATR%, range ratio, trend strength, EMA slope, body/wick ratio, volume
z-score, recent mean volume). Features are floats (analytical, not money); thresholds
are explicit, round, documented defaults — **not** tuned on any sample.

> **Planned regime inputs (not yet implemented):** spread bps, VWAP distance, funding
> proximity, and order-book/liquidity depth. Liquidity currently uses a volume floor
> only. Regime detection labels records; a regime-gated **strategy router** is Phase 12.

## Out of scope (Phase 4 / Phase 10)

No risk engine (beyond minimal sizing assumptions inside the backtester), no
paper/shadow/demo/live trading, no Bybit private API, no order placement, no
machine learning, and no additional strategies. Mainnet remains disabled.
