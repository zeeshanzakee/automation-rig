from pathlib import Path
import shutil
import subprocess
import json
import os
import pytest
from engine.session_prepare import preview,write_preview,validate_pending_input
from engine.grants import envelope_fingerprint
from engine.backlog import flatten_items

ROOT=Path(__file__).resolve().parents[1]

def git(repo,*args):return subprocess.run(['git','-C',str(repo),*args],check=True,capture_output=True,text=True).stdout.strip()

@pytest.fixture
def checkouts(tmp_path,monkeypatch):
    workspace=tmp_path/'workspace';workspace.mkdir()
    primary=workspace/'primary';primary.mkdir()
    root=workspace/'controller'
    # Only committed/planned source inputs and local contracts are needed for this preview.
    for name in ['rig-build','governance','config','contracts','tools','agents','skills','workflows']:
        shutil.copytree(ROOT/name,primary/name,ignore=shutil.ignore_patterns('__pycache__','.venv'))
    # The fresh-story scenario must not inherit the live project's lifecycle.
    # Change ONLY the copied backlog in this disposable fixture, before Git
    # creates its controller/source worktrees. Keep the canonical task contract.
    backlog_path=primary/'rig-build/backlog.json'
    backlog=json.loads(backlog_path.read_text())
    matches=[item for item in flatten_items(backlog) if item['id']=='RIG-0002.5']
    assert len(matches)==1, 'fixture requires the canonical RIG-0002.5 contract'
    task=matches[0]
    task['status']='proposed'
    task['evidence_status']='not_run'
    for field in ('evidence_ref','implementation_evidence_ref'):
        task.pop(field,None)
    # The synthetic fresh story is not a commissioning exercise. Isolate
    # platform defects affecting it but requiring edits outside this story;
    # leave the real backlog and the in-scope defect/remediation tests intact.
    for item in flatten_items(backlog):
        record=item.get('defect_record') or {}
        if (task['id'] in record.get('affected_refs',[]) and task['id'] in item.get('related_backlog_refs',[])
                and not set(record['scope']).issubset(task['files_to_modify'])):
            assert len(record['affected_refs'])>1 and len(item['related_backlog_refs'])>1
            record['affected_refs'].remove(task['id'])
            item['related_backlog_refs'].remove(task['id'])
    backlog_path.write_text(json.dumps(backlog,indent=2)+'\n')
    shutil.copy2(ROOT/'AGENTS.md',primary/'AGENTS.md')
    (primary/'engine').mkdir();shutil.copy2(ROOT/'engine/vector.py',primary/'engine/vector.py')
    git(primary,'init');git(primary,'add','.');git(primary,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','base')
    git(primary,'worktree','add','-b','controller-fixture',str(root))
    source=workspace/'source';trees=workspace/'trees';trees.mkdir()
    git(root,'worktree','add','-b','integration-fixture',str(source))
    interpreter=tmp_path/'venv/bin/python';interpreter.parent.mkdir(parents=True);interpreter.write_text('fixture only');(interpreter.parent.parent/'pyvenv.cfg').write_text('fixture only')
    state=tmp_path/'state';monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    # Synthetic executable only: no CLI/provider invocation during preview.
    bindir=tmp_path/'bin';bindir.mkdir()
    target=bindir/'codex-fixture';target.write_text('#!/bin/sh\nexit 99\n');target.chmod(0o700)
    (bindir/'codex').symlink_to(target)
    monkeypatch.setenv('PATH',str(bindir)+os.pathsep+os.environ['PATH'])
    return root,source,workspace,trees,interpreter,state

def route(tid):return {'decision':'execute','task_id':tid,'agent_id':'idris','approval_required':False,'invocation_budget':{'max_input_tokens':1000,'max_output_tokens':200,'timeout_seconds':60},'selected':{'provider':'openai','model':'subscription-default','transport':'cli','billing':'subscription','max_input_tokens':1000,'max_output_tokens':200,'max_seconds':60}}

def test_real_canonical_preview_and_protected_write(checkouts):
    root,source,workspace,trees,interpreter,state=checkouts
    tid='RIG-0002.5'
    bundle=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:route(tid)},
                   session_id='fixture',author_name='Fixture',author_email='test@invalid',max_context_bytes=65536)
    parent=bundle['parent'];plan=bundle['plans'][tid]
    assert parent['task_allowlist']==[tid] and parent['limits']['max_provider_invocations']==1
    assert parent['approval_mode']=='envelope' and bundle['approvals_issued'] is False
    assert plan['input']['coding']['edit_scope']==['engine/knowledge/indexer.py','tests/test_knowledge.py']
    assert validate_pending_input(plan['input'],root,source,parent['initial_baseline_sha'])
    assert plan['input']['worktree']['baseline_sha']=='$session.baseline_sha'
    assert bundle['parent_approval']['envelope_fingerprint']==envelope_fingerprint(parent)
    assert not state.exists()
    ctx=bundle['coding_context_previews'][tid]
    assert 0 < ctx['cli_bytes'] <= ctx['gateway_bytes'] <= 65536
    assert {f['path']:f['kind'] for f in ctx['files']}['engine/vector.py']=='full'
    assert {f['path']:f['kind'] for f in ctx['files']}['rig-build/requirements/functional.json']=='linked_requirements'
    dest=write_preview(bundle,root)
    assert (dest/'session.json').stat().st_mode&0o077==0
    assert not (state/'state/approvals.db').exists()
    assert git(root,'status','--porcelain')=='' and git(source,'status','--porcelain')==''
    with pytest.raises(FileExistsError):write_preview(bundle,root)

