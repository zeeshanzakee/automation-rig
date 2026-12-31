"""Exercise the finite owner interface without a live provider or a shared remote."""
from datetime import datetime
import json

import pytest

from engine import native_delivery as delivery
from engine import quality_commission as quality
from engine.budgets import DurableBudgetStore
from engine.goal_authority import approval_records
from engine.runtime_paths import shared_state_database
from engine.session_prepare import preview, write_preview
from engine.state import ExecutionStateStore
from tests.test_session_prepare import checkouts, route


TASKS = ['RIG-0002.5', 'RIG-0002.6', 'RIG-0007.9']
SID = 'owner_3'


@pytest.fixture
def reviewed(checkouts):
    root, source, workspace, trees, interpreter, state = checkouts
    bundle = preview(root, source, workspace, trees, interpreter,
                     milestone=('MS-0.1', 'MS-0.2', 'MS-NOT-NEEDED'), task_ids=TASKS,
                     routing={tid: route(tid) for tid in TASKS},
                     session_id=SID, author_name='Fixture', author_email='test@invalid',
                     max_context_bytes=65536)
    folder = write_preview(bundle, root)
    return root, source, state, bundle, folder


def test_exact_milestones_preview_and_declined_start(reviewed, monkeypatch):
    root, source, state, bundle, folder = reviewed
    env = bundle['parent']
    assert set(env['task_allowlist']) == set(TASKS)
    assert set(env['milestone_allowlist']) == {'MS-0.1', 'MS-0.2'}
    assert env['limits']['max_provider_invocations'] == 3
    assert env['limits']['max_retries'] == 0 and not env['limits']['paid_api_fallback']
    assert [bundle['plans'][tid]['input']['milestone_id'] for tid in TASKS] == ['MS-0.1', 'MS-0.1', 'MS-0.2']
    scopes = [cap['scope'] for cap in env['capabilities']
              if cap['permission'] == 'delivery.plan' and cap['activation'] == 'session']
    assert len(scopes) == 8
    assert {s['milestone_id'] for s in scopes} == set(env['milestone_allowlist'])
    identity, records = approval_records(folder / 'preview.json', 'fixture-owner', root)
    assert len(records) == 7 and identity == bundle['parent_approval']['envelope_fingerprint']
    monkeypatch.setattr(delivery, '_prompt', lambda _: '')
    with pytest.raises(ValueError, match='owner_confirmation_declined'):
        delivery.start(root, SID)
    assert not (state / 'state' / 'approvals.db').exists()
    assert not shared_state_database(root).exists()


def test_per_story_review_identities():
    env = {'task_allowlist': TASKS, 'session_id': SID}
    refs = {quality.decision_namespace(env, SID, tid) + '-' + stage
            for tid in TASKS for stage in ('quality', 'merge', 'acceptance')}
    assert len(refs) == 9
    assert quality.decision_namespace({**env, 'task_allowlist': [TASKS[0]]}, SID, TASKS[0]) == SID
    for sid, tid in [('other', TASKS[0]), (SID, 'RIG-9999.9'), (SID, '../unsafe')]:
        with pytest.raises(ValueError, match='decision_scope_mismatch'):
            quality.decision_namespace(env, sid, tid)


