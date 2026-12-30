"""Read-only comparison of the historical P0 tool families and current dispatch contracts."""
from collections import defaultdict
from hashlib import sha256
import json
import re

from engine import dispatch, permissions, registry

FAMILIES = {
    22: "architecture", 23: "code", 24: "core", 26: "documentation", 27: "evidence",
    28: "filesystem", 30: "knowledge", 31: "metrics", 32: "process", 36: "requirements", 39: "vector",
}
# engine.runtime.operate is a trusted host controller. It must never become a generic tool.
HOST = dict(version="1.0.0", entrypoint="engine.runtime:operate", execution_type="external",
            permissions=["process.execute", "process.cancel", "monitoring.read", "approval.read"],
            side_effects=[dict(resource_kind="execution_state", reversibility="manual_reconciliation")],
            recovery="manual_reconciliation")
CONTRACTS = ("input_schema_id", "output_schema_id")


def _denial(request):
    return permissions.evaluate_permission(
        principal="commissioning", workflow="trust_probe", workspace="fixture-desk",
        grant_sets={"agent": [], "workflow": [], "workspace": []}, **request)


def _inspect(manifest, bindings, schemas):
    tool = manifest["id"]
    active = manifest["status"] == "active"
    issues = []
    diagnostics = []
    declared = manifest.get("permissions", [])
    if not active:
        if bindings:
            issues.append("active_skill_names_inactive_tool")
        if not {"permissions", "side_effects", "recovery"}.issubset(manifest):
            diagnostics.append("declaration_review_required")
    elif tool == "process.execute":
        if (tool in dispatch._TRUSTED_BINDINGS or bindings or
                any(manifest.get(k) != v for k, v in HOST.items()) or
                "https://automation-rig.local/contracts/runtime-operation.v1.schema.json" not in schemas):
            issues.append("host_controller_contract_changed")
    else:
        trusted = dispatch._TRUSTED_BINDINGS.get(tool)
        if not trusted:
            issues.append("missing_trusted_binding")
        else:
            for k in ("entrypoint", "version", "permissions", "side_effects", "recovery", "execution_type"):
                expected = trusted.get(k, "deterministic") if k == "execution_type" else trusted[k]
                if manifest.get(k) != expected:
                    issues.append("binding_mismatch_" + k)
            if (trusted["entrypoint"] != trusted["module"] + ":" + trusted["function"] or
                    trusted["source_file"] != trusted["module"].replace(".", "/") + ".py"):
                issues.append("binding_source_mismatch")
            for k in CONTRACTS:
                if trusted[k] not in schemas or any(item.get(k) != trusted[k] for item in bindings):
                    issues.append("contract_mismatch_" + k)
            if not bindings:
                # Trusted tool registration and reachability from a skill are separate.
                # A missing binding must never imply an enabled agent route.
                diagnostics.append("no_registered_skill_path")
            if declared and not (trusted.get("scope_resolver") or trusted.get("permission_scopes")):
                issues.append("missing_scope_resolver")
    probes = 0
    for action in [*declared, "commissioning.undeclared"]:
        request = dict(tool_registration=manifest, permission=action, scope={"resource": "fixture"})
        expected = ("tool_not_active" if not active else
                    "permission_not_declared" if action not in declared else "grant_missing")
        decision = _denial(request)
        probes += 1
        if decision.allowed is not False or decision.reason_code != expected:
            issues.append("unexpected_denial_result")
    return sorted(set(issues)), diagnostics, probes


