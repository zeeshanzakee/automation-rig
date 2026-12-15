import json
from pathlib import Path

from jsonschema import Draft202012Validator

from engine.registry import ROOT, validate_registry
from tools.schema.validate import run

CONTRACTS = ROOT / "contracts"
SCHEMA_ID = "https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"
VALID_DATA = {"resource_kind": "filesystem", "reversibility": "reversible"}


def _assert_output_contract(result):
    output_schema = json.loads((CONTRACTS / "tool-schema-validate-output.v1.schema.json").read_text())
    assert list(Draft202012Validator(output_schema).iter_errors(result)) == []


def test_known_schema_with_valid_data_returns_valid_result():
    result = run({"schema_id": SCHEMA_ID, "data": VALID_DATA}, {})

    assert result == {"valid": True, "issues": [], "error": None}
    _assert_output_contract(result)


def test_invalid_data_returns_sorted_structured_issues():
    result = run({
        "schema_id": SCHEMA_ID,
        "data": {"resource_kind": "filesystem", "reversibility": "unknown"},
    }, {})

    assert result["valid"] is False
    assert result["error"] is None
    assert result["issues"]
    assert result["issues"] == sorted(result["issues"], key=lambda issue: (issue["path"], issue["keyword"], issue["message"]))
    assert result["issues"][0]["path"] == "reversibility"
    _assert_output_contract(result)


def test_unknown_schema_returns_error():
    result = run({"schema_id": "https://example.invalid/unregistered", "data": VALID_DATA}, {})

    assert result["valid"] is False
    assert result["error"]["code"] == "unknown_schema"
    _assert_output_contract(result)


def test_arbitrary_schema_path_is_rejected():
    result = run({"schema_id": SCHEMA_ID, "data": VALID_DATA, "schema_path": "/etc/passwd"}, {})

    assert result["valid"] is False
    assert result["error"]["code"] == "invalid_input"
    _assert_output_contract(result)


def test_schema_validation_binding_is_active_and_registered():
    manifest = json.loads((ROOT / "tools/schema/manifests/validate.json").read_text())

    assert manifest["id"] == "schema.validate"
    assert manifest["status"] == "active"
    assert manifest["entrypoint"] == "tools.schema.validate:run"
    assert manifest["side_effects"] == []
    assert validate_registry(ROOT) == []