def test_multi_story_quality_evidence_is_immutable_per_story(tmp_path, monkeypatch):
    report = {'source_fingerprint': 'a' * 64, 'test_evidence_ref': 'test.json', 'findings': []}
    env = {'task_allowlist': TASKS, 'session_id': SID, 'expires_at': '2099-01-01T00:00:00Z'}
    (tmp_path / 'test.json').write_text('{}')
    judgments = {c: {'status': 'passed', 'reviewed_evidence': 'Fixture scope only',
                     'rationale': 'A simulated category decision for the identity test only.'}
                 for c in (quality.REQUIRED_CATEGORIES - {'tests'}) | {'coverage'}}
    views = []
    for tid in TASKS[:2]:
        monkeypatch.setattr(quality, 'quality_report', lambda *_: {
            'task_id': tid, 'report': report, 'preparation_execution_id': 'fixture'})
        monkeypatch.setattr(quality, 'checkpoint', lambda *_: (None, env, None, tid, None, None, None, tmp_path))
        views.append(quality.prepare_quality(tmp_path, SID, 'fixture-owner', judgments))
    assert views[0]['artifact_ref'] != views[1]['artifact_ref']
    assert views[0]['approval']['approval_ref'] != views[1]['approval']['approval_ref']
    assert all(v['request']['assessment_approval_ref'] == v['approval']['approval_ref'] for v in views)
    with pytest.raises(ValueError, match='all_independent_category_judgments_required'):
        quality.prepare_quality(tmp_path, SID, 'fixture-owner', {})
    report['findings'] = ['failed check']
    with pytest.raises(ValueError, match='unresolved_preparation_findings'):
        quality.prepare_quality(tmp_path, SID, 'fixture-owner', judgments)


def test_scope_rejected_before_reading_or_planning(tmp_path):
    for tasks in ([], TASKS * 2, TASKS[:1] * 2):
        with pytest.raises(ValueError, match='select_one_to_three'):
            delivery.prepare(tmp_path, tmp_path, tasks)
    with pytest.raises(ValueError, match='invalid_session_id'):
        delivery.status(tmp_path, '../bad')


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    root = tmp_path / 'controller'
    root.mkdir()
    state = tmp_path / 'state'
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(state))
    assert delivery.status(root, SID)['status'] == 'not_found' and not state.exists()
    db = shared_state_database(root)
    db.parent.mkdir(parents=True, mode=0o700)
    store = ExecutionStateStore(db)
    limits = {'max_stories': 3, 'max_duration_seconds': 3600, 'max_provider_invocations': 3,
              'max_input_tokens': 3000, 'max_output_tokens': 600, 'max_cost_microusd': 0}
    expiry = '2099-01-01T00:00:00+00:00'
    key = 'continuation:' + SID
    task = {'envelope': {'session_id': SID, 'task_allowlist': TASKS, 'limits': limits, 'expires_at': expiry}}
    record = store.begin_execution(key, task, {})
    cp = {'completed': [TASKS[0]], 'active': {'task_id': TASKS[1], 'phase': 'selected',
          'remote_claim': {'machine_id': 'do-not-export'}, 'resolved_input': {'secret': 'do-not-export'}},
          'reason_code': 'independent_quality_approval_required:' + TASKS[1]}
    store.start_step(record.execution_id, 'session', idempotent=True, checkpoint=cp)
    store.interrupt_step(record.execution_id)
    for prefix in (key, 'continuation:ownerX3'):
        store.begin_execution(prefix + ':story:' + TASKS[0] + ':native:metadata:commit', {'hidden': 1}, {})
    budgets = DurableBudgetStore(db, 'continuation-runtime')
    budgets.begin_session(key, limits, datetime.fromisoformat(expiry).timestamp())
    return root, db, key, budgets


def test_read_only_handover_filters_sessions_and_private_state(ledger):
    root, db, _, _ = ledger
    before = db.read_bytes()
    view = delivery.status(root, SID)
    assert view['next_action'] == 'review_quality' and view['completed'] == TASKS[:1]
    assert view['claims'] == TASKS[1:2] and not view['claims_verified_remotely']
    assert len(view['receipts']) == 1 and view['receipts'][0]['stage'] == 'metadata:commit'
    assert 'do-not-export' not in json.dumps(view)
    assert view['provider_invocations'] == 0 and view['accounting_state'] == 'settled'
    assert db.read_bytes() == before


