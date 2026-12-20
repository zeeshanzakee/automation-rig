from concurrent.futures import ThreadPoolExecutor
import subprocess
import pytest
from engine.task_claims import acquire,release,read_claim,claim_ref

def git(repo,*args):return subprocess.run(['git','-C',str(repo),*args],check=True,capture_output=True,text=True).stdout.strip()

@pytest.fixture
def repositories(tmp_path):
    remote=tmp_path/'remote.git';remote.mkdir();git(remote,'init','--bare')
    a=tmp_path/'a';a.mkdir();git(a,'init');(a/'source').write_text('base')
    git(a,'add','.');git(a,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','initial');git(a,'remote','add','origin',str(remote));git(a,'push','origin','HEAD:refs/heads/main')
    b=tmp_path/'b';b.mkdir();git(b,'init');git(b,'remote','add','origin',str(remote));git(b,'fetch','origin','main');git(b,'checkout','-b','main','FETCH_HEAD')
    return a,b,remote

def test_concurrent_claims_have_one_winner(repositories):
    a,b,_=repositories
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(acquire,repo,'origin','RIG-0002.5',machine,'session','feature') for repo,machine in [(a,'machine-a'),(b,'machine-b')]]
        results=[f.result() for f in futures]
    assert sorted(r['status'] for r in results)==['acquired','already_claimed']
    winner=next(r for r in results if r['status']=='acquired')
    assert read_claim(a,'origin','RIG-0002.5')==winner['commit']
    assert release(a,'origin','RIG-0002.5','0'*40)['status']=='not_owner_or_changed'
    assert release(a,'origin','RIG-0002.5',winner['commit'])['status']=='released'
    second=acquire(b,'origin','RIG-0002.5','machine-b','next','feature')
    assert second['status']=='acquired'
    assert release(a,'origin','RIG-0002.5',winner['commit'])['status']=='not_owner_or_changed'
    assert read_claim(a,'origin','RIG-0002.5')==second['commit']

def test_remote_unavailable_never_falls_back(repositories):
    a,_,_=repositories;git(a,'remote','set-url','origin','/nonexistent/path')
    with pytest.raises(RuntimeError,match='remote_unavailable'):acquire(a,'origin','RIG-0002.5','m','s','f')

@pytest.mark.parametrize('name',['../x','a..b','x.lock','x.','-x'])
def test_invalid_claim_id(name):
    with pytest.raises(ValueError):claim_ref(name)

def test_session_recovers_only_exact_machine_and_session(repositories,tmp_path,monkeypatch):
    from engine.task_claims import acquire_for_session,inspect_claim
    a,b,_=repositories;state=tmp_path/'state';state.mkdir(mode=0o700)
    p=state/'machine-id';p.write_text('machine-a');p.chmod(0o600)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    cfg={'remote':'origin','machine_id':'machine-a'}
    one=acquire_for_session(a,cfg,'RIG-0002.5','session','feature')
    assert one['status']=='acquired'
    assert inspect_claim(b,'origin','RIG-0002.5')['commit']==one['commit']
    assert acquire_for_session(a,cfg,'RIG-0002.5','session','feature')['commit']==one['commit']
    assert acquire_for_session(a,cfg,'RIG-0002.5','another','feature')['status']=='already_claimed'
    with pytest.raises(ValueError,match='machine_identity_mismatch'):
        acquire_for_session(a,{**cfg,'machine_id':'machine-b'},'RIG-0002.5','session','feature')

def test_canonical_verified_story_not_reclaimed(repositories,tmp_path,monkeypatch):
    import json
    from engine.task_claims import acquire_for_session
    a,_,_=repositories
    (a/'rig-build').mkdir();(a/'rig-build/backlog.json').write_text(json.dumps({'items':[{'id':'RIG-0002.5','status':'verified'}]}))
    git(a,'add','.');git(a,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','publish completed task');git(a,'push','origin','HEAD:refs/heads/main')
    state=tmp_path/'state';state.mkdir(mode=0o700);p=state/'machine-id';p.write_text('machine-a');p.chmod(0o600)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    cfg={'remote':'origin','machine_id':'machine-a','canonical_ref':'refs/heads/main'}
    assert acquire_for_session(a,cfg,'RIG-0002.5','session','feature')['status']=='already_integrated'
    assert read_claim(a,'origin','RIG-0002.5') is None

def test_published_between_precheck_and_acquisition_is_not_dispatched(repositories,tmp_path,monkeypatch):
    import engine.task_claims as claims
    a,_,_=repositories
    state=tmp_path/'state';state.mkdir(mode=0o700);p=state/'machine-id';p.write_text('machine-a');p.chmod(0o600)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    statuses=iter(['proposed','verified'])
    monkeypatch.setattr(claims,'remote_story_status',lambda *_:next(statuses))
    cfg={'remote':'origin','machine_id':'machine-a','canonical_ref':'refs/heads/main'}
    assert claims.acquire_for_session(a,cfg,'RIG-0002.5','session','feature')['status']=='already_integrated'
    assert read_claim(a,'origin','RIG-0002.5') is None


def test_owner_transfer_claim_has_no_unclaimed_gap_and_preserves_history(repositories,tmp_path,monkeypatch):
    from engine.task_claims import transfer_claim, acquire_for_session, inspect_claim
    a,b,_=repositories
    state=tmp_path/'state';state.mkdir(mode=0o700);p=state/'machine-id';p.write_text('machine-a');p.chmod(0o600)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    task='RIG-0002.5';old=acquire(a,'origin',task,'machine-a','old','feature')
    args=dict(expected_commit=old['commit'],machine_id='machine-a',old_session_id='old',new_session_id='new',feature_branch='feature')
    assert transfer_claim(a,'origin',task,**{**args,'machine_id':'wrong'})['status']=='not_owner_or_changed'
    assert read_claim(a,'origin',task)==old['commit']
    result=transfer_claim(a,'origin',task,**args)
    assert result['status']=='transferred'
    assert git(a,'rev-parse',result['commit']+'^')==old['commit']
    assert inspect_claim(b,'origin',task)['session_id']=='new'
    assert read_claim(a,'origin',task)==result['commit']
    assert transfer_claim(a,'origin',task,**args)['status']=='not_owner_or_changed'
    assert release(a,'origin',task,old['commit'])['status']=='not_owner_or_changed'
    assert acquire_for_session(a,{'remote':'origin','machine_id':'machine-a'},task,'new','feature')['commit']==result['commit']
    assert acquire_for_session(a,{'remote':'origin','machine_id':'machine-a'},task,'old','feature')['status']=='already_claimed'


def test_concurrent_transfer_has_one_winner(repositories):
    from engine.task_claims import transfer_claim
    a,b,_=repositories;task='RIG-0002.5';old=acquire(a,'origin',task,'machine-a','old','feature')
    args=dict(expected_commit=old['commit'],machine_id='machine-a',old_session_id='old',feature_branch='feature')
    with ThreadPoolExecutor(2) as pool:
        calls=[pool.submit(transfer_claim,repo,'origin',task,new_session_id=sid,**args) for repo,sid in [(a,'new-a'),(b,'new-b')]]
        results=[f.result() for f in calls]
    winners=[r for r in results if r['status']=='transferred']
    assert len(winners)==1
    assert read_claim(a,'origin',task)==winners[0]['commit']
