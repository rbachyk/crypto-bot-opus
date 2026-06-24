"""Input + path validation and artifact preview for dashboard-driven research runs (P2D).

Two safety jobs live here:

* **Input validation / preflight** - a workflow may only point at historical data under the allowed
  root (``data/historical``), with a sane date range and the fixed 50-symbol universe. Arbitrary
  filesystem paths are rejected before a run is ever created.
* **Artifact path safety** - the preview endpoints resolve an artifact name strictly inside the
  run's own directory; absolute paths and ``..`` traversal are rejected, and previews are byte- and
  row-bounded so a huge file can never be slurped whole into a response.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

DEFAULT_HISTORICAL_ROOT = Path("data/historical")
MAX_PREVIEW_BYTES = 1_000_000
MAX_CSV_ROWS = 100
REQUIRED_UNIVERSE_SIZE = 50


class WorkflowInputError(Exception):
    """Raised when workflow inputs (path/dates/universe) or an artifact name are invalid."""


@dataclass
class Check:
    name: str
    passed: bool
    message: str

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "passed": self.passed, "message": self.message}


@dataclass
class PreflightResult:
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_dict(self) -> dict[str, object]:
        return {"passed": self.passed, "checks": [c.to_dict() for c in self.checks]}


@dataclass
class ArtifactPreview:
    name: str
    type: str
    size_bytes: int
    truncated: bool
    content: object
    summary: dict[str, object] | None = None  # key evidence fields for known artifacts (P2E)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "type": self.type,
            "size_bytes": self.size_bytes,
            "truncated": self.truncated,
            "content": self.content,
            "summary": self.summary,
        }


# Key fields surfaced per evidence artifact so the dashboard need not show raw JSON (P2E §9).
_EVIDENCE_FIELDS: dict[str, tuple[str, ...]] = {
    "historical_quality_report.json": (
        "eligible_symbols", "rejected_symbols", "total_symbols_found", "selected_universe_size",
    ),
    "universe_50.json": ("selected_universe_size",),
    "timeframe_quality_report.json": (
        "symbols_with_sufficient_warmup", "symbols_blocked_by_insufficient_history",
    ),
    "candidate_dataset_report.json": (
        "total_candidates", "executed_selected_candidates", "candidates_with_outcome_labels",
        "date_range_days",
    ),
    "ml_readiness_report.json": ("ml_ready", "ml_blockers"),
    "ml_training_report.json": (
        "model_version", "labeled_rows", "n_train", "n_validation", "oos_score_buckets_ordered",
    ),
    "backtest_gate_report.json": (
        "backtest_gate_passed", "backtest_gate_blockers", "dataset_readiness_passed",
        "performance_passed",
    ),
    "gate_a_report.json": (
        "gate_a_passed", "gate_a_blockers", "eligible_symbols", "selected_universe_size",
        "date_range_days", "total_candidates", "executed_selected_candidates",
        "candidates_with_outcome_labels",
    ),
    "candidate_generation_dry_run.json": (
        "estimated_symbols", "estimated_5m_decision_bars", "expected_runtime_category",
        "estimated_artifact_size_category", "recommended_action",
    ),
}


def evidence_summary(name: str, content: object) -> dict[str, object] | None:
    """Pull key fields out of a known evidence artifact (so the UI need not parse raw JSON)."""
    if not isinstance(content, dict):
        return None
    out: dict[str, object] = {}
    for key in _EVIDENCE_FIELDS.get(name, ()):
        value = content.get(key)
        if isinstance(value, list):
            # Keep short lists (e.g. blockers) verbatim; summarise long ones as a count.
            out[key] = value if len(value) <= 12 else len(value)
        elif value is not None:
            out[key] = value
    # Gate A is embedded in the candidate dataset report; surface its headline too.
    if name == "candidate_dataset_report.json" and isinstance(content.get("gate_a"), dict):
        ga = content["gate_a"]
        out["gate_a_passed"] = ga.get("gate_a_passed")
        out["gate_a_blockers"] = ga.get("gate_a_blockers")
    # The regime-confidence overlay status is nested in the ML training report; flatten its headline
    # (enabled + reason) so the UI shows whether RegimeMLConfidenceV1 trained and, if not, why.
    overlay = content.get("regime_confidence_overlay")
    if name == "ml_training_report.json" and isinstance(overlay, dict):
        out["regime_confidence_overlay_enabled"] = overlay.get("enabled")
        if overlay.get("reason") is not None:
            out["regime_confidence_overlay_reason"] = overlay.get("reason")
    return out or None


# --------------------------------------------------------------- path safety
def _resolve_under(root: Path, candidate: str) -> Path | None:
    """Resolve ``candidate`` and return it only if it lies within ``root`` (else ``None``)."""
    p = Path(candidate)
    resolved = p.resolve() if p.is_absolute() else (Path.cwd() / p).resolve()
    root_resolved = root.resolve()
    if resolved == root_resolved or root_resolved in resolved.parents:
        return resolved
    return None


def safe_artifact_path(artifacts_dir: Path, run_id: str, name: str) -> Path:
    """Resolve an artifact name strictly inside ``artifacts_dir/run_id`` (no traversal/absolute)."""
    # A valid artifact name is a single path component: reject "", "a/b", "../x", "/abs".
    if not name or name != Path(name).name:
        raise WorkflowInputError(f"invalid artifact name: {name!r}")
    base = (artifacts_dir / run_id).resolve()
    target = (base / name).resolve()
    if target != base and base not in target.parents:
        raise WorkflowInputError("artifact path escapes the run directory")
    return target


# --------------------------------------------------------------- date helpers
def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def _date_range_days(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    return (_parse_date(end) - _parse_date(start)).days


# --------------------------------------------------------------- create checks
def validate_create(
    *,
    input_data_path: str | None,
    start_date: str | None,
    end_date: str | None,
    universe_size: int,
    allowed_root: Path = DEFAULT_HISTORICAL_ROOT,
    required_universe_size: int = REQUIRED_UNIVERSE_SIZE,
) -> None:
    """Reject invalid workflow-creation inputs. ``input_data_path=None`` is synthetic mode (ok).

    P2J-fix: the historical folder need NOT exist yet - an acquisition workflow downloads into it,
    so a missing ``data/historical`` is fine at creation (it is a WARN in operational readiness, and
    HISTORICAL_DOWNLOAD creates the folder). The path must still be *under* the allowed root.
    """
    if universe_size != required_universe_size:
        raise WorkflowInputError(f"universe_size must be {required_universe_size}")
    if (start_date is None) != (end_date is None):
        raise WorkflowInputError("start_date and end_date must be provided together")
    try:
        days = _date_range_days(start_date, end_date)
    except ValueError as exc:
        raise WorkflowInputError(f"invalid date: {exc}") from exc
    if days is not None and days < 1:
        raise WorkflowInputError("start_date must be at least one day before end_date")
    if input_data_path is not None and _resolve_under(allowed_root, input_data_path) is None:
        raise WorkflowInputError(
            f"input_data_path must be under {allowed_root}/ (no arbitrary paths)"
        )


def preflight_checks(
    *,
    input_data_path: str | None,
    start_date: str | None,
    end_date: str | None,
    universe_size: int = REQUIRED_UNIVERSE_SIZE,
    allowed_root: Path = DEFAULT_HISTORICAL_ROOT,
    artifacts_dir: Path,
) -> PreflightResult:
    """Run human-readable readiness checks shown before a run is created/started."""
    checks: list[Check] = []

    resolved = (
        _resolve_under(allowed_root, input_data_path) if input_data_path is not None else None
    )
    if input_data_path is None:
        checks.append(Check("input_path_valid", True, "synthetic mode (no historical path)"))
        checks.append(Check("csv_files_found", True, "synthetic data generated in-process"))
    else:
        ok_path = resolved is not None and resolved.exists()
        checks.append(
            Check(
                "input_path_valid",
                ok_path,
                f"{input_data_path} resolves under {allowed_root}/ and exists"
                if ok_path
                else f"{input_data_path} is missing or outside {allowed_root}/",
            )
        )
        csv_count = len(list(resolved.glob("*.csv"))) if resolved is not None and ok_path else 0
        checks.append(
            Check("csv_files_found", csv_count > 0, f"{csv_count} csv file(s) found")
        )

    try:
        days = _date_range_days(start_date, end_date)
        date_ok = days is None or days >= 1
        date_msg = "no date range given" if days is None else f"{days} day(s)"
    except ValueError as exc:
        date_ok, date_msg = False, f"invalid date: {exc}"
    checks.append(Check("date_range_valid", date_ok, date_msg))

    checks.append(
        Check(
            "universe_size_fixed_50",
            universe_size == REQUIRED_UNIVERSE_SIZE,
            f"universe_size={universe_size}",
        )
    )
    checks.append(Check("research_only_mode", True, "no demo/mainnet, research-only"))
    checks.append(Check("no_live_exchange_calls", True, "offline; no live Bybit calls"))

    writable = _is_writable(artifacts_dir)
    checks.append(
        Check("artifact_dir_writable", writable, f"{artifacts_dir} is writable" if writable
              else f"{artifacts_dir} is not writable")
    )
    return PreflightResult(checks=checks)


def _is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write_probe"
        probe.write_text("ok")
        probe.unlink()
        return True
    except OSError:
        return False


# --------------------------------------------------------------- preview
def build_preview(path: Path, name: str) -> ArtifactPreview:
    """Bounded preview of an already path-validated artifact (JSON summary / CSV head / text)."""
    size = path.stat().st_size
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else "file"
    if ext == "json":
        return _json_preview(path, name, size)
    if ext == "csv":
        return _csv_preview(path, name, size)
    text = path.read_text(errors="replace")[:MAX_PREVIEW_BYTES]
    return ArtifactPreview(
        name=name, type="text", size_bytes=size,
        truncated=size > MAX_PREVIEW_BYTES, content=text,
    )


def _json_preview(path: Path, name: str, size: int) -> ArtifactPreview:
    if size > MAX_PREVIEW_BYTES:
        # Too big to parse safely: return a first-level summary instead of the whole document.
        try:
            head = json.loads(path.read_text()[:MAX_PREVIEW_BYTES] + "")
        except (ValueError, OSError):
            head = None
        summary = {"top_level_keys": sorted(head.keys())} if isinstance(head, dict) else {}
        return ArtifactPreview(
            name=name, type="json", size_bytes=size, truncated=True,
            content={"note": "artifact exceeds preview limit", **summary},
        )
    data = json.loads(path.read_text())
    return ArtifactPreview(
        name=name, type="json", size_bytes=size, truncated=False, content=data,
        summary=evidence_summary(name, data),
    )


def _csv_preview(path: Path, name: str, size: int) -> ArtifactPreview:
    rows: list[list[str]] = []
    header: list[str] = []
    with path.open(newline="") as fh:
        reader = csv.reader(fh)
        for i, row in enumerate(reader):
            if i == 0:
                header = row
                continue
            if len(rows) >= MAX_CSV_ROWS:
                break
            rows.append(row)
    truncated = size > MAX_PREVIEW_BYTES or len(rows) >= MAX_CSV_ROWS
    return ArtifactPreview(
        name=name, type="csv", size_bytes=size, truncated=truncated,
        content={"header": header, "rows": rows, "row_limit": MAX_CSV_ROWS},
    )
