from concurrent.futures import ThreadPoolExecutor
import pytest
from engine.budgets import DurableBudgetStore,BudgetStoreError

LIMITS={'max_stories':3,'max_duration_seconds':3600,'max_provider_invocations':3,'max_input_tokens':100,'max_output_tokens':30,'max_cost_microusd':1000}


def ledger(tmp_path):
    s=DurableBudgetStore(tmp_path/'state.sqlite','fixture')
    s.begin_session('session',LIMITS,4102444800)
    return s


def test_cumulative_reservation_survives_restart_and_duplicate_keys(tmp_path):
    s=ledger(tmp_path)
    for n in range(3):s.reserve_session_effect('session',str(n),stories=1,invocations=1,input_tokens=30,output_tokens=10,cost_microusd=100)
    restarted=DurableBudgetStore(s.database,'restarted')
    restarted.begin_session('session',LIMITS,4102444800)
    restarted.reserve_session_effect('session','0',stories=1,invocations=1,input_tokens=30,output_tokens=10,cost_microusd=100)
    assert restarted.session_snapshot('session')['stories']==3
    with pytest.raises(BudgetStoreError,match='exhausted'):restarted.reserve_session_effect('session','fourth',stories=1)
    with pytest.raises(BudgetStoreError,match='mutation'):restarted.begin_session('session',{**LIMITS,'max_stories':4},4102444800)


@pytest.mark.parametrize('column,value',[('input_tokens',101),('output_tokens',31),('cost_microusd',1001),('invocations',4)])
def test_each_cumulative_limit_is_fail_closed(tmp_path,column,value):
    s=ledger(tmp_path)
    with pytest.raises(BudgetStoreError,match='exhausted'):s.reserve_session_effect('session','effect',**{column:value})
    assert s.session_snapshot('session')[column]==0


def test_unknown_usage_is_not_zero_or_replayed(tmp_path):
    s=ledger(tmp_path);s.reserve_session_effect('session','provider',invocations=1,input_tokens=10,output_tokens=10)
    s.settle_session_effect('session','provider',input_tokens=None,output_tokens=None,cost_microusd=None,ambiguous=True)
    s=DurableBudgetStore(s.database,'restart')
    with pytest.raises(BudgetStoreError,match='reconciliation_required'):s.reserve_session_effect('session','another')
    assert s.session_snapshot('session')['invocations']==1


def test_expiry_cannot_be_reset_on_restart(tmp_path,monkeypatch):
    import engine.budgets as module
    monkeypatch.setattr(module.time,'time',lambda:100)
    s=DurableBudgetStore(tmp_path/'state.sqlite','fixture');s.begin_session('session',LIMITS,101)
    monkeypatch.setattr(module.time,'time',lambda:102)
    with pytest.raises(BudgetStoreError,match='expired'):s.reserve_session_effect('session','effect',stories=1)
    with pytest.raises(BudgetStoreError,match='mutation'):s.begin_session('session',LIMITS,200)


def test_concurrent_reservations_cannot_exceed_session_budget(tmp_path):
    s=ledger(tmp_path)
    def reserve(i):
        try:s.reserve_session_effect('session',str(i),stories=1);return True
        except BudgetStoreError:return False
    with ThreadPoolExecutor(max_workers=6) as pool:results=list(pool.map(reserve,range(12)))
    assert sum(results)==3
    assert s.session_snapshot('session')['stories']==3


def test_inflight_provider_exposure_remains_visible_after_restart(tmp_path):
    s=ledger(tmp_path);s.reserve_session_effect('session','provider:ambiguous',invocations=1,input_tokens=10,output_tokens=10)
    restarted=DurableBudgetStore(s.database,'restarted')
    assert restarted.session_snapshot('session')['pending_provider_effects']==['provider:ambiguous']
    assert restarted.session_snapshot('session')['invocations']==1


def test_gateway_enforces_session_budget_before_external_provider(tmp_path):
    from engine.budgets import session_budget_context
    from tests.test_ai_gateway import make_gateway,request
    s=DurableBudgetStore(tmp_path/'state.sqlite','fixture')
    s.begin_session('session',{**LIMITS,'max_provider_invocations':0},4102444800)
    gateway,adapter,_=make_gateway()
    token=session_budget_context.set((s,'session'))
    try:result=gateway.invoke(request(transport='cli'))
    finally:session_budget_context.reset(token)
    assert result.status=='denied'
    assert result.reason_code=='session_budget_exhausted:invocations'
    assert adapter.calls==[] and adapter.count_calls==[]


def test_session_cannot_enable_paid_transport_as_fallback(tmp_path):
    from engine.budgets import session_budget_context
    from tests.test_ai_gateway import make_gateway,request
    s=ledger(tmp_path);gateway,adapter,_=make_gateway()
    token=session_budget_context.set((s,'session'))
    try:result=gateway.invoke(request(transport='api'))
    finally:session_budget_context.reset(token)
    assert result.reason_code=='session_paid_fallback_prohibited'
    assert adapter.calls==[] and adapter.count_calls==[]
