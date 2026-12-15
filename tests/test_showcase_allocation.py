"""Focused pure selection checks; no provider, no authority, no Git effects."""
from copy import deepcopy
from types import SimpleNamespace
from tools.delivery.select_next_self import _showcase_candidate


def fixture():
    showcase = {"id": "RIG-0020.3", "status": "proposed", "authorised_preparation": {
        "candidate_task_id": "RIG-0008.6", "candidate_target_milestone_retained": "MS-0.3", "execution_authorised": False,
        "selection_allocation": {"status": "operator_approved_selection_only", "task_id": "RIG-0008.6", "milestone_id": "MS-0.3", "edit_scope": ["engine/usage.py", "tests/test_usage.py"], "approval_ref": "fixture-approval"}}}
    leaf = {"id": "RIG-0008.6", "status": "ready", "milestone_ref": "MS-0.3", "files_to_modify": ["engine/usage.py", "tests/test_usage.py"]}
    baseline = SimpleNamespace(backlog={"items": [{"id": "RIG-0001.47", "status": "verified"}, showcase, leaf]})
    return baseline, {"dependency_closure_refs": ["RIG-0001.47", "RIG-0020.3"]}


def test_explicit_exact_allocation():
    b, m = fixture(); old = deepcopy(b.backlog)
    assert _showcase_candidate(b, m) == "RIG-0008.6"
    assert b.backlog == old


def test_no_allocation_no_selection():
    b, m = fixture(); b.backlog['items'][1]['authorised_preparation'].pop('selection_allocation')
    assert _showcase_candidate(b, m) is None


def test_other_self_work_pending():
    b, m = fixture(); b.backlog['items'][0]['status'] = 'active'
    assert _showcase_candidate(b, m) is None


def test_proposed_candidate_not_ready():
    b, m = fixture(); b.backlog['items'][2]['status'] = 'proposed'
    assert _showcase_candidate(b, m) is None


def test_out_of_scope_allocation():
    b, m = fixture(); b.backlog['items'][1]['authorised_preparation']['selection_allocation']['edit_scope'].append('config/providers.json')
    assert _showcase_candidate(b, m) is None


def test_candidate_identity_must_match():
    b, m = fixture(); b.backlog['items'][1]['authorised_preparation']['selection_allocation']['task_id'] = 'RIG-0001.47'
    assert _showcase_candidate(b, m) is None


def test_execution_authority_not_inferred():
    b, m = fixture(); b.backlog['items'][1]['authorised_preparation']['execution_authorised'] = True
    assert _showcase_candidate(b, m) is None
