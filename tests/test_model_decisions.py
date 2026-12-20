import sqlite3
import pytest
from engine.model_decisions import ModelDecisionStore

D={'decision':'request_model_upgrade','approval_required':True,'task_id':'RIG-0002.5','agent_id':'idris','operation':'implement',
   'policy_version':'1.0','complexity_score':30,'complexity_tier':'C1','attempt':2,'reason_codes':['VALIDATION_FAILURE'],
   'selected':{'profile':'sol','provider':'openai','model':'configured-model','transport':'cli','billing':'subscription',
               'max_input_tokens':1000,'max_output_tokens':200,'max_seconds':60,'secret':'never record this'}}

def test_idempotent_request_and_auditable_human_decision(tmp_path):
    db=tmp_path/'db';store=ModelDecisionStore(db);kw=dict(attempt_id='one',machine_id='mac',evidence_ref='test-evidence')
    first=store.request(D,**kw)
    assert first==store.request(D,**kw)
    with pytest.raises(ValueError,match='identity_conflict'):store.request({**D,'complexity_score':31},**kw)
    assert store.list()[0]['status']=='awaiting_model_decision'
    assert 'never record this' not in str(store.list())
    assert store.resolve(first,action='approve',operator='Owner')['provider_authority_issued'] is False
    assert store.list()[0]['status']=='approved'
    with pytest.raises(ValueError,match='not_pending'):store.resolve(first,action='reject',operator='Owner')
    with sqlite3.connect(db) as conn:assert conn.execute('SELECT count(*) FROM event_outbox').fetchone()[0]==2

@pytest.mark.parametrize('action,status',[('reject','rejected'),('defer','deferred')])
def test_rejection_and_deferral(tmp_path,action,status):
    s=ModelDecisionStore(tmp_path/'db');ref=s.request(D,attempt_id='one',machine_id='mac',evidence_ref='failed')
    s.resolve(ref,action=action,operator='Owner');assert s.list()[0]['status']==status
