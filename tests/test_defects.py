import copy
from datetime import datetime

import pytest

from engine.defects import classify_finding, derive_defect_register, validate_defect_record
from engine.defects import _defect_approval_context, evaluate_defect_disposition
from engine.approvals import ApprovalStore


pytestmark = pytest.mark.unit


def _defect_record(*, evidence_ref="evidence/first.json", severity="S2"):
    return {
        "severity": severity,
        "priority": "P1",
        "signature": "workspace manifest rejected after atomic write",
        "scope": ["engine/backlog.py"],
        "affected_refs": ["RIG-0004.4", "OBS-009"],
        "evidence_refs": [evidence_ref],
        "impact": "A valid workspace manifest is rejected.",
        "reproduction": "Create a valid manifest and call atomic update.",
        "disposition": "open",
        "risk_acceptance": None,
        "history": [],
        "remediation_requirements": ["Preserve the valid manifest after update."],
    }


def _item(identifier, evidence_ref):
    return {
        "id": identifier,
        "title": "Backlog update rejects a valid manifest",
        "status": "active",
        "classification": "defect",
        "defect_record": _defect_record(evidence_ref=evidence_ref),
    }


def test_same_signature_and_scope_project_one_defect_with_merged_evidence():
    backlog = {"items": [_item("DEF-001", "evidence/a.json"), _item("DEF-002", "evidence/b.json")]}
    before = copy.deepcopy(backlog)

    result = derive_defect_register(backlog)

    assert result["status"] == "ready"
    assert len(result["items"]) == 1
    assert result["items"][0]["source_item_ids"] == ["DEF-001", "DEF-002"]
    assert result["items"][0]["evidence_refs"] == ["evidence/a.json", "evidence/b.json"]
    assert backlog == before


def test_environment_eperm_is_a_constraint_not_a_product_defect():
    result = classify_finding({"classification": "suspected_product_defect", "error_code": "EPERM"})

    assert result == {"classification": "environment_constraint", "product_defect": False}


def test_missing_severity_is_rejected_by_defect_contract():
    record = _defect_record()
    del record["severity"]

    result = validate_defect_record(record)

    assert result["status"] == "rejected"
    assert any(issue["path"] == "defect_record" for issue in result["issues"])


def test_backlog_projection_rejects_defect_missing_severity():
    item = _item("DEF-003", "evidence/c.json")
    del item["defect_record"]["severity"]

    result = derive_defect_register({"items": [item]})

    assert result["status"] == "rejected"
    assert result["items"] == []
    assert result["issues"][0]["item_id"] == "DEF-003"


def test_invalid_or_conflicting_scopes_do_not_merge():
    item = _item("DEF-004", "evidence/d.json")
    item["defect_record"]["scope"] = ["../outside.py"]

    assert derive_defect_register({"items": [item]})["status"] == "rejected"

    first = _item("DEF-005", "evidence/e.json")
    second = _item("DEF-006", "evidence/f.json")
    second["defect_record"]["severity"] = "S3"
    result = derive_defect_register({"items": [first, second]})
    assert result["status"] == "rejected"
    assert result["issues"][0]["code"] == "duplicate_defect_metadata_conflict"


def _risk_accepted_record(*, severity="S4", approval_ref="risk-001", expires_at="2026-12-10T00:00:00Z"):
    record = _defect_record(severity=severity)
    record["disposition"] = "deferred"
    record["risk_acceptance"] = {
        "approval_ref": approval_ref, "accepted_by": "human.david",
        "rationale": "The bounded S4 issue has an approved review window.",
        "review_trigger": "Reassess before the next release candidate.",
        "expires_at": expires_at,
    }
    return record


def _store_risk_approval(store, defect, *, principal="agent.idris", expires_at="2026-12-10T00:00:00Z"):
    fingerprint, resource = _defect_approval_context(defect)
    risk = defect["risk_acceptance"]
    return store.record({
        "approval_ref": risk["approval_ref"], "principal": principal, "action": "risk_acceptance",
        "approval_kind": "risk_acceptance", "resource": resource,
        "fingerprint": fingerprint, "source_fingerprint": fingerprint,
        "target_fingerprint": fingerprint, "approved_by": risk["accepted_by"],
        "rationale": risk["rationale"], "created_at": "2026-12-08T00:00:00Z",
        "expires_at": expires_at,
    })


