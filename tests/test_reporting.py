from copy import deepcopy
import json
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from engine.reporting import canonical_report_json, render_all_execution_reports, render_execution_report


def _record():
    return {
        "schema_version": 1,
        "execution_id": str(uuid4()),
        "idempotency_key": "internal-key-with-secret-like-material",
        "task": {"task_id": "RIG-0004.12", "workflow_id": "improve_rig", "prompt": "PRIVATE PROMPT", "api_key": "sk-secret"},
        "registry_versions": {"workflow": "1.0.0", "tool": "2.0.0"},
        "status": "completed",
        "current_step": None,
        "steps": [{"step_id": "step.safe", "status": "completed", "idempotent": True, "checkpoint": {"stdout": "PRIVATE CHECKPOINT", "token": "sk-checkpoint"}}],
        "created_at": "2026-12-09T00:00:00+00:00",
        "updated_at": "2026-12-09T00:01:00+00:00",
    }


def test_all_modes_validate_and_share_identity_but_are_distinct():
    record = _record()
    reports = render_all_execution_reports(record)
    schema = json.loads(__import__("pathlib").Path("contracts/execution-report.v1.schema.json").read_text())
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    assert set(reports) == {"executive", "operational", "technical", "audit"}
    for mode, report in reports.items():
        validator.validate(report)
        assert report["mode"] == mode
        assert report["execution_id"] == record["execution_id"]
        assert report["status"] == record["status"]
    assert len({canonical_report_json(report) for report in reports.values()}) == 4


def test_sensitive_and_free_text_source_fields_are_never_rendered():
    record = _record()
    reports = render_all_execution_reports(record)
    rendered = json.dumps(reports)
    for secret in ("PRIVATE PROMPT", "sk-secret", "PRIVATE CHECKPOINT", "sk-checkpoint", record["idempotency_key"]):
        assert secret not in rendered
    assert all(report["integrity"]["idempotency_key_sha256"] for report in reports.values())


def test_missing_task_details_and_metrics_are_explicitly_unavailable():
    record = _record()
    record["task"] = {}
    report = render_execution_report(record, "executive")
    assert report["task_id"] is None
    assert report["workflow_id"] is None
    assert report["metrics"] == {"input_tokens": None, "output_tokens": None, "cost_usd": None, "duration_seconds": None}


def test_render_is_deterministic_and_does_not_mutate_record():
    record = _record()
    before = deepcopy(record)
    one = render_execution_report(record, "audit")
    two = render_execution_report(record, "audit")
    assert canonical_report_json(one) == canonical_report_json(two)
    assert record == before


@pytest.mark.parametrize("mode", ["public", "", None])
def test_unknown_mode_is_rejected(mode):
    with pytest.raises(ValueError, match="report_mode_invalid"):
        render_execution_report(_record(), mode)


def test_invalid_execution_record_is_rejected():
    record = _record()
    record["status"] = "success-ish"
    with pytest.raises(ValueError, match="execution_record_invalid"):
        render_execution_report(record, "technical")
