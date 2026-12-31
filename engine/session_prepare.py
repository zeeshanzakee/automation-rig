"""Generate finite native engineering plans for owner review, without issuing authority."""
from __future__ import annotations
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from uuid import uuid4
from jsonschema import Draft202012Validator
from engine.dependency_queue import goal_candidates
from engine.evidence import source_fingerprint
from engine.git_source_identity import verify_checkout
from engine.operation_authority import POLICY, operation_scope
from engine.planning import load_planning_baseline, evaluate_definition_of_ready
from engine.delivery import order_candidates,load_priority_groups,_release_sequence
from engine.runtime_paths import shared_state_root
from engine.operator_session import validate_envelope, approval_preview
from engine.workflow import _contract_schemas,_contract_registry

CATALOG=(('intake','adam.intake',('request.parse','request.classify','request.check_completeness','workspace.discover','workspace.resolve','schema.validate')),
 ('delivery','david.plan_next',('delivery.select_next',)),
 ('delivery','improve_rig',('delivery.activate_story','delivery.refine_source','git.worktree','environment.provision_interpreter','delivery.reconcile_story')),
 ('development','improve_rig',('ai.execute_coding_task','git.stage','git.commit','git.merge')),
 ('testing','improve_rig',('testing.run',)),('quality','improve_rig',('quality.evaluate_rules','quality.prepare_review',)),
 ('operator_runtime','registered_workflow_runtime',('process.execute',)))


def validate_pending_input(payload, root, source, baseline):
    """Validate resolved native schema using only local contracts, without mutating plan."""
    try:
        v=json.loads(json.dumps(payload))
        if v.get('source_root')=='$session.source_root':v['source_root']=str(source)
        for field in ('worktree','integration'):
            if v[field].get('baseline_sha')=='$session.baseline_sha':v[field]['baseline_sha']=baseline
        schemas=_contract_schemas(Path(root))
        schema=schemas['https://automation-rig.local/contracts/engineering-story-input.v1.schema.json']
        return Draft202012Validator(schema,registry=_contract_registry(schemas)).is_valid(v)
    except (ValueError,TypeError,KeyError,AttributeError):return False


def _git(repo,*args):return subprocess.run(['git','-C',str(repo),*args],capture_output=True,text=True,check=True,timeout=30).stdout.strip()


def _private_write(path, data):
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())


def check_test_mappings(baseline, task):
    tid=task['id']
    # The retained-test gate requires exact passing pytest node identities.
    # Decline a plan before spending its provider budget if they are missing.
    refs=task.get('test_refs',[])
    if not isinstance(refs,list) or not all(isinstance(r,str) for r in refs) or len(set(refs))!=len(refs):
        raise ValueError('duplicate_or_invalid_test_ref:'+tid)
    spec_ids=set(refs)
    specs=[s for s in baseline.test_specifications['items'] if s['id'] in spec_ids]
    if (not spec_ids or len(specs)!=len(spec_ids) or any(
        s.get('backlog_ref')!=tid or not s.get('cases') or any(
            c.get('verification_mode','automated')!='automated'
            or c.get('execution_kind') not in (None,"full_regression")
            or not isinstance(c.get('pytest_node_id'),str)
            or '::' not in c['pytest_node_id'] for c in s['cases']) for s in specs)):
        raise ValueError('mandatory_test_mapping_missing:'+tid)


