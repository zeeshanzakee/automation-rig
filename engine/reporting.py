"""Deterministic, allowlisted projections of persisted execution records."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker


_ROOT = Path(__file__).resolve().parents[1]
_EXECUTION_SCHEMA = json.loads((_ROOT / "contracts/execution.v1.schema.json").read_text())
_REPORT_SCHEMA = json.loads((_ROOT / "contracts/execution-report.v1.schema.json").read_text())
Draft202012Validator.check_schema(_EXECUTION_SCHEMA)
Draft202012Validator.check_schema(_REPORT_SCHEMA)
_EXECUTION_VALIDATOR = Draft202012Validator(_EXECUTION_SCHEMA, format_checker=FormatChecker())
_REPORT_VALIDATOR = Draft202012Validator(_REPORT_SCHEMA, format_checker=FormatChecker())
_MODES = {"executive", "operational", "technical", "audit"}


def _validate(validator: Draft202012Validator, record: Mapping[str, Any], label: str) -> None:
    errors = sorted(validator.iter_errors(record), key=lambda error: list(map(str, error.path)))
    if errors:
        raise ValueError(f"{label}_invalid: {errors[0].message}")


def render_execution_report(record: Mapping[str, Any], mode: str) -> dict[str, Any]:
    """Render one of four deterministic reports without exposing free text.

    The common schema intentionally excludes task contents and step checkpoints.
    Additional source fields (including provider usage) are not trusted unless
    they become part of the canonical execution contract.
    """
    if mode not in _MODES:
        raise ValueError("report_mode_invalid")
    if not isinstance(record, Mapping):
        raise ValueError("execution_record_invalid: expected object")
    _validate(_EXECUTION_VALIDATOR, record, "execution_record")

    task = record["task"]
    steps = [
        {"step_id": step["step_id"], "status": step["status"], "idempotent": step["idempotent"]}
        for step in record["steps"]
    ]
    report: dict[str, Any] = {
        "schema_version": 1,
        "mode": mode,
        "execution_id": record["execution_id"],
        "status": record["status"],
        "created_at": record["created_at"],
        "updated_at": record["updated_at"],
        "task_id": task.get("task_id") if isinstance(task.get("task_id"), str) else None,
        "workflow_id": task.get("workflow_id") if isinstance(task.get("workflow_id"), str) else None,
        "current_step": record["current_step"],
        "steps": steps,
        "registry_versions": dict(sorted(record["registry_versions"].items())),
        "metrics": {"input_tokens": None, "output_tokens": None, "cost_usd": None, "duration_seconds": None},
        "integrity": {"idempotency_key_sha256": hashlib.sha256(record["idempotency_key"].encode("utf-8")).hexdigest()},
        "sections": [],
    }

    # Distinct section labels preserve one shared field set while tailoring each audience.
    report["sections"] = {
        "executive": ["status", "task_id", "workflow_id", "steps"],
        "operational": ["status", "current_step", "steps"],
        "technical": ["status", "registry_versions", "metrics"],
        "audit": ["status", "created_at", "updated_at", "integrity"],
    }[mode]

    _validate(_REPORT_VALIDATOR, report, "execution_report")
    return report


def render_all_execution_reports(record: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Render all supported modes from the same validated record."""
    return {mode: render_execution_report(record, mode) for mode in ("executive", "operational", "technical", "audit")}


def canonical_report_json(report: Mapping[str, Any]) -> str:
    """Serialize a report in stable canonical JSON form."""
    _validate(_REPORT_VALIDATOR, report, "execution_report")
    return json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