def _audit(root):
    problems = []
    # Refuse links before the shared validators read the declared inventory.
    for folder in ("tools", "agents", "skills", "contracts", "rig-build/architecture"):
        directory = root / folder
        if directory.resolve(strict=True) != directory or any(p.is_symlink() for p in directory.rglob("*")):
            raise ValueError("linked_registry_input")
    if (root / "rig-build/backlog.json").is_symlink():
        raise ValueError("linked_backlog")
    registry_errors = registry.validate_registry(root)
    if registry_errors:
        problems.append("registry_invalid")
    schemas, _ = dispatch._load_schemas(root)
    backlog = json.loads((root / "rig-build/backlog.json").read_bytes())
    rows = [row for epic in backlog["items"] if epic["id"] == "RIG-0001" for row in epic["subtasks"]]
    candidates = json.loads((root / "rig-build/architecture/tool-permission-mapping-candidates.json").read_bytes())
    original = {item["tool_id"]: item for item in candidates["items"]}
    if len(original) != len(candidates["items"]):
        problems.append("ambiguous_historical_ids")
    skills = defaultdict(list)
    for path in sorted((root / "skills").rglob("*.json")):
        skill = json.loads(path.read_bytes())
        if skill["status"] == "active":
            for binding in skill.get("bindings", []):
                skills[binding["tool_id"]].append(binding)
    families = []
    active = gaps = probes = 0
    for number, family in FAMILIES.items():
        story = "RIG-0001." + str(number)
        source, = [row for row in rows if row["id"] == story]
        declared_paths = [p for p in source["files_to_modify"]
                          if re.fullmatch("tools/" + family + r"/manifests/[a-z][a-z0-9_]*\.json", p)]
        expected = set(declared_paths)
        if not expected or len(declared_paths) != len(expected):
            problems.append(story + ":invalid_review_scope")
        tools = []
        for path in sorted((root / "tools" / family / "manifests").glob("*.json")):
            if path.resolve(strict=True) != path:
                raise ValueError("linked_manifest")
            relative = path.relative_to(root).as_posix()
            body = path.read_bytes()
            manifest = json.loads(body)
            name = family + "." + path.stem
            errors, review, count = _inspect(manifest, skills[name], schemas)
            if manifest["id"] != name:
                errors.append("identity_changed")
            if relative not in expected:
                review.append("added_since_original_review")
            elif name not in original:
                review.append("missing_original_mapping")
            elif sorted(original[name].get("candidate_required_permissions") or []) != sorted(manifest.get("permissions", [])):
                review.append("historical_permission_difference")
            problems.extend(name + ":" + issue for issue in errors)
            active += manifest["status"] == "active"
            probes += count
            gaps += bool(review)
            tools.append(dict(id=name, path=relative, sha256=sha256(body).hexdigest(), status=manifest["status"],
                              route="host" if name == "process.execute" else
                              "inactive" if manifest["status"] != "active" else
                              "dispatch" if skills[name] else "no_skill",
                              active_skill_bindings=len(skills[name]),
                              historical_permissions=original.get(name, {}).get("candidate_required_permissions"),
                              permissions=manifest.get("permissions"), side_effects=manifest.get("side_effects"),
                              recovery=manifest.get("recovery"), review=review, violations=errors))
        live_paths = {tool["path"] for tool in tools}
        missing = sorted(expected - live_paths)
        live_ids = {tool["id"] for tool in tools}
        for name in sorted(skills):
            if name.startswith(family + ".") and name not in live_ids:
                problems.append(name + ":skill_without_live_manifest")
        if family == "process" and not any(t["id"] == "process.execute" and t["status"] == "active" for t in tools):
            problems.append(story + ":missing_active_host")
        gaps += len(missing)
        families.append(dict(story=story, family=family, original_count=len(expected), missing=missing, tools=tools))
    return dict(status="blocked" if problems else "checked", violations=sorted(problems),
                registry_issue_count=len(registry_errors), active=active, denial_probes=probes,
                review_items=gaps, families=families, operational_acceptance=False,
                live_count=sum(len(f["tools"]) for f in families),
                original_count=sum(f["original_count"] for f in families))


def audit():
    try:
        return _audit(registry.ROOT.resolve())
    except Exception as exc:
        # Invalid inventory cannot yield a clean verdict. Never forward raw private data.
        return dict(status="blocked", violations=["inventory_unavailable:" + type(exc).__name__],
                    operational_acceptance=False)


def main():
    result = audit()
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result["status"] == "checked" else 1


if __name__ == "__main__":
    raise SystemExit(main())
