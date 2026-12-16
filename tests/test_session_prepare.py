from pathlib import Path
import shutil
import subprocess
import json
import pytest
from engine.session_prepare import preview,write_preview,validate_pending_input
from engine.grants import envelope_fingerprint

ROOT=Path(__file__).resolve().parents[1]

def git(repo,*args):return subprocess.run(['git','-C',str(repo),*args],check=True,capture_output=True,text=True).stdout.strip()

@pytest.fixture
def checkouts(tmp_path,monkeypatch):
    root=tmp_path/'controller';root.mkdir()
    # Only committed/planned source inputs and local contracts are needed for this preview.
    for name in ['rig-build','governance','config','contracts','tools','agents','skills','workflows']:
        shutil.copytree(ROOT/name,root/name,ignore=shutil.ignore_patterns('__pycache__','.venv'))
    git(root,'init');git(root,'add','.');git(root,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','base')
    workspace=tmp_path/'workspace';workspace.mkdir();source=workspace/'source';trees=workspace/'trees';trees.mkdir()
    git(root,'worktree','add','-b','integration-fixture',str(source))
    interpreter=tmp_path/'venv/bin/python';interpreter.parent.mkdir(parents=True);interpreter.write_text('fixture only');(interpreter.parent.parent/'pyvenv.cfg').write_text('fixture only')
    state=tmp_path/'state';monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    return root,source,workspace,trees,interpreter,state

def route(tid):return {'decision':'execute','task_id':tid,'agent_id':'idris','approval_required':False,'invocation_budget':{'max_input_tokens':1000,'max_output_tokens':200,'timeout_seconds':60},'selected':{'provider':'openai','model':'subscription-default','transport':'cli','billing':'subscription','max_input_tokens':1000,'max_output_tokens':200,'max_seconds':60}}

def test_real_canonical_preview_and_protected_write(checkouts):
    root,source,workspace,trees,interpreter,state=checkouts
    tid='RIG-0002.5'
    bundle=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:route(tid)},
                   session_id='fixture',author_name='Fixture',author_email='test@invalid',max_context_bytes=1024)
    parent=bundle['parent'];plan=bundle['plans'][tid]
    assert parent['task_allowlist']==[tid] and parent['limits']['max_provider_invocations']==1
    assert parent['approval_mode']=='envelope' and bundle['approvals_issued'] is False
    assert plan['input']['coding']['edit_scope']==['engine/knowledge/indexer.py','tests/test_knowledge.py']
    assert validate_pending_input(plan['input'],root,source,parent['initial_baseline_sha'])
    assert plan['input']['worktree']['baseline_sha']=='$session.baseline_sha'
    assert bundle['parent_approval']['envelope_fingerprint']==envelope_fingerprint(parent)
    assert not state.exists()
    dest=write_preview(bundle,root)
    assert (dest/'session.json').stat().st_mode&0o077==0
    assert not (state/'state/approvals.db').exists()
    assert git(root,'status','--porcelain')=='' and git(source,'status','--porcelain')==''
    with pytest.raises(FileExistsError):write_preview(bundle,root)

def test_blocked_task_not_promoted(checkouts):
    root,source,workspace,trees,interpreter,state=checkouts
    with pytest.raises(ValueError,match='no_eligible_tasks_for_preview'):
        preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=['RIG-0002.6'],routing={'RIG-0002.6':route('RIG-0002.6')},author_name='Fixture',author_email='test@invalid',max_context_bytes=1024)
    assert not state.exists()
