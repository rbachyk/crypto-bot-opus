# A/B/C Comparison: Opus vs Codex vs Claude

> **This is the Claude Opus implementation.** It is one of three independent
> implementations of the same product specification.

| Implementation | Repo folder | Instance id | Order prefix | API | Dashboard |
| --- | --- | --- | --- | --- | --- |
| **Opus** (this) | `crypto-trading-bot-opus` | `opus` | `CBOT_OPUS` | `8003` | `8503` |
| Codex | `crypto-trading-bot-codex` | `codex` | `CBOT_CODEX` | (its own) | (its own) |
| Claude | `crypto-trading-bot-claude` | `claude` | `CBOT_CLAUDE` | (its own) | (its own) |

The goal is a clean A/B/C comparison of three implementations of the same spec.

## Hard isolation requirements

Each implementation **must not share** any of:

- Bybit API keys / accounts
- database / credentials
- dashboard or API port
- logs
- Docker volumes
- risk state

Every operational record carries `bot_instance_id`. The Opus bot only manages
orders whose client-order-ID begins with `CBOT_OPUS` and **rejects** foreign
prefixes (`CBOT_CODEX`, `CBOT_CLAUDE`) — see `src/crypto_trading_bot/safety/
ownership.py` and `tests/test_instance_isolation.py`.

## Clean comparison rules

- **Clean A/B/C testing requires separate Bybit demo accounts or subaccounts** —
  one per implementation.
- **Same-account, same-symbol execution is unsafe for clean comparison.** The
  implementations would interfere (shared position/margin/funding, ambiguous fills,
  and one bot reacting to another's orders), invalidating results — and risking
  one implementation acting on another's positions.
- **Mainnet multi-agent comparison is not allowed by default.** Comparison work
  happens in safe modes / Bybit demo.
- Compare on identical data windows and identical symbols-per-account, using the
  shared metric definitions (net profit, expectancy, expectancy in R, profit
  factor, planned vs realized RR, max drawdown, equity curve) so results are
  apples-to-apples. The metrics/analytics module is **(planned)**.

## What is comparable today

Only Phase 0/1 exists, so there are no trading results yet. At this stage the
comparison surface is limited to architecture, safety posture, and configuration
defaults. Performance comparison begins once the backtester (Phase 4) and
paper/shadow modes (Phase 6) land.