def test_s1_defect_is_nonwaivable_even_with_human_approval(tmp_path):
    record = _risk_accepted_record(severity="S1")
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    _store_risk_approval(store, record)

    result = evaluate_defect_disposition(
        record, approval_store=store, principal="agent.idris",
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
    )

    assert result == {"status": "blocked", "reason_code": "nonwaivable_severity", "disposition": "deferred"}


def test_s4_valid_approval_defers_but_keeps_defect_open(tmp_path):
    record = _risk_accepted_record()
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    assert _store_risk_approval(store, record).status == "stored"

    result = evaluate_defect_disposition(
        record, approval_store=store, principal="agent.idris",
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
    )

    assert result["status"] == "deferred"
    assert result["work_status"] == "open"
    assert result["reason_code"] == "risk_acceptance_valid"


def test_expired_risk_approval_blocks_affected_work(tmp_path):
    record = _risk_accepted_record(expires_at="2026-12-08T23:59:59Z")
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    assert _store_risk_approval(store, record, expires_at="2026-12-08T23:59:59Z").status == "stored"

    result = evaluate_defect_disposition(
        record, approval_store=store, principal="agent.idris",
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
    )

    assert result["status"] == "blocked"
    assert result["reason_code"] == "risk_acceptance_expired"


def test_release_without_distinct_release_approval_is_denied(tmp_path):
    record = _defect_record()
    store = ApprovalStore(tmp_path / "approvals.sqlite")

    result = evaluate_defect_disposition(
        record, approval_store=store, release_requested=True,
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
    )

    assert result["status"] == "denied"
    assert result["reason_code"] == "release_approval_required"


def _retest_fixture(tmp_path, monkeypatch, *, failed=False, skipped=False, expired=False):
    import json
    import hashlib
    import subprocess
    from engine.evidence import source_fingerprint
    from test_evidence import _test_run_evidence
    from test_quality import _tool_request, _endorse_tool_request
    root = tmp_path / 'candidate'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    (root / 'src.py').write_text('fixed = True\n')
    record = _defect_record()
    record['affected_refs'].append('RIG-1000.1')
    ref = 'rig-build/builds/RIG-1000/evidence/retest.json'
    evidence = _test_run_evidence(source_fingerprint(root))
    evidence['task_id'] = 'RIG-1000.1'
    tag = '<failure/>' if failed else ('<skipped/>' if skipped else '')
    xml_ref = 'rig-build/builds/RIG-1000/evidence/retest.xml'
    xml = root / xml_ref
    xml.parent.mkdir(parents=True)
    xml.write_text(f'<testsuite tests="1" failures="{int(failed)}" skipped="{int(skipped)}"><testcase classname="tests.retest" name="reproduction">{tag}</testcase></testsuite>')
    evidence['junit_xml'] = {'path': xml_ref, 'sha256': hashlib.sha256(xml.read_bytes()).hexdigest()}
    evidence['result'].update(total_count=1, passed_count=int(not failed and not skipped),
        failed_count=int(failed), skipped_count=int(skipped), exit_code=int(failed),
        outcome='failed' if failed else 'passed')
    (root / ref).write_text(json.dumps(evidence))
    request = _tool_request(evidence_ref=ref)
    request['checks'][-1].update(check_id='defect_identity', summary=json.dumps({
        'defect_fingerprint': _defect_approval_context(record)[0],
        'affected_refs': sorted(record['affected_refs'])}, sort_keys=True))
    if failed:
        request['checks'][0]['status'] = 'failed'
    context = _endorse_tool_request(root, request, monkeypatch,
        **({'expires_at': '2020-01-02T00:00:00Z'} if expired else {}))
    # The generic quality helper normalizes artifact fingerprints to digest-only.
    # Retest validation requires the complete existing test-evidence.v1 record.
    (root / ref).write_text(json.dumps(evidence))
    from tools.quality.evaluate_rules import assessment_fingerprint
    store = ApprovalStore(context['_trusted_permission_scopes']['approval.read']['path'])
    approval = dict(store.lookup('quality-fixture'))
    request['assessment_approval_ref'] = 'quality-retest'
    approval.update(approval_ref='quality-retest', fingerprint=assessment_fingerprint(
        request, {ref: (root / ref).read_bytes()}))
    assert store.record(approval).status == 'stored'
    return root, record, request, context, ref


