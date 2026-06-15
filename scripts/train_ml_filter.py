"""Offline research: build candidates → split → train → evaluate the ML filter (Phase 16).

**Offline only.** This script never runs during paper/demo/live and never promotes a
model. It builds a candidate dataset from a rule-based strategy over historical candles,
splits it chronologically (60/20/20), trains a deterministic logistic-regression model on
the train split, and prints an evaluation report (train/validation/test + breakdowns).

A positive backtest/validation here does **not** prove edge or authorize demo/live — the
model stays a `candidate` (backtest only) until manual, gated promotion.
"""

from __future__ import annotations

import argparse
import json
import sys

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.backtest.sources import load_klines_from_json
from crypto_trading_bot.ml.dataset import build_candidates as _build
from crypto_trading_bot.ml.dataset import candidate_features, dataset_hash
from crypto_trading_bot.ml.evaluation import evaluate_model
from crypto_trading_bot.ml.model import BaselineHeuristicModel, LogisticRegressionModel
from crypto_trading_bot.ml.split import chronological_split
from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
from crypto_trading_bot.strategies.volatility_breakout import VolatilityExpansionBreakoutStrategy


def _make_strategy(name: str) -> Strategy:
    if name == "vol_breakout":
        return VolatilityExpansionBreakoutStrategy()
    return RegimeTrendContinuationStrategy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline ML trade-quality filter research.")
    parser.add_argument("--fixture-file", required=True, help="JSON candle fixture")
    parser.add_argument(
        "--strategy", choices=["trend_continuation", "vol_breakout"], default="trend_continuation"
    )
    parser.add_argument("--model", choices=["logistic", "baseline"], default="logistic")
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--max-holding-bars", type=int, default=12)
    args = parser.parse_args(argv)

    try:
        candles = load_klines_from_json(args.fixture_file)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"Could not load fixture {args.fixture_file!r}: {exc}", file=sys.stderr)
        return 2

    candidates = _build(
        _make_strategy(args.strategy),
        candles,
        cost_model=ConservativeCostModel(),
        config=BacktestConfig(max_holding_bars=args.max_holding_bars),
    )
    if len(candidates) < 5:
        print(
            f"Only {len(candidates)} candidate(s) — not enough to split/train. "
            "Provide more data.",
            file=sys.stderr,
        )
        return 1

    split = chronological_split(candidates)
    if args.model == "baseline":
        model = BaselineHeuristicModel()
    else:
        x = [candidate_features(c) for c in split.train]
        y = [c.label for c in split.train]
        model = LogisticRegressionModel().fit(x, y)

    report = evaluate_model(model, split, threshold=args.threshold).to_dict()
    report["dataset_version"] = dataset_hash(candidates)
    report["candidate_count"] = len(candidates)
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    print(
        "\nNOTE: offline research only. The model stays a 'candidate' (backtest only); "
        "out-of-sample results here do NOT prove edge or authorize demo/live.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
