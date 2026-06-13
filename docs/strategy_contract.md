# Strategy Contract (Opus) — Phase 4

> **Claude Opus implementation.** Status: **interface + one baseline strategy
> implemented (Phase 4).** Strategies **propose**; they never size risk, place
> orders, or contact an exchange.

## Interface

`crypto_trading_bot.strategies.base`:

```python
class Strategy(ABC):
    name: str
    @property
    def warmup(self) -> int: ...                      # candles needed before signals
    def evaluate(self, history: Sequence[Kline]) -> Signal: ...
```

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
  and flags the trade `ambiguous`. See [`data_model.md`](data_model.md) and
  [`architecture.md`](architecture.md).

## Out of scope (Phase 4)

No risk engine (beyond minimal sizing assumptions inside the backtester), no
paper/shadow/demo/live trading, no Bybit private API, no order placement, no
machine learning, and no additional strategies. Mainnet remains disabled.
