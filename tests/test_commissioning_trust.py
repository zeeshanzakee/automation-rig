"""A review must never activate a manifest or enter a tool implementation."""
import json
import pytest
from engine import commissioning_trust as trust, dispatch, permissions, registry

pytestmark = pytest.mark.unit


def manifest(name):
    family, tool = name.split(".")
    return json.loads((registry.ROOT / "tools" / family / "manifests" / (tool + ".json")).read_bytes())


def test_linked_historical_scope_and_no_effects(monkeypatch):
    monkeypatch.setattr(dispatch, "dispatch_tool", lambda *a, **kw: pytest.fail("audit dispatched"))
    output = trust.audit()
    assert output["status"] == "checked", output["violations"]
    assert output["operational_acceptance"] is False
    assert len(output["families"]) == 11
    assert sum(f["original_count"] for f in output["families"]) == 67
    tools = [row for family in output["families"] for row in family["tools"]]
    assert output["active"] == sum(row["status"] == "active" for row in tools)
    assert output["denial_probes"] == sum(len(row["permissions"] or []) + 1 for row in tools)
    assert [row["id"] for row in tools if row["route"] == "host"] == ["process.execute"]
    assert all(len(row["sha256"]) == 64 and row["path"].startswith("tools/") for row in tools)
    assert any("added_since_original_review" in row["review"] for row in tools)
    assert all("declaration_review_required" not in row["review"] for row in tools)


def test_missing_grants_through_dispatch(monkeypatch):
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *a: pytest.fail("tool execution"))
    outcome = dispatch.dispatch_tool(dict(tool_id="architecture.inventory", version="1.0.0",
                                          payload=dict(workspace_id="fixture-desk", decision_id=None)),
                                     permission_check=trust._denial, authorization_only=True)
    assert outcome["status"] == "denied"
    seen = outcome["evidence"]["permission_decisions"]
    assert [r["permission"] for r in seen] == ["architecture.read", "filesystem.read"]
    assert all(r["decision"] == "deny" and r["reason_code"] == "grant_missing" for r in seen)


def test_binding_contract_and_empty_grant_drift(monkeypatch):
    m = manifest("architecture.inventory")
    binding = dispatch._TRUSTED_BINDINGS[m["id"]]
    contracts = {k: binding[k] for k in trust.CONTRACTS}
    assert not trust._inspect(m, [contracts], set(contracts.values()))[0]
    issues, _, _ = trust._inspect(dict(m, permissions=[]), [contracts], set())
    assert "binding_mismatch_permissions" in issues and "contract_mismatch_output_schema_id" in issues
    monkeypatch.setattr(trust, "_denial", lambda request: permissions.PermissionDecision(True, "allowed"))
    assert "unexpected_denial_result" in trust._inspect(m, [contracts], set(contracts.values()))[0]
    monkeypatch.delitem(dispatch._TRUSTED_BINDINGS, m["id"])
    assert "missing_trusted_binding" in trust._inspect(m, [], {})[0]


def test_host_cannot_become_generic_and_planned_cannot_be_named(monkeypatch):
    monkeypatch.setitem(dispatch._TRUSTED_BINDINGS, "process.execute", {})
    assert "host_controller_contract_changed" in trust._inspect(manifest("process.execute"), [], {})[0]
    assert "active_skill_names_inactive_tool" in trust._inspect(manifest("vector.embed"), [{}], {})[0]


def test_missing_files_block_without_leaking_data(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(registry, "ROOT", tmp_path)
    assert trust.main() == 1
    output = capsys.readouterr().out
    assert str(tmp_path) not in output
    assert json.loads(output)["status"] == "blocked"


def test_historical_gap_and_live_failure_are_separate(monkeypatch):
    from pathlib import Path
    old_read = Path.read_bytes

    def history(path):
        raw = old_read(path)
        if path == registry.ROOT / "rig-build/backlog.json":
            data = json.loads(raw)
            source, = [t for e in data["items"] for t in e["subtasks"] if t["id"] == "RIG-0001.39"]
            source["files_to_modify"].append("tools/vector/manifests/retired.json")
            return json.dumps(data).encode()
        return raw

    monkeypatch.setattr(Path, "read_bytes", history)
    monkeypatch.delitem(dispatch._TRUSTED_BINDINGS, "architecture.inventory")
    result = trust.audit()
    assert result["status"] == "blocked"
    assert "architecture.inventory:missing_trusted_binding" in result["violations"]
    assert "tools/vector/manifests/retired.json" in result["families"][-1]["missing"]