def test_blocked_task_not_promoted(checkouts):
    root,source,workspace,trees,interpreter,state=checkouts
    with pytest.raises(ValueError,match='no_eligible_tasks_for_preview'):
        preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=['RIG-0002.6'],routing={'RIG-0002.6':route('RIG-0002.6')},author_name='Fixture',author_email='test@invalid',max_context_bytes=65536)
    assert not state.exists()


def test_preview_binds_cli_to_native_exact_process_guard(checkouts):
    from types import SimpleNamespace
    from engine.operation_authority import authorised_scope, operation_context, operation_scope
    from providers.codex_cli import build_exec_argv
    root,source,workspace,trees,interpreter,state=checkouts
    tid='RIG-0002.5'
    bundle=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:route(tid)},session_id='fixture',author_name='Fixture',author_email='test@invalid',max_context_bytes=65536)
    parent=bundle['parent'];child=bundle['plans'][tid]['task_envelope']
    cli=str(Path(shutil.which('codex')).resolve())
    assert cli in parent['approved_executables'] and cli in child['approved_executables']
    assert str(Path(shutil.which('codex'))) != cli
    candidate=trees/'fixture-0-candidate';candidate.mkdir()
    args=build_exec_argv(cli,candidate,'subscription-default','fixture-0:1')
    effect='continuation:fixture:story:'+tid
    owner=SimpleNamespace(current_step='implement',idempotency_key=effect+':native:implement')
    context={'parent':parent,'task':child,'task_id':tid,'effect':effect,
             'state_store':SimpleNamespace(get_execution=lambda _:owner),'source_root':str(source),
             'repo_root':str(root),'admission':lambda:None}
    resource={'resource':'process','workspace_id':'rig-build','executable':cli,'invocation':cli,'cwd':str(candidate),'argv':json.dumps(args[1:],separators=(',',':'))}
    token=operation_context.set({'tool_id':'ai.execute_coding_task','execution_id':'fixture-exec','step_id':'implement','idempotency_key':owner.idempotency_key})
    try:
        projected=operation_scope(parent,child,tid,'ai.execute_coding_task','process.execute')
        # Reproduce the old preview's Python/Git-only allowlist at the exact guard.
        approved=parent['approved_executables']
        parent['approved_executables']=[p for p in approved if p!=cli]
        with pytest.raises(ValueError,match='process_executable_not_approved'):
            authorised_scope(context,'development','improve_rig','process.execute',{'id':'ai.execute_coding_task'},resource)
        parent['approved_executables']=approved
        assert authorised_scope(context,'development','improve_rig','process.execute',{'id':'ai.execute_coding_task'},resource)==projected
        with pytest.raises(ValueError,match='process_executable_not_approved'):
            authorised_scope(context,'development','improve_rig','process.execute',{'id':'ai.execute_coding_task'},{**resource,'executable':str(root/'unapproved'),'invocation':str(root/'unapproved')})
    finally:operation_context.reset(token)