def preview(root, source, workspace, trees, interpreter, *, milestone, task_ids, routing, duration=3600,
            priority_ref=None, remote=None, standalone=False, canonical_ref='refs/heads/main', session_id=None, author_name, author_email, max_context_bytes, external_commit=None, rework=None, rework_recovery=None):
    """Build an exact finite preview. Routing decisions are not provider approvals.

    `routing` is a task-id keyed selection from the owner-reviewed MRE output;
    actual model, limits and transport are independently checked against config.
    No source change, transition, runtime grant or provider invocation occurs.
    """
    root=Path(root).resolve(strict=True);source=Path(source).resolve(strict=True)
    workspace=Path(workspace).resolve(strict=True);trees=Path(trees).resolve(strict=True)
    interpreter=Path(interpreter).absolute()
    if root==source or not source.is_relative_to(workspace) or not trees.is_relative_to(workspace) or root.is_relative_to(trees) or trees.is_relative_to(root) or source.name.lower() in {'main','stable','rig-stable'}:
        raise ValueError('isolated_workspace_required')
    controller=_git(root,'rev-parse','HEAD');baseline_sha=_git(source,'rev-parse','HEAD')
    if not verify_checkout(root,controller) or not verify_checkout(source,baseline_sha):raise ValueError('clean_committed_checkouts_required')
    if _git(root,'rev-parse','--path-format=absolute','--git-common-dir')!=_git(source,'rev-parse','--path-format=absolute','--git-common-dir'):
        raise ValueError('source_must_share_controller_git_objects')
    cfg=interpreter.parent.parent/'pyvenv.cfg'
    if not interpreter.is_file() or not cfg.is_file():raise ValueError('approved_virtualenv_required')
    if not 1<=duration<=172800 or not 1<=len(task_ids)<=100 or len(set(task_ids))!=len(task_ids):raise ValueError('invalid_finite_session_limits')
    sid=session_id or uuid4().hex
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',sid):raise ValueError('invalid_session_id')
    if external_commit is None:
        from engine.candidate_isolation import check_protected_roots
        from engine.machine_policy import host_reference, AUTH
        check_protected_roots(root, (shared_state_root(root),), candidate=trees/(sid+'-0-candidate'),
                              authentication_home=host_reference(root, AUTH))
    baseline=load_planning_baseline(source)
    readiness={tid:evaluate_definition_of_ready(baseline,tid,source) for tid in task_ids}
    eligible,deferred=goal_candidates(dict(baseline.backlog),task_ids,readiness,milestone)
    eligible_ids={task['id'] for task in eligible}
    blocked={tid:asdict(result) for tid,result in readiness.items() if tid not in eligible_ids}
    ranked=order_candidates(eligible,load_priority_groups(source),_release_sequence(baseline))
    if not ranked:raise ValueError('no_eligible_tasks_for_preview')
    milestones=list(dict.fromkeys(task['milestone_ref'] for task in ranked))
    if external_commit is not None and (len(task_ids)!=1 or len(ranked)!=1 or deferred):
        raise ValueError('external_change_requires_one_currently_eligible_story')
    manifests={m['id']:m for p in root.glob('tools/*/manifests/*.json') for m in [json.loads(p.read_text())]}
    config=json.loads((root/'config/providers.json').read_text())
    # Native CLI generation passes an exact canonical executable to the live
    # process guard. Bind that configured executable into the reviewed envelope
    # now, not after an invocation budget has already been reserved.
    executables=[str(interpreter.resolve()),str(Path(shutil.which('git')).resolve())]
    if external_commit is None:
        cli_config=config.get('providers',{}).get('openai',{}).get('transports',{}).get('cli',{})
        cli_name=cli_config.get('executable','codex')
        cli_path=shutil.which(cli_name) if isinstance(cli_name,str) and cli_name else None
        if not cli_path:
            raise ValueError('approved_cli_executable_unavailable')
        cli=Path(cli_path).resolve(strict=True)
        if (not cli.is_file() or not os.access(cli,os.X_OK)
                or cli.name.casefold() in {'sh','bash','zsh','fish','pwsh','powershell'}
                or any(cli.is_relative_to(p) for p in (root,source,trees))):
            raise ValueError('approved_cli_executable_invalid')
        # This native implementation supports the existing one-invocation CLI path only.
        executables.append(str(cli))
    if rework is not None and (external_commit is not None or len(task_ids)!=1 or len(ranked)!=1 or deferred or not remote):
        raise ValueError('rework_single_coordinated_story_required')
    if rework_recovery is not None and (external_commit is None or rework is not None or not remote):
        raise ValueError('rework_recovery_external_coordinated_plan_required')
    plans_dir=shared_state_root(root)/'plans'/sid
    common={'workspace_id':'rig-build','source_fingerprint':source_fingerprint(root)['digest'],'target_fingerprint':source_fingerprint(source)['digest'],
      'controller_commit':controller,'initial_baseline_sha':baseline_sha,'expires_at':(datetime.now(timezone.utc)+timedelta(seconds=duration)).isoformat(),
      'workspace_root':str(workspace),'worktree_root':str(trees),'milestone_allowlist':milestones,
      'operation_authority':POLICY,'approved_executables':list(dict.fromkeys(executables)),
      'stop_conditions':['expiry','revocation','invalid_evidence'],'approval_mode':'envelope'}
    from engine.machine_policy import resolve, check_budget
    local_policy=resolve(root)
    if local_policy:
        common['machine_policy_fingerprint']=local_policy['fingerprint']
    parent={**common,'session_id':sid,'authority_role':'session','task_allowlist':[t['id'] for t in ranked],
            'execution_plans':{},'capabilities':[],'continue_independent_when_blocked':True}
    if priority_ref:parent['live_priority_ref']=priority_ref
    if remote is None and not standalone and 'origin' in _git(root,'remote').splitlines():remote='origin'
    if remote:
        machine_file=shared_state_root(root)/'machine-id'
        if machine_file.is_symlink() or machine_file.stat().st_mode&0o077:raise ValueError('private_machine_identity_required')
        parent['coordination']={'remote':remote,'machine_id':machine_file.read_text().strip(),'canonical_ref':canonical_ref}
    def cap(principal,wf,perm,scope,activation='session'):
        value={'principal':principal,'workflow':wf,'permission':perm,'scope':scope,'effect':'allow','activation':activation,'approval_ref':f'{sid}-cap-{len(parent["capabilities"])}'}
        parent['capabilities'].append(value);return value
    session_scope={'resource':'continuation_session','workspace_id':'rig-build','session_id':sid,'source_root':str(source)}
    for perm in ('process.execute','process.cancel','monitoring.read'):cap('operator_runtime','registered_workflow_runtime',perm,session_scope)
    plans={};provider_previews={};context_previews={};total_in=total_out=0
    for index,task in enumerate(ranked):
        tid=task['id'];suffix=f'{sid}-{index}'
        from engine.external_change import compile_change, ZERO_BUDGET
        external=None
        if external_commit is not None:
            external=compile_change(source,baseline_sha,external_commit,task['files_to_modify'])
            provider,model,coding_budget='external','git',dict(ZERO_BUDGET)
        else:
            r=routing.get(tid,{})
            if r.get('decision')!='execute' or r.get('approval_required') or r.get('task_id')!=tid or r.get('agent_id')!='idris':raise ValueError('reviewed_development_route_required:'+tid)
            m=r['selected'];provider=m['provider'];model=m['model']
            spec=config['providers'].get(provider,{})
            limits=spec.get('models',{}).get(model,{})
            if provider!='openai' or m['transport']!='cli' or m['billing']!='subscription' or not spec.get('enabled') or not spec.get('transports',{}).get('cli',{}).get('enabled') or not limits or limits.get('requires_separate_authorization'):
                raise ValueError('native_cli_route_unavailable:'+tid)
            requested=r.get('invocation_budget',{})
            if set(requested)!={'max_input_tokens','max_output_tokens','timeout_seconds'} or any(type(v) is not int or v<1 for v in requested.values()):raise ValueError('exact_route_budget_required:'+tid)
            coding_budget={'max_invocations':1,'max_input_tokens':min(requested['max_input_tokens'],m['max_input_tokens'],limits['max_input_tokens']),
                           'max_output_tokens':min(requested['max_output_tokens'],m['max_output_tokens'],limits['max_output_tokens']),
                           'timeout_seconds':min(requested['timeout_seconds'],m['max_seconds'],limits.get('max_timeout_seconds',600),duration),
                           'max_retries':0,'max_local_context_bytes':min(max_context_bytes,limits.get('max_context_bytes',max_context_bytes),config['budget_policy']['max_cli_context_bytes'])}
            if any(v<1 for k,v in coding_budget.items() if k!='max_retries') or any(coding_budget[k]!=v for k,v in requested.items()):raise ValueError('invalid_provider_budget')
            check_budget(local_policy,'idris',model,tid,coding_budget,session_remaining=duration)
            if local_policy:
                from engine.machine_policy import verify_coding_route
                verify_coding_route(root,task,r)
            total_in+=coding_budget['max_input_tokens'];total_out+=coding_budget['max_output_tokens']
        edit_scope=[c['path'] for c in external['changes']] if external else task.get('files_to_modify',[])
        if not edit_scope or any(not isinstance(p,str) or PurePosixPath(p).is_absolute() or '..' in PurePosixPath(p).parts for p in edit_scope):raise ValueError('invalid_canonical_edit_scope')
        if not any(p.startswith('tests/') and p.endswith('.py') for p in task.get('files_to_read',[])+edit_scope):raise ValueError('canonical_test_scope_required')
        check_test_mappings(baseline,task)
        child={**common,'session_id':suffix,'authority_role':'task','task_allowlist':[tid],'capabilities':[]}
        for role,wf,tools in CATALOG:
            for tool in tools:
                if manifests[tool]['status']!='active':raise ValueError('registered_tool_inactive:'+tool)
                for perm in manifests[tool]['permissions']:
                    if tool=='testing.run' and perm=='network.local':
                        from engine.test_network import profile
                        if profile(tid) is None:continue
                    if external and tool=='ai.execute_coding_task' and perm not in {'filesystem.read','filesystem.write','filesystem.create'}:continue
                    c=cap(role,wf,perm,operation_scope(parent,child,tid,tool,perm),'task')
                    child['capabilities'].append({**c,'approval_ref':f'{suffix}-cap-{len(child["capabilities"])}'})
        for perm in manifests['delivery.refine_source']['permissions']:
            cap('delivery','david.refine_session',perm,operation_scope(parent,parent,tid,'delivery.refine_source',perm))
        candidate=trees/f'{suffix}-candidate';integration=trees/f'{suffix}-integration'
        if candidate.exists() or integration.exists():raise ValueError('worktree_target_exists')
        wt={'workspace_id':'rig-build','workspace_type':'implementation','backlog_id':tid,'workspace_root':str(workspace),
            'repository_path':str(source),'worktree_root':str(trees),'target_path':str(candidate),'baseline_sha':'$session.baseline_sha'}
        coding={'execution_id':suffix,'provider':provider,'model':model,'reason':'Owner-reviewed external Git commit' if external else 'Owner-reviewed deterministic model route',
                'approval_id':f'{suffix}-external' if external else f'{suffix}-provider','cancellation_token':suffix,'edit_scope':edit_scope,'transport_mode':'cli_only',
                'budget':coding_budget,'deterministic_edit':external}
        if rework is not None:
            coding['rework']=rework
            wt['workspace_type']='implementation-'+sid
        if rework_recovery is not None:
            coding['rework_recovery']=rework_recovery
            wt['workspace_type']='implementation-'+sid
        from engine.self_build import build_coding_context
        targets=sorted({p for field in ('files_to_read','files_to_modify') for p in task.get(field,[])
                        if p.startswith('tests/') and p.endswith('.py')})
        if external:
            context_previews[tid]={'status':'external_git_zero_provider','baseline_commit':external['baseline_commit'],
                                   'origin_commit':external['origin_commit'],'changed_files':edit_scope,
                                   'provider_prompt_bytes':0,'external_token_usage':None}
        elif tid in deferred:
            context_previews[tid]={'status':'deferred_until_dependencies_verified',
                                   'dependencies':deferred[tid]}
        else:
            _,context_previews[tid]=build_coding_context(task,load_planning_baseline(root),edit_scope,targets,
                source,baseline_sha,coding)
        payload={'request':{'request_id':suffix,'intent':'rig_build','workspace_id':'rig-build'},'worktree':wt,
                 'integration':{**wt,'workspace_type':'integration-'+sid if rework is not None or rework_recovery is not None else 'integration','target_path':str(integration)},'coding':coding,'source_root':'$session.source_root',
                 'milestone_id':task['milestone_ref'],'author_name':author_name,'author_email':author_email,
                 'interpreter_provision':{'approved_interpreter':str(interpreter),'expected_config_sha256':hashlib.sha256(cfg.read_bytes()).hexdigest()},
                 'max_ai_invocations':0 if external else 1,'decisions_ref':f'rig-build/builds/{tid.split(".")[0]}/evidence/{suffix}-decisions.json','approval_wait_seconds':0}
        if not validate_pending_input(payload,root,source,baseline_sha):raise ValueError('native_input_contract_invalid:'+tid)
        plan={'workflow_id':'engineering_story','input':payload,'next_source_root':str(integration),'task_envelope':child,'provisioning_approval_ref':f'{suffix}-install'}
        plans[tid]=plan
        if not external:provider_previews[tid]={'approval_ref':coding['approval_id'],'principal':'development','action':'ai.execute_coding',
            'resource':{'execution_id':suffix,'provider':provider,'model':model,'workflow_id':'improve_rig','workspace_id':'rig-build','task_id':tid,
                        'edit_scope':json.dumps(edit_scope,separators=(',',':')),'transport':'cli','budget':json.dumps(coding_budget,sort_keys=True,separators=(',',':'))}}
        path=plans_dir/f'{tid}.json';cap('operator_runtime','registered_workflow_runtime','approval.read',{'resource':'execution_plan','workspace_id':'rig-build','task_id':tid,'path':str(path)})
    parent['limits']={'max_stories':len(ranked),'max_duration_seconds':duration,'max_provider_invocations':len(provider_previews),'max_input_tokens':total_in,'max_output_tokens':total_out,'max_cost_microusd':0,'paid_api_fallback':False,'max_retries':0}
    for tid,plan in plans.items():
        child=plan['task_envelope'];budget=plan['input']['coding']['budget']
        child['limits']={**parent['limits'],'max_stories':1,'max_provider_invocations':budget['max_invocations'],'max_input_tokens':budget['max_input_tokens'],'max_output_tokens':budget['max_output_tokens']}
        validate_envelope(child,root)
        content=(json.dumps(plan,indent=2)+'\n').encode();parent['execution_plans'][tid]={'path':str(plans_dir/f'{tid}.json'),'sha256':hashlib.sha256(content).hexdigest()}
    for src in [str(source)]+[p['next_source_root'] for p in plans.values()]:
        for perm in manifests['delivery.select_next']['permissions']:
            scope={'resource':'backlog' if perm=='backlog.read' else 'delivery','workspace_id':'rig-build','source_root':src}
            if perm=='delivery.plan':
                for selected in milestones:
                    cap('delivery','david.plan_next',perm,{**scope,'milestone_id':selected})
            else:
                cap('delivery','david.plan_next',perm,scope)
    validate_envelope(parent,root)
    return {'status':'preview','parent':parent,'plans':plans,'provider_approval_previews':provider_previews,'coding_context_previews':context_previews,'readiness_blockers':blocked,'deferred_dependencies':deferred,'parent_approval':approval_preview(parent,root),
            'child_approvals':{tid:approval_preview(p['task_envelope'],root) for tid,p in plans.items()},'approvals_issued':False}