def test_ambiguous_effect_never_reenters_runtime(ledger, monkeypatch):
    root, db, key, budget = ledger
    budget.reserve_session_effect(key, 'provider:unfinished', invocations=1, input_tokens=10, output_tokens=10)
    monkeypatch.setattr(delivery, 'run_session', lambda *_a, **_kw: pytest.fail('replayed ambiguous effect'))
    for expected in ('pending', 'unknown'):
        result = delivery.status(root, SID)
        assert result['accounting_state'] == expected and result['next_action'] == 'reconcile_usage'
        with pytest.raises(ValueError, match='inspect_checkpoint'):
            delivery.resume(root, SID)
        if expected == 'pending':
            budget.settle_session_effect(key, 'provider:unfinished', ambiguous=True,
                                         input_tokens=None, output_tokens=None, cost_microusd=None)


def test_queue_has_no_authority_and_respects_milestone(checkouts):
    _, source, _, _, _, state = checkouts
    value = delivery.queue(source, ['MS-0.1'])
    assert TASKS[0] in {t['id'] for t in value['candidates']}
    assert all(t['milestone_ref'] == 'MS-0.1' for t in value['candidates'])
    assert value['status'] == 'planning_only' and value['provider_invocations'] == 0
    assert not state.exists()


def test_reviewed_plan_installs_only_exact_records_before_runtime(reviewed, monkeypatch):
    from engine.approvals import ApprovalStore
    root, source, state, bundle, folder = reviewed
    identity, records = approval_records(folder / 'preview.json', 'fixture-owner', root)
    monkeypatch.setattr(delivery, '_owner', lambda: 'fixture-owner')
    monkeypatch.setattr(delivery, '_prompt', lambda _: 'start ' + identity[:16])
    calls = []
    def runtime(env, initial, *, approval_ref, root):
        calls.append((env, initial, approval_ref))
        approvals = ApprovalStore(shared_state_database(root).parent / 'approvals.db', read_only=True)
        for expected in records:
            actual = approvals.lookup(expected['approval_ref'])
            assert all(actual[k] == v for k, v in expected.items())
        assert all(approvals.lookup(quality.decision_namespace(env, SID, tid) + '-quality') is None for tid in TASKS)
        return {'status': 'blocked', 'reason_code': 'fixture_before_effect'}
    monkeypatch.setattr(delivery, 'run_session', runtime)
    result = delivery.start(root, SID)
    assert result['reason_code'] == 'fixture_before_effect'
    assert calls == [(bundle['parent'], source, SID + '-owner')]


def test_changed_plan_never_grants_authority(reviewed, monkeypatch):
    root, _, state, bundle, folder = reviewed
    def tamper(_, identity, view):
        assert set(view['plans']) == set(TASKS)
        path = folder / (TASKS[1] + '.json')
        path.write_bytes(path.read_bytes() + b' ')
    monkeypatch.setattr(delivery, '_confirm', tamper)
    with pytest.raises(ValueError, match='plan_changed'):
        delivery.start(root, SID)
    assert not (state / 'state' / 'approvals.db').exists()


def test_terminal_review_never_autopasses_or_approves_other_stages(ledger, monkeypatch):
    from argparse import Namespace
    root, _, _, _ = ledger
    monkeypatch.setattr(quality, 'quality_report', lambda *_: {'report': {'findings': []}})
    monkeypatch.setattr(quality, 'endorse', lambda *_: pytest.fail('review was declined'))
    monkeypatch.setattr(delivery, 'resume', lambda *_: pytest.fail('review was declined'))
    monkeypatch.setattr(delivery, '_prompt', lambda _: '')
    with pytest.raises(ValueError, match='independent_review_not_passed'):
        delivery._dispatch(root, Namespace(command='review', session=SID, resume=True))


def test_known_overrun_stops_before_resume(ledger):
    root, _, key, budget = ledger
    budget.reserve_session_effect(key, 'provider:overrun', invocations=1, input_tokens=10, output_tokens=10)
    budget.settle_session_effect(key, 'provider:overrun', input_tokens=15, output_tokens=5,
                                 cost_microusd=None, subscription_no_metered_charge=True)
    view = delivery.status(root, SID)
    assert view['accounting_state'] == 'known_overrun'
    assert view['actual_tokens'] == {'input_tokens': 15, 'output_tokens': 5}
    with pytest.raises(ValueError, match='inspect_checkpoint'):
        delivery.resume(root, SID)


