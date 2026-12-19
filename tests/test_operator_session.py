"""Owner utility checks; no production authority or provider invocation."""
import pytest
from engine.operator_session import approval_preview,approve_envelope
from engine.approvals import ApprovalStore
from engine.runtime_paths import shared_state_root


def test_explicit_owner_approval_does_not_provision_grants(tmp_path,monkeypatch):
    from engine.registry import ROOT
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(tmp_path/'protected'))
    envelope={'session_id':'owner-test','approval_mode':'envelope','source_fingerprint':'a'*64,
        'target_fingerprint':'b'*64,'expires_at':'2099-01-01T00:00:00Z',
        'workspace_id':'rig-build','workspace_root':str(tmp_path),'worktree_root':str(tmp_path/'candidates'),
        'task_allowlist':['RIG-0020.5'],'milestone_allowlist':['MS-0.2'],
        'limits':{'max_stories':1,'max_duration_seconds':60,'max_provider_invocations':0,
            'max_input_tokens':0,'max_output_tokens':0,'paid_api_fallback':False,'max_retries':0},
        'capabilities':[{'principal':'delivery','workflow':'fixture','permission':'filesystem.read',
            'scope':{'resource':'filesystem','path':str(ROOT/'contracts')},'effect':'allow','approval_ref':'owner'}],
        'stop_conditions':['expiry']}
    preview=approval_preview(envelope)
    with pytest.raises(ValueError,match='reviewed_envelope_identity_mismatch'):
        approve_envelope(envelope,approval_ref='owner',approved_by='fixture-owner',confirm_digest='x')
    result=approve_envelope(envelope,approval_ref='owner',approved_by='fixture-owner',confirm_digest=preview['envelope_fingerprint'])
    assert result['status']=='stored'
    store=ApprovalStore(shared_state_root(ROOT)/'state/approvals.db',read_only=True)
    assert store.lookup('owner')['resource']==preview['resource']
    from pathlib import Path
    assert not Path(preview['resource']['path']).exists()
