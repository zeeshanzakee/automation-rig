"""Successor bootstrap prerequisites; no live grants, provider or source mutation."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from engine import cli
from engine.approvals import ApprovalStore
from engine.runtime_paths import runtime_grant_path
from engine.state import ExecutionStateStore


def test_explicit_milestone_uses_registered_generic_planner(tmp_path, monkeypatch, grant_data):
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(tmp_path / 'state'))
    path = runtime_grant_path(cli.ROOT)
    path.parent.mkdir(parents=True)
    for grant in grant_data['grants']:
        grant['validity'] = {'expires_at': '2099-01-01T00:00:00Z'}
    matching = next(g for g in grant_data['grants'] if g['grant_id'] == 'david-adam-milestone-plan')
    grant_data['grants'].append({**matching, 'grant_id': 'fixture-next-milestone',
                                'scope': {**matching['scope'], 'milestone_id': 'MS-0.2'}})
    path.write_text(json.dumps(grant_data)); path.chmod(0o600)
    state = ExecutionStateStore(tmp_path / 'execution.sqlite')
    request = {'request_id': 'fixture', 'intent': 'rig_build', 'workspace_id': 'rig-build'}
    result = cli.submit_adam_build_plan(request, self_development=True, milestone_id='MS-0.2',
                                        state_store=state, idempotency_key='fixture-next')
    assert result['status'] == 'blocked', result
    assert result['selected'] is None
    assert result['trace']['skills'][-1]['skill_id'] == 'delivery.manage_backlog'
    assert result['trace']['ai_invocations'] == 0
    assert result['trace']['repository_mutations'] == 0
    denied = cli.submit_adam_build_plan(request, self_development=True, milestone_id='MS-0.2-REQ',
                                        state_store=state, idempotency_key='fixture-denied')
    assert denied['status'] == 'blocked', denied
    assert denied['selected'] is None
    assert denied['trace']['skills'][-1]['skill_id'] == 'delivery.manage_backlog'


def test_bound_callback_requires_exact_live_approval(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(tmp_path))
    (tmp_path / 'state').mkdir()
    fp = 'a' * 64
    scope = {'resource': 'delivery', 'workspace_id': 'rig-build', 'milestone_id': 'MS-0.2'}
    now = datetime.now(timezone.utc)
    record = {'approval_ref': 'fixture-approval', 'principal': 'delivery', 'action': 'delivery.plan',
              'approval_kind': 'permission_grant', 'resource': scope, 'fingerprint': fp,
              'source_fingerprint': 'b' * 64, 'target_fingerprint': 'c' * 64,
              'approved_by': 'fixture-operator', 'rationale': 'disposable test only',
              'created_at': (now - timedelta(minutes=1)).isoformat(),
              'expires_at': (now + timedelta(minutes=5)).isoformat()}
    grant = {'principal': 'delivery', 'workflow': 'david.plan_next', 'workspace': 'rig-build',
             'permission': 'delivery.plan', 'scope': scope, 'effect': 'allow',
             'validity': {'expires_at': record['expires_at']}, 'approval_ref': record['approval_ref']}
    class Grants:
        available = True
        def grant_sets_for(self, **kwargs):
            return {layer: [grant] if self.available else [] for layer in ('agent','workflow','workspace')}
    grants = Grants()
    req = {'permission': 'delivery.plan', 'scope': scope,
           'tool_registration': {'id': 'delivery.select_next', 'status': 'active', 'permissions': ['delivery.plan']}}
    callback = cli._permission_check(grants, 'delivery', 'david.plan_next', 'rig-build', approval_fingerprint=fp)
    assert callback(req).reason_code == 'approval_store_unavailable'
    store = ApprovalStore(tmp_path / 'state/approvals.db')
    assert callback(req).reason_code == 'approval_not_found'
    assert store.record(record).status == 'stored'
    assert callback(req).allowed
    wrong = cli._permission_check(grants, 'delivery', 'david.plan_next', 'rig-build', approval_fingerprint='d' * 64)
    assert wrong(req).reason_code == 'approval_context_mismatch'
    assert not callback({**req, 'scope': {**scope, 'milestone_id': 'MS-0.2-REQ'}}).allowed
    grants.available = False
    assert not callback(req).allowed
    grants.available = True
    del grant['approval_ref']
    assert callback(req).reason_code == 'approval_required'