def test_guide_requires_each_separate_decision_and_stops_on_repeat(monkeypatch):
    stages = ['quality', 'merge', 'acceptance']
    def waiting(tid, stage):
        reason = next(k for k, v in delivery.BLOCKS.items() if v == stage) + ':' + tid
        return {'status': 'blocked', 'reason_code': reason,
                'handover': {'active_task_id': tid, 'session_id': SID, 'decision': stage, 'tasks': TASKS,
                             'reason_code': reason, 'next_action': 'review_' + stage, 'completed': []}}
    calls = []
    remaining = [waiting(t, s) for t in TASKS for s in stages]
    def decide(*_):
        view = remaining.pop(0)['handover']
        calls.append((view['active_task_id'], view['decision']))
        return {'status': 'independent_decision_recorded', 'stage': view['decision']}
    monkeypatch.setattr(delivery, 'review', decide)
    monkeypatch.setattr(delivery, 'resume', lambda *_: remaining[0] if remaining else {'status': 'completed'})
    assert delivery.guide(None, SID, remaining[0])['status'] == 'completed'
    assert calls == [(t, stage) for t in TASKS for stage in stages]
    calls.clear()
    remaining[:] = [waiting(TASKS[0], stages[0])] * 2
    assert delivery.guide(None, SID, remaining[0])['warning'] == 'repeated_decision_inspect_checkpoint'
    assert len(calls) == 1
    stale = {**remaining[0], 'reason_code': 'session_authority_revoked'}
    assert delivery.guide(None, SID, stale) == stale and len(calls) == 1


def test_detailed_handover_keeps_failed_tests_and_omits_raw_payload(ledger):
    root, db, key, _ = ledger
    store = ExecutionStateStore(db)
    tid = TASKS[0]
    child = store.begin_execution(key + ':story:' + tid + ':native:postcheck',
                                  {'workflow': {'id': 'skill-testing-execute_retained'}}, {})
    output = {'status': 'failed', 'evidence_record': {'task_id': tid, 'actor': 'Noah',
              'junit_xml': 'never-export', 'result': {'passed_count': 7, 'failed_count': 1}}}
    store.start_step(child.execution_id, 'run', idempotent=True, checkpoint={})
    store.complete_step(child.execution_id, 'run', {'output': output})
    store.complete_execution(child.execution_id)
    view = delivery.status(root, SID, detailed=True)
    by_stage = {v['stage']: v for v in view['receipts']}
    observed = by_stage['postcheck']
    assert observed['role'] == 'Noah' and observed['observation'] == 'failed'
    assert observed['status'] == 'completed' and observed['tests'] == {'passed_count': 7, 'failed_count': 1}
    assert by_stage['metadata:commit']['observation'] == 'workflow_mismatch'
    assert 'never-export' not in json.dumps(view)


@pytest.mark.parametrize('reason', ['session_authority_revoked', 'cancellation_requested'])
def test_revoked_or_cancelled_checkpoint_cannot_reinstall_authority(ledger, reason):
    root, db, key, _ = ledger
    store = ExecutionStateStore(db)
    run = store.get_execution_by_key(key)
    cp = run.steps[0]['checkpoint']
    store.start_step(run.execution_id, 'session', idempotent=True, checkpoint={**cp, 'reason_code': reason})
    store.interrupt_step(run.execution_id)
    assert delivery.status(root, SID)['next_action'] == 'do_not_resume'
    with pytest.raises(ValueError, match='inspect_checkpoint'):
        delivery.resume(root, SID)


