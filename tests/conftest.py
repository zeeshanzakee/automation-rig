"""Synthetic test-only permissions and interpreter fixtures.

Never consume or publish an operator's inventory. The role label in the schema
is a fixture value, not an actual human approval. All inventories are temporary.
"""
import json
from pathlib import Path
import sys
import pytest
from engine.registry import ROOT
from engine.grants import load_grant_store


@pytest.fixture
def grant_data():
    definitions = [
        ("adam-request-schema-read", "intake", "adam.intake", "filesystem.read", {"resource": "filesystem", "path": str(ROOT / "contracts/request.v1.schema.json")}),
        ("adam-contract-catalogue-read", "intake", "adam.intake", "filesystem.read", {"resource": "filesystem", "path": str(ROOT / "contracts")}),
        ("adam-workspace-read", "intake", "adam.intake", "workspace.read", {"resource": "workspace", "workspace_id": "rig-build"}),
        ("adam-workspace-discovery", "intake", "adam.intake", "filesystem.discover", {"resource": "filesystem", "path": str(ROOT)}),
        ("david-adam-backlog-read", "delivery", "david.plan_next", "backlog.read", {"resource": "backlog", "workspace_id": "rig-build"}),
        ("david-adam-milestone-plan", "delivery", "david.plan_next", "delivery.plan", {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"}),
        ("david-self-plan", "delivery", "david.plan_self_development", "delivery.plan", {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"}),
        ("david-self-backlog-read", "delivery", "david.plan_self_development", "backlog.read", {"resource": "backlog", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"}),
        ("david-assure-milestone-plan", "delivery", "david.plan_next", "delivery.plan", {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ASSURE"}),
    ]
    return {"version": "1.0.0", "authorization": {"authorizing_party": "human_operator", "authorized_on": "2026-12-08", "authorization_record": "Synthetic schema fixture only, not operational authority", "purpose": "Exercise exact scoped read-only matching in tests", "exclusions": ["all operational use", "writes", "provider calls", "promotion"]},
            "grants": [{"grant_id": identifier, "principal": principal, "workflow": workflow, "workspace": "rig-build", "permission": permission, "effect": "allow", "scope": scope, "provenance": "Synthetic human operator authorization test fixture only", "validity": {"not_before": "2026-12-08T00:00:00Z", "expires_at": "2027-01-08T23:59:59Z"}} for identifier, principal, workflow, permission, scope in definitions]}


@pytest.fixture
def fixture_store(tmp_path, grant_data):
    path = tmp_path / "synthetic-inventory.json"
    path.write_text(json.dumps(grant_data))
    path.chmod(0o600)
    return load_grant_store(ROOT, inventory_path=path)


@pytest.fixture
def live_fixture_store(tmp_path, grant_data):
    # For behavior tests that use a live clock, not expiry-boundary tests.
    for grant in grant_data["grants"]:
        grant["validity"] = {"expires_at": "2099-01-01T00:00:00Z"}
    path = tmp_path / "synthetic-inventory.json"
    path.write_text(json.dumps(grant_data))
    path.chmod(0o600)
    return load_grant_store(ROOT, inventory_path=path)
