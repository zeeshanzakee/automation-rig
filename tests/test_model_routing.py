from dataclasses import replace
import json
from pathlib import Path
import pytest
from engine.model_routing import Factors, Model, Budget, Request, select_model, assess_complexity, load_machine_models

POLICY=json.loads((Path(__file__).resolve().parents[1]/'config/model-routing.json').read_text())
R=Request('RIG-0002.5','idris','implement',Factors(2,1,1,0,0,1,1,0),('coding',),100,50,10)
B=Budget(2,200,100,20,retries=1)
L=Model('luna','openai','local-luna','cli','subscription',('coding',),1000,500,60,True,True)
S=replace(L,profile='sol',model='local-sol')
A=replace(L,profile='astra',model='local-astra')

def test_determinism_and_stable_sort():
    a=select_model(R,POLICY,(A,L,S),B)
    assert a==select_model(R,POLICY,(S,A,L),B)
    assert a['selected']['profile']=='luna'

def test_registered_deterministic():
    assert select_model(replace(R,deterministic_available=True),POLICY,(),B)['decision']=='execute_deterministically'

@pytest.mark.parametrize('factor',['security','architecture'])
def test_critical_minimum(factor):
    r=replace(R,factors=replace(R.factors,**{factor:4}))
    assert select_model(r,POLICY,(L,S,A),B)['selected']['profile']=='astra'
    assert select_model(replace(r,override_profile='luna'),POLICY,(L,S,A),B)['decision']=='reject_execution'

@pytest.mark.parametrize('model',[replace(L,available=False),replace(L,authorised=False),replace(L,max_input_tokens=10),replace(L,capabilities=()),replace(L,transport='api',billing='metered',max_cost_minor=1,currency='AUD')])
def test_ineligible_models(model):
    assert select_model(R,POLICY,(model,),B)['decision']=='await_provider_availability'

def test_paid_api_needs_known_currency_cost_and_explicit_authority():
    paid=replace(L,transport='api',billing='metered',max_cost_minor=5,currency='AUD')
    assert select_model(R,POLICY,(paid,),replace(B,allow_paid_api=True,cost_minor=5))['decision']=='execute'
    assert select_model(R,POLICY,(replace(paid,max_cost_minor=None),),replace(B,allow_paid_api=True,cost_minor=5))['decision']=='await_provider_availability'

@pytest.mark.parametrize('failure',['authentication_failed','permission_denied','security_violation','merge_conflict','environment_missing','budget_exhausted'])
def test_non_model_failure(failure):
    r=replace(R,attempt=2,previous=('openai','local-luna','cli'),failures=(failure,))
    assert select_model(r,POLICY,(L,S,A),B)['decision']=='defer_task'

def retry(failure='functional_test_failed'):
    return replace(R,attempt=2,previous=('openai','local-luna','cli'),failures=(failure,))

def test_upgrade_is_recommendation_only():
    d=select_model(retry(),POLICY,(L,S,A),B)
    assert d['decision']=='request_model_upgrade' and d['approval_required'] and d['selected']['model']=='local-sol'

def test_provider_change_requires_human():
    alt=replace(S,provider='another')
    d=select_model(retry('provider_unavailable'),POLICY,(L,alt),B)
    assert d['decision']=='request_provider_change' and d['approval_required']

def test_zero_retries_and_budget_exhausted():
    assert select_model(retry(),POLICY,(L,S),replace(B,retries=0))['decision']=='request_budget_extension'
    assert select_model(R,POLICY,(L,),replace(B,invocations=0))['decision']=='request_budget_extension'

def test_same_model_retry_not_context_failure():
    assert select_model(retry(),POLICY,(L,),B)['decision']=='retry_same_model'
    assert select_model(retry('context_exceeded'),POLICY,(L,),B)['decision']=='defer_task'

def test_exact_owner_override():
    assert select_model(replace(R,override_model='local-astra'),POLICY,(L,S,A),B)['selected']['profile']=='astra'

def test_inventory_intersects_native_provider_limits():
    from dataclasses import asdict
    cfg={'execution_mode':'cli_only','providers':{'openai':{'enabled':True,'transports':{'cli':{'enabled':True}},'models':{'local-luna':{'max_input_tokens':10,'max_output_tokens':20}}}}}
    models=load_machine_models([asdict(L),asdict(S)],cfg)
    assert len(models)==1 and models[0].max_input_tokens==10
    assert select_model(R,POLICY,models,B)['decision']=='await_provider_availability'

@pytest.mark.parametrize('bad',[replace(R.factors,security=6),replace(R.factors,affected_files=-1),replace(R.factors,components=True)])
def test_invalid_factors(bad):
    with pytest.raises(ValueError):assess_complexity(bad,POLICY)

def test_task_factors_derived_and_owner_override():
    from engine.model_routing import request_from_task
    task={'id':'RIG-0002.5','files_to_modify':['engine/knowledge/indexer.py','tests/test_knowledge.py'],'dependencies':['RIG-0002.4'],
          'execution_policy':{'agent_overrides':{'idris':{'profile':'sol'}}}}
    r=request_from_task(task,agent_id='idris',operation='implement',required_capabilities=('coding',),input_tokens=100,output_tokens=50,seconds=10)
    assert r.factors.affected_files==2 and r.factors.dependency_count==1
    assert select_model(r,POLICY,(L,S,A),B)['selected']['profile']=='sol'
    task['files_to_modify']=['engine/permissions.py','tests/test_permissions.py']
    r=request_from_task(task,agent_id='idris',operation='implement',required_capabilities=('coding',),input_tokens=100,output_tokens=50,seconds=10)
    assert select_model(r,POLICY,(L,S,A),B)['decision']=='reject_execution'