def test_queue_scope_preserves_verify_first_and_unmapped_criteria():
    item = {'acceptance_criteria': ['Existing feature', 'Actual host evidence'],
            'commissioning_reconciliation': {'disposition': 'verify_first',
                'remaining_work_or_evidence': 'Retain the host evidence.',
                'patch30': [{'ordinal': 1, 'coverage': 'direct'}]}}
    scope = delivery._review_scope(item)
    assert scope['disposition'] == 'verify_first'
    assert scope['remaining'] == 'Retain the host evidence.'
    assert [c['coverage'] for c in scope['criteria']] == ['direct', None]


@pytest.mark.parametrize('command', ['pause', 'cancel'])
def test_unauthorised_control_denied_at_runtime_without_ledger_change(tmp_path, monkeypatch, command):
    from argparse import Namespace
    from engine.grants import envelope_fingerprint
    root = delivery.ROOT
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(tmp_path / 'private'))
    db = shared_state_database(root)
    db.parent.mkdir(mode=0o700, parents=True)
    store = ExecutionStateStore(db)
    env = {'session_id': SID, 'task_allowlist': TASKS, 'expires_at': '2099-01-01T00:00:00Z', 'limits': {}}
    task = {'envelope': env, 'workflow': {'id': 'continue_backlog'}, 'initial_source_root': str(tmp_path / 'source'),
            'runtime_approval_fingerprint': envelope_fingerprint(env)}
    run = store.begin_execution('continuation:' + SID, task, {})
    before = store.start_step(run.execution_id, 'session', idempotent=True, checkpoint={'completed': []})
    result = delivery._dispatch(root, Namespace(command=command, session=SID))
    assert result['status'] == 'denied' and result['reason_code'] == 'runtime_permission_denied'
    assert store.get_execution(run.execution_id) == before


def test_three_story_selection_requires_scope_and_preserves_holds(checkouts):
    _,root,*_=checkouts
    first=TASKS
    with pytest.raises(ValueError,match='select_three_distinct_stories'):
        delivery.check_batch(root, [first[0]]*3)
    result=delivery.check_batch(root,first)
    assert result['status']=='planning_only' and set(result['ordered'])==set(first)
    assert not result['dispatch_authorised'] and not result['provider_invocations']
    held=delivery.check_batch(root,first[:2]+['RIG-0008.6'])
    assert held['blocked']=={'RIG-0008.6':'historical_execution_hold'} and not held['ordered']
    with pytest.raises(ValueError,match='historical_execution_hold'):
        delivery.prepare(root,root,first[:2]+['RIG-0008.6'])


def test_sequence_report_denies_gaps_and_never_approves():
    from copy import deepcopy
    from datetime import timedelta
    now=datetime.fromisoformat('2026-12-31T00:00:00+00:00')
    rows=[]
    for i,tid in enumerate(TASKS):
        for phase in delivery._SEQUENCE:
            now+=timedelta(seconds=1)
            rows.append(dict(execution_id=str(len(rows)),stage=phase,task_id=tid,status='completed',
                tests=dict(total_count=5,passed_count=5,skipped_count=0,failed_count=0,blocked_count=0),
                observation='passed',created_at=now.isoformat(),updated_at=now.isoformat(),commit=str(i+1)*40))
    view=dict(status='completed',session_id=SID,tasks=TASKS,completed=TASKS,
              last_integration_commit='3'*40,receipts=rows,accounting_state='settled',
              reason_code='session_story_limit_reached')
    result=delivery.sequence_review(view)
    assert result['status']=='review_required'
    assert not result['release_approved'] and not result['independent_acceptance']
    for change in (dict(receipts=rows[1:]), dict(receipts=rows+[rows[0]]),
                   dict(completed=TASKS[::-1]),dict(completed=TASKS[:2]),
                   dict(last_integration_commit='a'*40),dict(status='interrupted'),
                   dict(accounting_state='unknown')):
        assert delivery.sequence_review(dict(view,**change))['status']=='blocked'
    copy=deepcopy(view)
    copy['receipts'][1]['tests']['failed_count']=1
    assert delivery.sequence_review(copy)['status']=='blocked'