def test_preview_rejects_missing_cli_before_issuing_authority(checkouts,monkeypatch):
    root,source,workspace,trees,interpreter,state=checkouts
    original=shutil.which
    monkeypatch.setattr(shutil,'which',lambda name:None if name=='codex' else original(name))
    tid='RIG-0002.5'
    with pytest.raises(ValueError,match='approved_cli_executable_unavailable'):
        preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:route(tid)},author_name='Fixture',author_email='test@invalid',max_context_bytes=65536)
    assert not state.exists()


def test_preview_rejects_unmapped_mandatory_test_before_provider_authority(checkouts):
    root,source,workspace,trees,interpreter,state=checkouts
    tid='RIG-0002.5'
    p=root/'rig-build/requirements/test_specifications.json'
    data=json.loads(p.read_text())
    spec=next(s for s in data['items'] if s['id']=='TST-RIG-0002.5')
    assert all(c.get('pytest_node_id') for c in spec['cases'])
    del spec['cases'][0]['pytest_node_id']
    p.write_text(json.dumps(data,indent=2)+'\n')
    git(root,'add',str(p.relative_to(root)))
    git(root,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','fixture-only missing test mapping')
    git(source,'merge','--ff-only',git(root,'rev-parse','HEAD'))
    with pytest.raises(ValueError,match='mandatory_test_mapping_missing:'+tid):
        preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:route(tid)},author_name='Fixture',author_email='test@invalid',max_context_bytes=65536)
    assert not state.exists()


def test_preview_rejects_incomplete_context_budget(checkouts):
    root,source,workspace,trees,interpreter,state=checkouts
    tid='RIG-0002.5'
    with pytest.raises(ValueError,match='coding_context_budget_exceeded'):
        preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:route(tid)},author_name='Fixture',author_email='test@invalid',max_context_bytes=1024)
    assert not state.exists()