@pytest.mark.parametrize('failed', [False, True])
def test_authenticated_actual_retest_closes_or_reopens_without_mutation(tmp_path, monkeypatch, failed):
    from engine.defects import evaluate_defect_retest
    root, record, request, context, _ = _retest_fixture(tmp_path, monkeypatch, failed=failed)
    if failed:
        record['disposition'] = 'closed'
    before = copy.deepcopy(record)
    result = evaluate_defect_retest(record, request, repo_root=root, context=context)
    assert result['status'] == ('reopened' if failed else 'verified_closed'), result
    assert result['proposed_record']['disposition'] == ('open' if failed else 'closed')
    assert result['proposed_record']['history'][-1]['action'] == result['status']
    assert validate_defect_record(result['proposed_record'])['status'] == 'accepted'
    assert result['persisted'] is False
    assert record == before


@pytest.mark.parametrize('fault', ['missing', 'forged', 'expired', 'identity', 'source', 'artifact', 'xml', 'skipped', 'self'])
def test_untrusted_or_inapplicable_retest_never_closes(tmp_path, monkeypatch, fault):
    from engine.defects import evaluate_defect_retest
    root, record, request, context, ref = _retest_fixture(tmp_path, monkeypatch,
        expired=fault == 'expired', skipped=fault == 'skipped')
    if fault == 'missing': request = None
    if fault == 'forged': request.pop('assessment_approval_ref')
    if fault == 'identity': record['signature'] = 'different defect'
    if fault == 'source': (root / 'src.py').write_text('changed = True\n')
    if fault == 'artifact': (root / ref).write_text('{}')
    if fault == 'xml': (root / 'rig-build/builds/RIG-1000/evidence/retest.xml').write_text('<testsuite tests="0"/>')
    if fault == 'self': request['evaluator'] = request['implementer']
    result = evaluate_defect_retest(record, request, repo_root=root, context=context)
    assert result['status'] == 'blocked'
    assert result['disposition'] == 'open'
    assert 'proposed_record' not in result


@pytest.mark.parametrize('failed', [False, True])
def test_retest_persists_under_backlog_cas_preserving_lifecycle_gate(tmp_path, monkeypatch, failed):
    import hashlib
    import json
    from engine.defects import apply_defect_retest
    from tools.quality.evaluate_rules import assessment_fingerprint
    from engine.evidence import source_fingerprint
    root, record, request, context, ref = _retest_fixture(tmp_path, monkeypatch, failed=failed)
    workspace = root / 'rig-build'
    item = _item('RIG-1000.1', 'evidence/original.json')
    item['defect_record'] = record
    item['parent_id'] = 'RIG-1000'
    if failed:
        item['status'] = 'verified'
        record['disposition'] = 'closed'
    # This fixture's backlog becomes part of the actual source inventory. Seal
    # its exact bytes before retest and endorsement, as the real caller must.
    backlog_path = workspace / 'backlog.json'
    backlog_path.write_text(json.dumps({'items': [{'id': 'RIG-1000', 'title': 'Fixtures',
        'status': 'active', 'subtasks': [item]}]}))
    source = source_fingerprint(root)
    evidence = json.loads((root / ref).read_text())
    plain = {'digest': source['digest'], 'files': source['files']}
    evidence['source_fingerprint'] = {**plain, 'before': plain, 'after': plain, 'tested': plain}
    (root / ref).write_text(json.dumps(evidence))
    request['source_fingerprint'] = request['current_source_fingerprint'] = source['digest']
    for check in request['checks']: check['source_fingerprint'] = source['digest']
    request['assessment_approval_ref'] = 'quality-persist'
    store = ApprovalStore(context['_trusted_permission_scopes']['approval.read']['path'])
    approval = dict(store.lookup('quality-retest'))
    approval.update(approval_ref='quality-persist', source_fingerprint=source['digest'],
        target_fingerprint=source['digest'], fingerprint=assessment_fingerprint(request, {ref: (root / ref).read_bytes()}))
    assert store.record(approval).status == 'stored'
    before = backlog_path.read_bytes()
    kwargs = dict(expected_revision=hashlib.sha256(before).hexdigest(), repo_root=root, context=context)
    conflict = apply_defect_retest(workspace, item['id'], request, **{**kwargs, 'expected_revision': '0'*64})
    assert conflict['reason_code'] == 'revision_conflict'
    assert backlog_path.read_bytes() == before
    result = apply_defect_retest(workspace, item['id'], request, **kwargs)
    assert result.get('persisted') is True, result
    persisted = json.loads(backlog_path.read_text())['items'][0]['subtasks'][0]
    assert persisted['defect_record']['disposition'] == ('open' if failed else 'closed')
    assert persisted['status'] == 'active'
    assert persisted['defect_record']['history'][-1]['action'] == ('reopened' if failed else 'verified_closed')
