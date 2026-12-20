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


@pytest.mark.parametrize('usage,adapter_error,expected_unknown,expected_status',[
    ({'input_tokens': 7, 'output_tokens': 5}, None, 0, 'succeeded'),
    ({'input_tokens': None, 'output_tokens': 5}, None, 1, 'failed'),
    ({'input_tokens': 101, 'output_tokens': 5}, None, 0, 'failed'),
    ({'input_tokens': 7, 'output_tokens': 31}, None, 0, 'failed'),
    ({'input_tokens': 7, 'output_tokens': 5, 'cost_amount': '0.01', 'cost_currency': 'USD'}, None, 1, 'failed'),
    ({}, TimeoutError('unknown provider outcome'), 1, 'failed'),
])
def test_subscription_session_settlement_preserves_cost_and_enforces_exposure(tmp_path, usage, adapter_error, expected_unknown, expected_status):
    import json
    from engine.budgets import session_budget_context
    from tests.test_ai_gateway import MockAdapter, make_gateway, request
    s=DurableBudgetStore(tmp_path/'state.sqlite','fixture')
    s.begin_session('session',{**LIMITS,'max_provider_invocations':1,'max_cost_microusd':0},4102444800)
    gateway,adapter,calls=make_gateway(MockAdapter({'output':{'answer':'ok'},'usage':usage},error=adapter_error))
    gateway._capabilities['mock']['models']['model-1'].update(billing_type='subscription',max_context_bytes=4096)
    req=request(transport='cli',budget={'max_invocations':1,'max_input_tokens':100,'max_output_tokens':30,
        'timeout_seconds':5,'max_retries':0,'max_local_context_bytes':2048})
    token=session_budget_context.set((s,'session'))
    try:
        result=gateway.invoke(req)
        replay=gateway.invoke(req)
        second=gateway.invoke({**req,'execution_id':'exec-2'})
    finally:session_budget_context.reset(token)
    assert result.status==expected_status
    assert len(adapter.calls)==1
    assert replay.status==second.status=='denied'
    assert s.session_snapshot('session')['invocations']==1
    assert s.session_snapshot('session')['unknown']==expected_unknown
    with s._connect() as connection:
        row=connection.execute('SELECT settled,actual_json FROM continuation_reservations WHERE session_id=? AND effect_key=?',('session','provider:exec-1')).fetchone()
    actual=json.loads(row['actual_json'])
    assert row['settled']==1 and actual['cost_microusd'] is None
    if result.reason_code=='session_known_budget_overrun':
        snapshot=s.session_snapshot('session')
        assert snapshot['accounting_state']=='known_overrun' and snapshot['known_overruns']
        assert actual['metered_exposure_microusd']==0 and not actual['ambiguous']
        with pytest.raises(BudgetStoreError,match='session_known_budget_overrun'):
            s.reserve_session_effect('session','non-provider-followup',stories=1)
    elif expected_unknown==0:
        assert actual['metered_exposure_microusd']==0 and actual['billing_type']=='subscription'
        assert result.usage['cost_amount'] is None and result.usage['cost_currency'] is None
        assert [e for k,e in calls if k=='usage' and e['status']=='succeeded'][0]['cost_amount'] is None
        s._session_check(s.session_snapshot('session'))
        s.reserve_session_effect('session','non-provider-followup',stories=1)
    else:
        with pytest.raises(BudgetStoreError,match='reconciliation_required'):
            s.reserve_session_effect('session','non-provider-followup',stories=1)


def test_subscription_settlement_cannot_relabel_metered_reservation(tmp_path):
    s=ledger(tmp_path)
    s.reserve_session_effect('session','provider:metered',invocations=1,input_tokens=10,output_tokens=10,cost_microusd=100)
    with pytest.raises(BudgetStoreError,match='subscription_settlement_invalid'):
        s.settle_session_effect('session','provider:metered',input_tokens=1,output_tokens=1,cost_microusd=None,subscription_no_metered_charge=True)
    assert s.session_snapshot('session')['pending_provider_effects']==['provider:metered']


def test_real_step101_reported_usage_is_a_known_breach_not_unknown(tmp_path):
    limits={**LIMITS,'max_input_tokens':32768,'max_output_tokens':8192,'max_cost_microusd':0}
    s=DurableBudgetStore(tmp_path/'state.sqlite','fixture');s.begin_session('session',limits,4102444800)
    s.reserve_session_effect('session','provider:step101',invocations=1,input_tokens=16384,output_tokens=4096)
    kwargs=dict(input_tokens=14722,output_tokens=6416,cost_microusd=None,subscription_no_metered_charge=True)
    s.settle_session_effect('session','provider:step101',**kwargs)
    s.settle_session_effect('session','provider:step101',**kwargs)
    view=s.session_snapshot('session')
    assert view['unknown']==0 and view['accounting_state']=='known_overrun'
    assert view['known_overruns']==[{'effect_key':'provider:step101','excess':{'output_tokens':2320}}]
    assert view['actual_reported']['input_tokens']==14722 and view['actual_reported']['output_tokens']==6416
    assert view['reserved_exposure']['output_tokens']==4096 and view['charged_exposure']['output_tokens']==6416
    # Simulate the legacy misclassified flag. Read-only projection must not rewrite it.
    with s._connect() as c:c.execute("UPDATE continuation_budgets SET unknown=1 WHERE session_id='session'")
    assert s.session_snapshot('session')['accounting_state']=='known_overrun'
    assert s.session_snapshot('session')['unknown']==1
    with pytest.raises(BudgetStoreError,match='known_budget_overrun'):
        s.reserve_session_effect('session','provider:next',invocations=1)
