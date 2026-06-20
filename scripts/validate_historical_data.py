"""Validate historical 1m CSV data and emit a HistoricalDataQualityReport (P2A).

Reads local per-symbol 1m CSVs (no live exchange calls), validates each, and writes a JSON quality
report with per-symbol metrics + aggregate. Symbols are discovered from the input directory if
``--symbols`` is not given.

    uv run python scripts/validate_historical_data.py \
        --input data/historical --start 2024-01-01 --end 2024-03-01 \
        --output data/historical_quality_report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from crypto_trading_bot.data.historical_csv import aggregate_quality, load_directory


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _discover_symbols(directory: Path) -> list[str]:
    found: set[str] = set()
    for path in sorted(directory.glob("*.csv")):
        stem = path.stem
        for suffix in ("_1m", "-1m"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        found.add(stem.upper())
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate historical 1m CSVs (offline).")
    p.add_argument("--input", required=True, help="directory of per-symbol 1m CSVs")
    p.add_argument("--symbols", default=None, help="comma-separated symbols (default: discover)")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--output", default="data/historical_quality_report.json")
    args = p.parse_args(argv)

    directory = Path(args.input)
    if not directory.is_dir():
        print(f"input directory not found: {directory}", file=sys.stderr)
        return 2
    symbols = (
        [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.symbols
        else _discover_symbols(directory)
    )
    start, end = _parse_dt(args.start), _parse_dt(args.end)
    results = load_directory(directory, symbols, start=start, end=end)
    report = aggregate_quality(
        {s: r.quality for s, r in results.items()}, start=start, end=end
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2))
    print(
        f"validated {report['total_symbols_found']} symbols: {report['eligible_symbols']} "
        f"eligible, {report['rejected_symbols']} rejected -> {out_path}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