@pytest.mark.parametrize('kind', ['untracked','symlink','sensitive','traversal'])
def test_context_rejects_unapproved_source_material(checkouts,kind):
    from engine.self_build import build_coding_context
    from engine.planning import load_planning_baseline
    from engine.backlog import flatten_items
    root,source,*_=checkouts
    baseline=load_planning_baseline(root)
    task=next(t for t in flatten_items(baseline.backlog) if t['id']=='RIG-0002.5')
    name='engine/extra.py'
    p=source/name
    if kind=='untracked':p.write_text('untracked private content')
    elif kind=='symlink':
        p.symlink_to('/not-a-source-file')
    elif kind=='sensitive':
        name='engine/credentials.json';(source/name).write_text('{}')
    else:name='../outside.py'
    if kind in ('symlink','sensitive'):
        git(source,'add',name);git(source,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','fixture')
    task={**task,'files_to_read':[*task['files_to_read'],name]}
    with pytest.raises(ValueError,match='coding_context_(required_source_missing|nonregular_source|path_invalid)'):
        build_coding_context(task,baseline,task['files_to_modify'],['tests/test_knowledge.py'],source,git(source,'rev-parse','HEAD'),{'reason':'Fixture','budget':{'max_local_context_bytes':32768}})


def test_committed_remediation_context_preserves_original_contract(checkouts):
    from dataclasses import replace
    from engine.planning import load_planning_baseline
    from engine.backlog import flatten_items
    from engine.self_build import build_coding_context
    root,source,*_=checkouts
    baseline=load_planning_baseline(root)
    task=next(t for t in flatten_items(baseline.backlog) if t['id']=='RIG-0002.5')
    scope=task['files_to_modify']
    record={'severity':'S2','priority':'P0','signature':'Lost replacement after rebuild',
        'scope':scope,'affected_refs':[task['id']],'evidence_refs':['urn:sha256:'+'a'*64],
        'impact':'False success','reproduction':'Simulate dropped replacement',
        'disposition':'open','risk_acceptance':None,
        'history':[{'at':'2026-01-01T00:00:00Z','action':'register','note':'fixture','evidence_ref':'urn:sha256:'+'a'*64}],
        'remediation_requirements':['Verify persisted document and embedding']}
    finding={'id':'RIG-0002.999','classification':'defect','related_backlog_refs':[task['id']], 'defect_record':record}
    updated=replace(baseline,backlog={**baseline.backlog,'items':[*baseline.backlog['items'],finding]})
    # Seed the exact editable preimages, not an empty implementation.
    for name in scope:
        path=source/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('# existing fixture implementation\n')
    git(source,'add',*scope);git(source,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','seed')
    sha=git(source,'rev-parse','HEAD')
    coding={'reason':'Fixture','budget':{'max_local_context_bytes':65536}}
    prompt,preview_info=build_coding_context(task,updated,scope,['tests/test_knowledge.py'],source,sha,coding)
    data=json.loads(prompt)
    assert data['acceptance_criteria']==task['acceptance_criteria']
    projected={f['id']:f for f in data['independent_defect_findings']}
    assert projected[finding['id']]['remediation_requirements']==record['remediation_requirements']
    assert all(f['sha256'] and f['kind']=='full' for f in preview_info['files'] if f['path'] in scope)
    record['scope']=['engine/other.py']
    with pytest.raises(ValueError,match='coding_context_defect_scope_mismatch'):
        build_coding_context(task,updated,scope,['tests/test_knowledge.py'],source,sha,coding)
    record['disposition']='closed'
    prompt,_=build_coding_context(task,updated,scope,['tests/test_knowledge.py'],source,sha,coding)
    assert finding['id'] not in {f['id'] for f in json.loads(prompt).get('independent_defect_findings',[])}


def test_machine_policy_bound_to_reviewed_plan_and_approval(checkouts):
    from engine.machine_policy import change, resolve, inspect
    from engine.operator_session import validate_envelope
    from tools.ai.execute_coding_task import PROPOSAL_SCHEMA
    root,source,workspace,trees,interpreter,state=checkouts
    tid='RIG-0002.5'
    selected=route(tid)
    def prepare():
        return preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],
                       routing={tid:selected},session_id='fixture',author_name='Fixture',
                       author_email='test@invalid',max_context_bytes=65536)
    def update(action,data):
        review=change(root,action,data)
        change(root,action,data,review['digest'])
    old=prepare()
    from engine.operational_commission import route_stories
    from engine.model_routing import Model
    from dataclasses import asdict
    model=Model('luna','openai','subscription-default','cli','subscription',('coding',),1000,200,60,True,True)
    state.mkdir(mode=0o700)
    inventory=state/'model-inventory.json'
    inventory.write_text(json.dumps([asdict(model)]))
    inventory.chmod(0o600)
    update('setup',{'agents':{'idris':120}})
    with pytest.raises(ValueError,match='machine_coding_route_changed'):
        prepare()  # Incomplete route with otherwise valid model and budget.
    task=next(t for t in flatten_items(json.loads((root/'rig-build/backlog.json').read_text())) if t['id']==tid)
    selected=route_stories([task],json.loads((root/'config/model-routing.json').read_text()),
                           (model,),input_tokens=1000,output_tokens=200,seconds=60)[tid]
    selected['complexity_tier']='C3'
    with pytest.raises(ValueError,match='machine_coding_route_changed'):
        prepare()
    selected['complexity_tier']='C0'
    with pytest.raises(ValueError,match='machine_policy_changed'):
        validate_envelope(old['parent'],root)
    bundle=prepare()
    profile=resolve(root)
    for envelope in [bundle['parent'],bundle['plans'][tid]['task_envelope']]:
        assert envelope['machine_policy_fingerprint']==profile['fingerprint']
        assert validate_envelope(envelope,root)==envelope
    report=bundle['coding_context_previews'][tid]
    schema_bytes=len(json.dumps(PROPOSAL_SCHEMA,separators=(',',':')).encode('utf-8'))
    assert report['cli_with_schema_bytes']==report['cli_bytes']+schema_bytes<=report['limit_bytes']
    write_preview(bundle,root)
    assert inspect(root)['sessions'][0]['state']=='requires_authority_check'
    update('set',{'tasks':{tid:59}})
    with pytest.raises(ValueError,match='machine_policy_changed'):
        validate_envelope(bundle['parent'],root)
    assert inspect(root)['sessions'][0]['state']=='invalid_or_changed'
    with pytest.raises(ValueError,match='machine_invocation_timeout_exceeded'):
        prepare()
    assert not (state/'state/approvals.db').exists()