def write_preview(bundle,root):
    root=Path(root).resolve();state=shared_state_root(root);parent=bundle['parent'];base=state/'plans';folder=base/parent['session_id']
    validate_envelope(parent,root)
    for p in (state,base):
        if p.is_symlink():raise ValueError('protected_plan_directory_required')
        p.mkdir(mode=0o700,parents=True,exist_ok=True)
        if p.stat().st_mode&0o077:raise ValueError('protected_plan_directory_required')
    folder.mkdir(mode=0o700,exist_ok=False)
    for tid,plan in bundle['plans'].items():
        data=(json.dumps(plan,indent=2)+'\n').encode();desc=parent['execution_plans'][tid]
        if Path(desc['path'])!=folder/f'{tid}.json' or hashlib.sha256(data).hexdigest()!=desc['sha256']:raise ValueError('plan_preview_changed')
        _private_write(Path(desc['path']),data)
        _private_write(folder/f'{tid}-envelope.json',(json.dumps(plan['task_envelope'],indent=2)+'\n').encode())
    _private_write(folder/'session.json',(json.dumps(parent,indent=2)+'\n').encode())
    _private_write(folder/'preview.json',(json.dumps(bundle,indent=2)+'\n').encode())
    return folder


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('source','workspace','trees','interpreter'):p.add_argument('--'+key,type=Path,required=True)
    route=p.add_mutually_exclusive_group(required=True);route.add_argument('--routing',type=Path);route.add_argument('--external-commit')
    p.add_argument('--milestone',required=True);p.add_argument('--task',action='append',required=True)
    p.add_argument('--author-name',required=True);p.add_argument('--author-email',required=True)
    p.add_argument('--duration',type=int,default=3600);p.add_argument('--max-context-bytes',type=int,required=True)
    p.add_argument('--priority-ref');mode=p.add_mutually_exclusive_group();mode.add_argument('--remote');mode.add_argument('--standalone',action='store_true');p.add_argument('--canonical-ref',default='refs/heads/main');p.add_argument('--write',action='store_true');a=p.parse_args(argv)
    root=Path(__file__).resolve().parents[1]
    try:
        b=preview(root,a.source,a.workspace,a.trees,a.interpreter,milestone=a.milestone,task_ids=a.task,routing=json.loads(a.routing.read_text()) if a.routing else {},external_commit=a.external_commit,
                  duration=a.duration,priority_ref=a.priority_ref,remote=a.remote,standalone=a.standalone,canonical_ref=a.canonical_ref,author_name=a.author_name,author_email=a.author_email,max_context_bytes=a.max_context_bytes)
        if a.write:print(json.dumps({'status':'preview_written','path':str(write_preview(b,root)),'approvals_issued':False}))
        else:print(json.dumps(b,indent=2))
        return 0
    except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        print(json.dumps({'status':'blocked','reason':str(exc) if isinstance(exc,ValueError) else type(exc).__name__}));return 2

if __name__=='__main__':raise SystemExit(main())
