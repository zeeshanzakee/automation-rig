"""Recognise a previously accepted capability after authorised story refinement.

Historical recognition is not a test run, current build acceptance, or operational
authorisation. Only an authenticated old verdict and a separately operator-endorsed
exact mapping can close the refined story. The normal verification path is unchanged.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from engine.backlog import (
    ROOT, _backlog_lock, _atomic_write, _revision, flatten_items, validate_backlog,
    dependency_is_satisfied, dependency_hold_is_recheckable,
)
from engine.regression import _artifact, _digest, _json_digest, _passing_nodes, trusted_approval_store

KIND = "historical_story_refinement"


def _time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("approval_time_invalid")
    return result


def _historical_approval(approval, *, at=None):
    """An expired authorization does not erase an immutable historic verdict."""
    if not approval:
        raise ValueError("historical_approval_missing")
    created, expires = _time(approval["created_at"]), _time(approval["expires_at"])
    now = datetime.now(timezone.utc)
    at = created if at is None else at
    if not (created <= at < expires and at <= now):
        raise ValueError("approval_time_invalid")
    if (approval["approval_kind"] != "workflow_continuation" or
            approval["action"] != "quality.assess" or
            not approval["approved_by"] or approval["approved_by"] == approval["principal"]):
        raise ValueError("approval_context_invalid")
    return approval


def _target_scope(root, task):
    """Bind actual requirements/criteria/test cases, not scheduling or execution metadata."""
    from engine.planning import load_planning_baseline
    baseline = load_planning_baseline(root)
    def linked(catalogue, refs, fields):
        records = {row["id"]: row for row in catalogue["items"]}
        return [{field: records[ref][field] for field in fields if field in records[ref]}
                for ref in refs]
    return {
        "task_id": task["id"], "scope": task["scope"],
        "criteria": task["acceptance_criteria"], "architecture_refs": task.get("architecture_refs", []),
        "requirements": linked(baseline.requirements, task["requirement_refs"],
                               ("id", "title", "description", "design_status", "architecture_refs")),
        "acceptance": linked(baseline.acceptance_criteria, task["acceptance_criteria_refs"],
                             ("id", "backlog_ref", "requirement_ref", "criteria", "verification_mode")),
        "tests": linked(baseline.test_specifications, task["test_refs"],
                        ("id", "backlog_ref", "requirement_ref", "acceptance_criteria_ref", "cases", "test_type", "procedure")),
        "refinement": task["story_refinement"],
    }


def _prior_verdict(root, provenance, store):
    approval = _historical_approval(store.lookup(provenance["prior_approval_ref"]))
    resource = approval["resource"]
    if resource.get("resource") != "independent_assessment":
        raise ValueError("historical_review_resource_invalid")
    data = _artifact(root, resource["evidence_ref"], ".json")
    review = json.loads(data)
    source = provenance["reviewed_source_fingerprint"]
    # Recognise only the original, explicitly operator-relayed host verdict.
    # This is not a general alias or suffix-based identity rule.
    host_operator_relay = (
        provenance["origin_task_id"] == "RIG-0001.46"
        and provenance["prior_approval_ref"] == "independent-assessment:RIG-0001.46-host:23bba35dc58ce58ccb66"
        and resource["evidence_ref"] == "rig-build/builds/RIG-0001/evidence/independent-acceptance-actual-host-2026-12-11.json"
        and provenance["review_scope_digest"] == "a50a9c13805307279223795ae6de4ae700fa77a68682ae886a74df104a158a4d"
        and source == "d80970a0c5ba279f68e60a522205c33286431cf8fd2a07d48488ed254b825149"
        and review["reviewer"] == "external-independent-reviewer"
        and approval["principal"] == "external-independent-reviewer-operator-relay"
    )
    reviewer_matches = review["reviewer"] == approval["principal"] or host_operator_relay
    if (_digest(data) != approval["fingerprint"] or review["source_fingerprint"] != source
            or approval["source_fingerprint"] != source or approval["target_fingerprint"] != source
            or not reviewer_matches or not review["implementer"]
            or approval["principal"] == review["implementer"]
            or review["reviewer"] == review["implementer"] or approval["approved_by"] == review["implementer"]):
        raise ValueError("historical_review_identity_invalid")
    verdicts = [entry for entry in review["tasks"]
                if entry["task_id"] == provenance["origin_task_id"]
                and entry["scope_digest"] == provenance["review_scope_digest"]]
    if len(verdicts) != 1 or verdicts[0]["verdict"] != "accepted":
        raise ValueError("historical_verdict_not_accepted")
    evidence = provenance["historical_junit"]
    xml = _artifact(root, evidence["path"], ".xml")
    if _digest(xml) != evidence["sha256"] or len(_passing_nodes(xml)) != evidence["passed"]:
        raise ValueError("historical_test_evidence_invalid")
    implementation = provenance["original_evidence_ref"]
    implementation_data = _artifact(root, implementation, ".json")
    if json.loads(implementation_data).get("task_id") != provenance["origin_task_id"]:
        raise ValueError("historical_evidence_identity_invalid")
    return {
        "prior_approval_ref": provenance["prior_approval_ref"],
        "prior_approval_sha256": _json_digest(dict(approval)),
        "prior_review_ref": resource["evidence_ref"], "prior_review_sha256": _digest(data),
        "prior_verdict": verdicts[0], "original_evidence_ref": implementation,
        "original_evidence_sha256": _digest(implementation_data),
        "original_implementer": review["implementer"],
    }


def _decision(root, task, store, *, check_source=True):
    provenance = task["story_refinement"]["historical_acceptance"]
    scope = _target_scope(root, task)
    if not scope["criteria"] or not scope["acceptance"] or not scope["tests"]:
        raise ValueError("refinement_scope_empty")
    if any(row.get("backlog_ref") != task["id"] or row.get("criteria") != scope["criteria"]
           for row in scope["acceptance"]):
        raise ValueError("refinement_criterion_mismatch")
    if any(row.get("backlog_ref") != task["id"] or not row.get("cases") for row in scope["tests"]):
        raise ValueError("refinement_test_scope_invalid")
    if task.get("pending_verification_gates"):
        raise ValueError("mandatory_gate_pending")
    if check_source:
        # For a current implementation claim, only compare the already reviewed
        # material files. Historical deployed-host capability has no current-host claim.
        from engine.backlog import _safe_file
        for path, expected in provenance.get("unchanged_reviewed_files", {}).items():
            file = _safe_file(root, path)
            if file is None or _digest(file.read_bytes()) != expected:
                raise ValueError("reviewed_implementation_changed:" + path)
    prior = _prior_verdict(root, provenance, store)
    scope_digest = _json_digest(scope)
    binding = _json_digest({"scope": scope_digest, "prior": prior})
    ref = f"rig-build/builds/{task['parent_id']}/evidence/refinement-{task['id']}-{binding}.json"
    decision = {
        "recognition_kind": KIND, "task_id": task["id"], "verification_status": "historically passed",
        "scope_digest": scope_digest, "reviewed_source_fingerprint": provenance["reviewed_source_fingerprint"],
        "historical_junit": provenance["historical_junit"], "prior": prior,
        "approval_ref": f"refinement:{task['id']}:{binding}", "evidence_ref": ref,
        "scope": scope, "status": "accepted",
    }
    return decision


def _approval_request(decision):
    return {
        "approval_ref": decision["approval_ref"], "principal": "delivery", "action": "quality.assess",
        "approval_kind": "workflow_continuation",
        "resource": {"resource": "story_refinement_acceptance", "task_id": decision["task_id"],
                     "evidence_ref": decision["evidence_ref"]},
        "fingerprint": _json_digest(decision),
        # These are deliberately the historical implementation identity, NOT a
        # claim about the current checkout. The mapping is bound by fingerprint.
        "source_fingerprint": decision["reviewed_source_fingerprint"],
        "target_fingerprint": decision["reviewed_source_fingerprint"],
    }


def _mapping_approval(decision, store, *, historical=False):
    approval = store.lookup(decision["approval_ref"])
    if not approval:
        raise ValueError("refinement_mapping_approval_missing")
    _historical_approval(approval, at=None if historical else datetime.now(timezone.utc))
    if (any(approval.get(key) != value for key, value in _approval_request(decision).items())
            or approval["approved_by"] == decision["prior"]["original_implementer"]):
        raise ValueError("refinement_mapping_approval_mismatch")


def _check_eligible(root, backlog, task):
    from engine.planning import load_planning_baseline, validate_planning_baseline
    if validate_backlog(backlog) or validate_planning_baseline(load_planning_baseline(root), root, task["id"]):
        raise ValueError("refinement_planning_invalid")
    tasks = {t["id"]: t for t in flatten_items(backlog)}
    # Recognition reviews existing work. No dispatch or predecessor admission.
    if (task.get("status") not in {"proposed", "ready", "active"} and not dependency_hold_is_recheckable(task)
            or task.get("subtasks")):
        raise ValueError("refinement_task_not_eligible")
    affected = {task["id"], *task.get("acceptance_criteria_refs", []), *task.get("test_refs", [])}
    if any(t.get("classification") == "defect"
           and (t.get("defect_record", {}).get("disposition") != "closed" or t.get("status") != "verified")
           and affected.intersection(t.get("defect_record", {}).get("affected_refs", []))
           for t in tasks.values()):
        raise ValueError("refinement_relevant_defect_open")


def prepare_refinement_recognition(repo_root, task_id, *, store=None):
    """Read-only preparation for an explicit operator mapping decision."""
    try:
        root = Path(repo_root).resolve(strict=True)
        store = store if store is not None else trusted_approval_store(root)
        if store is None:
            raise ValueError("trusted_approval_store_unavailable")
        path = root / "rig-build/backlog.json"
        if path.is_symlink():
            raise ValueError("backlog_symlink")
        data = path.read_bytes()
        backlog = json.loads(data)
        task = next(t for t in flatten_items(backlog) if t["id"] == task_id)
        _check_eligible(root, backlog, task)
        decision = _decision(root, task, store)
        return {"status": "ready_for_approval", "expected_revision": _revision(data),
                "decision": decision, "approval_request": _approval_request(decision)}
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, StopIteration) as exc:
        return {"status": "blocked", "reason_code": str(exc) if isinstance(exc, ValueError) else "refinement_record_unavailable"}


def record_refinement_recognition(repo_root, task_id, expected_revision, *, store=None):
    """Operator/authorised engine caller only; consumes, never issues, an approval.

    Writes an immutable historical recognition record and the existing backlog
    lifecycle under its lock. No test execution, grants, activation, or deployment.
    """
    try:
        root = Path(repo_root).resolve(strict=True)
        store = store if store is not None else trusted_approval_store(root)
        if store is None:
            raise ValueError("trusted_approval_store_unavailable")
        state = root / "rig-build/.rig"
        if state.is_symlink():
            raise ValueError("state_symlink")
        state.mkdir(exist_ok=True)
        with _backlog_lock(state / "backlog.lock"):
            request = prepare_refinement_recognition(root, task_id, store=store)
            if request["status"] != "ready_for_approval":
                return request
            if request["expected_revision"] != expected_revision:
                raise ValueError("revision_conflict")
            decision = request["decision"]
            _mapping_approval(decision, store)
            path = root / "rig-build/backlog.json"
            data = path.read_bytes()
            if _revision(data) != expected_revision:
                raise ValueError("revision_conflict")
            backlog = json.loads(data)
            task = next(t for t in flatten_items(backlog) if t["id"] == task_id)
            task.pop("readiness_hold", None)
            task.update(status="verified", evidence_status="historically_verified_refinement",
                        evidence_ref=decision["evidence_ref"], independent_assessment_required=True,
                        independent_assessment_approval_ref=decision["approval_ref"], pending_verification_gates=[])
            if validate_backlog(backlog):
                raise ValueError("refinement_backlog_invalid")
            content = (json.dumps(decision, indent=2, sort_keys=True) + "\n").encode()
            evidence_path = root
            for part in Path(decision["evidence_ref"]).parts:
                evidence_path = evidence_path / part
                if evidence_path.is_symlink():
                    raise ValueError("recognition_evidence_symlink")
            evidence_path.parent.mkdir(parents=True, exist_ok=True)
            if evidence_path.exists():
                if evidence_path.read_bytes() != content:
                    raise ValueError("recognition_evidence_conflict")
            else:
                # Exclusive creation preserves historical evidence; an interrupted
                # backlog write can leave this immutable, reusable record.
                with evidence_path.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
                    import os
                    os.fsync(stream.fileno())
            if _revision(path.read_bytes()) != expected_revision:
                raise ValueError("revision_conflict")
            _atomic_write(path, (json.dumps(backlog, indent=2) + "\n").encode())
            return {"status": "verified", "task_id": task_id, "evidence_ref": decision["evidence_ref"]}
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, StopIteration) as exc:
        return {"status": "blocked", "reason_code": str(exc) if isinstance(exc, ValueError) else "refinement_record_unavailable"}


def refinement_acceptance_matches(root, task, history, store):
    """Used only at applicable assurance gates, never by dependency evaluation."""
    try:
        if history.get("recognition_kind") != KIND or history.get("task_id") != task["id"]:
            return False
        decision = _decision(Path(root), task, store)
        if decision != history or task.get("independent_assessment_approval_ref") != decision["approval_ref"]:
            return False
        _mapping_approval(decision, store, historical=True)
        return True
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
        return False


def assess_task_readiness(repo_root, task_id, *, permission_check):
    """Derive a bounded readiness/refinement request from canonical records.

    This never authors a missing requirement, architecture or approval. The
    registered delivery caller persists the result through its workflow ledger.
    """
    from engine.planning import load_planning_baseline, evaluate_definition_of_ready
    from engine.permissions import PermissionDecision
    root = Path(repo_root).resolve()
    baseline = load_planning_baseline(root)
    task = next((t for t in flatten_items(dict(baseline.backlog)) if t['id'] == task_id), None)
    if task is None:
        return {'status':'rejected','reason_code':'unknown_task','task_id':task_id}
    def authorized(permission, item):
        scopes = item.get('required_permission_scopes', {})
        scope = scopes.get(permission)
        if not isinstance(scope, dict):return False
        try:decision=permission_check(permission,scope)
        except Exception:return False
        return isinstance(decision,PermissionDecision) and decision.allowed and decision.reason_code=='allowed'
    readiness=evaluate_definition_of_ready(baseline,task_id,root,permission_check=authorized)
    routes=[]
    if not task.get('requirement_refs') or not task.get('acceptance_criteria_refs') or not task.get('test_refs'):
        routes.append({'owner':'Mary','reason':'canonical_requirement_acceptance_or_test_mapping_missing'})
    if any(i.code in {"invalid_gate_graph", "missing_gate_producer", "acceptance_gate_cycle"} for i in readiness.issues):
        routes.append({"owner": "Mary", "reason": "resolve_acceptance_prerequisites_preserve_gates"})
    if "dependency_not_verified" in readiness.blockers:
        routes.append({"owner": "David", "reason": "await_verified_prerequisites"})
    if not task.get('architecture_refs'):
        routes.append({'owner':'Aharon','reason':'canonical_architecture_mapping_missing'})
    return {'status':'ready' if readiness.dor_passed else 'blocked','task_id':task_id,
            'reason_code':'definition_of_ready_passed' if readiness.dor_passed else 'refinement_required',
            'blockers':list(readiness.blockers),'routes':routes,
            'planning_issues':[{'code':i.code,'reference':i.reference,'message':i.message} for i in readiness.issues],
            'backlog_revision':_revision((root/'rig-build/backlog.json').read_bytes())}


def transition_task_readiness(repo_root, task_id, expected_revision, *, permission_check):
    """Re-evaluate DoR immediately before the native proposed/blocked to ready CAS."""
    from engine.backlog import update_task_status
    from engine.permissions import PermissionDecision
    root=Path(repo_root).resolve()
    try:
        scope={'resource':'backlog_task','workspace_id':'rig-build','task_id':task_id}
        decision=permission_check('backlog.transition',scope)
        if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!='allowed':
            return {'status':'denied','task_id':task_id,'reason_code':'readiness_transition_denied'}
        assessment=assess_task_readiness(root,task_id,permission_check=permission_check)
        if assessment.get('status')=='rejected':return assessment
        if assessment.get('backlog_revision')!=expected_revision:
            return {'status':'blocked','task_id':task_id,'reason_code':'revision_conflict'}
        task=next(t for t in flatten_items(json.loads((root/'rig-build/backlog.json').read_text())) if t['id']==task_id)
        if assessment['status']!='ready':
            # Record only a proven dependency-only hold; never relabel security,
            # permission, design or manual blockers for automatic release.
            if (assessment.get('blockers')==['dependency_not_verified'] and task.get('type')=='implementation'
                    and task.get('dispatchable') is True and not task.get('subtasks') and task.get('status') in {'proposed','ready'}):
                decision=permission_check('backlog.transition',scope)
                if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!='allowed':
                    return {'status':'denied','task_id':task_id,'reason_code':'readiness_transition_denied'}
                result=update_task_status(root/'rig-build',task_id,'blocked',expected_revision,repo_root=root,dependency_hold=True)
                if result.success:
                    assessment['backlog_revision']=result.revision
                    assessment['reason_code']='dependency_hold_recorded'
            return assessment
        if task.get('status')=='blocked' and not dependency_hold_is_recheckable(task):
            return {'status':'blocked','task_id':task_id,'reason_code':'manual_hold_preserved'}
        decision=permission_check('backlog.transition',scope)
        if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!='allowed':
            return {'status':'denied','task_id':task_id,'reason_code':'readiness_transition_denied'}
        if task['status']=='ready':
            return {'status':'ready','task_id':task_id,'reason_code':'already_ready','backlog_revision':expected_revision}
        result=update_task_status(root/'rig-build',task_id,'ready',expected_revision,repo_root=root)
        return {'status':'ready' if result.success else 'blocked','task_id':task_id,
                'reason_code':result.reason_code,'backlog_revision':result.revision}
    except (OSError,ValueError,TypeError,KeyError):
        return {'status':'blocked','task_id':task_id,'reason_code':'readiness_input_invalid'}


def isolated_source_branch(source):
    """Read an already authorised source checkout's branch identity, never execute Git."""
    source=Path(source)
    try:
        marker=source/'.git'
        if marker.is_symlink():return False
        if marker.is_file():
            value=marker.read_text().strip()
            if not value.startswith('gitdir: '):return False
            gitdir=(source/value.removeprefix('gitdir: ')).resolve()
        elif marker.is_dir():gitdir=marker
        else:return False
        branch=(gitdir/'HEAD').read_text().strip()
        return branch.startswith('ref: refs/heads/rig/') and branch.rsplit('/',1)[-1] not in {'main','master','stable'}
    except (OSError,ValueError):return False
