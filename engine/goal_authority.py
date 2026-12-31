"""Owner-only batch approval for an exact, finite native preview.

No independent quality, merge, acceptance, release or runtime grant is issued.
The human explicitly approves the existing parent identity; frozen child plan
descriptors already bind every child and provider resource to that identity.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from engine.approvals import ApprovalStore
from engine.git_source_identity import verify_checkout
from engine.runtime_paths import shared_state_root, shared_state_database


def _require(value, reason):
    if not value:
        raise ValueError(reason)


def _read(path):
    _require(path.is_file() and not path.is_symlink() and path.resolve()==path
             and not path.stat().st_mode & 0o077, 'private_plan_file_required')
    return path.read_bytes()


def _ident(cap):
    return json.dumps({k:v for k,v in cap.items() if k!='approval_ref'},sort_keys=True)


def approval_records(path, owner, root):
    """Validate exact planned records and return the existing parent identity."""
    from engine.operator_session import validate_envelope, approval_preview
    from engine.session_prepare import validate_pending_input
    from engine.operation_authority import POLICY
    root=Path(root).resolve()
    path=Path(path).absolute()
    bundle=json.loads(_read(path))
    parent=bundle['parent']
    validate_envelope(parent,root)
    sid=parent['session_id']
    folder=shared_state_root(root)/'plans'/sid
    _require(path==folder/'preview.json' and json.loads(_read(folder/'session.json'))==parent,
             'plan_parent_mismatch')
    _require(owner and owner not in {'development','operator_runtime','delivery','testing','quality'},
             'human_owner_required')
    now=datetime.now(timezone.utc)
    expiry=datetime.fromisoformat(parent['expires_at'].replace('Z','+00:00'))
    _require(expiry>now, 'session_expired')
    _require(parent.get('authority_role')=='session' and parent.get('operation_authority')==POLICY
             and parent.get('approval_mode')=='envelope' and 'execution_plan_mode' not in parent,
             'frozen_native_goal_required')
    roots={c['scope'].get('source_root') for c in parent['capabilities']
           if c['scope'].get('resource')=='continuation_session'}
    _require(len(roots)==1 and None not in roots,'goal_source_scope_mismatch')
    source=Path(roots.pop())
    _require(verify_checkout(root,parent['controller_commit']) and
             verify_checkout(source,parent['initial_baseline_sha']), 'reviewed_git_checkout_changed')
    tasks=parent['task_allowlist']
    _require(len(tasks)==len(set(tasks)) and
             set(tasks)==set(parent['execution_plans'])==set(bundle['plans'])
             and set(bundle['provider_approval_previews'])<=set(tasks),
             'goal_plan_set_mismatch')
    if len(parent['milestone_allowlist'])>1:
        from engine.backlog import flatten_items
        from engine.planning import load_planning_baseline
        canonical={t['id']:t.get('milestone_ref') for t in flatten_items(load_planning_baseline(source).backlog)}
        _require(all(canonical.get(tid)==bundle['plans'][tid]['input']['milestone_id'] for tid in tasks)
                 and {canonical[tid] for tid in tasks}==set(parent['milestone_allowlist']),
                 'goal_milestone_scope_mismatch')
    limits=parent['limits']
    _require(limits['max_stories']==len(tasks) and limits['max_provider_invocations']==len(bundle['provider_approval_previews'])
             and not limits['paid_api_fallback'] and limits['max_cost_microusd']==0
             and limits['max_retries']==0, 'goal_limit_mismatch')
    def operating(env,ref):
        view=approval_preview(env,root)
        return {'approval_ref':ref,'approval_kind':'permission_grant','principal':'operator_runtime',
                'action':'filesystem.write','resource':view['resource'],'fingerprint':view['envelope_fingerprint'],
                'source_fingerprint':env['source_fingerprint'],'target_fingerprint':env['target_fingerprint'],
                'approved_by':owner,'expires_at':env['expires_at']}
    records=[operating(parent,sid+'-owner')]
    total_in=total_out=0
    caps={_ident(c) for c in parent['capabilities']}
    for index,tid in enumerate(tasks):
        suffix=f'{sid}-{index}'
        desc=parent['execution_plans'][tid]
        plan_path=folder/f'{tid}.json'
        data=_read(plan_path)
        _require(desc['path']==str(plan_path) and hashlib.sha256(data).hexdigest()==desc['sha256'],
                 'plan_changed:'+tid)
        plan=json.loads(data);child=plan['task_envelope'];payload=plan['input'];coding=payload['coding']
        _require(plan==bundle['plans'][tid] and child==json.loads(_read(folder/f'{tid}-envelope.json')),
                 'plan_preview_mismatch:'+tid)
        validate_envelope(child,root)
        _require(child['session_id']==suffix and child['authority_role']=='task' and child['task_allowlist']==[tid]
                 and child.get('operation_authority')==POLICY and child.get('approval_mode')=='envelope'
                 and all(child[k]==parent[k] for k in ('controller_commit','initial_baseline_sha','expires_at',
                             'source_fingerprint','target_fingerprint','workspace_root','worktree_root','milestone_allowlist'))
                 and all(_ident(c) in caps for c in child['capabilities'])
                 and plan['workflow_id']=='engineering_story' and plan['provisioning_approval_ref']==suffix+'-install'
                 and validate_pending_input(payload,root,source,parent['initial_baseline_sha']),
                 'child_scope_mismatch:'+tid)
        if 'retained_origin' in payload:
            from engine.retained_continuation import historical, _zero_authority
            from engine.state import ExecutionStateStore
            from engine.evidence import source_fingerprint
            origin=payload['retained_origin']
            proved,old,prior,candidate,tests,claim,targets=historical(
                root,ExecutionStateStore(shared_state_database(root)),origin['old_session'])
            old_run=ExecutionStateStore(shared_state_database(root)).get_execution_by_key('continuation:'+old['session_id'])
            denied_merge=old_run.steps[0]['checkpoint'].get('reason_code')=='merge_not_successful:'+tid
            integration_type='integration-'+sid if denied_merge else prior['integration']['workspace_type']
            _require(bundle.get('status')=='retained_preview' and len(tasks)==1
                     and origin==proved and _zero_authority(parent) and _zero_authority(child)
                     and limits==child['limits'] and not bundle['provider_approval_previews']
                     and parent['coordination']==old['coordination']
                     and parent['initial_baseline_sha']==old['initial_baseline_sha']
                     and source_fingerprint(source)['digest']==parent['target_fingerprint']==old['target_fingerprint']
                     and parent['workspace_root']==old['workspace_root'] and parent['worktree_root']==old['worktree_root']
                     and payload['source_root']==str(source) and payload['max_ai_invocations']==0
                     and payload['coding']==prior['coding']
                     and {k:v for k,v in payload['worktree'].items() if k!='repository_path'}==
                         {k:v for k,v in prior['worktree'].items() if k!='repository_path'}
                     and payload=={**prior,'source_root':str(source),'max_ai_invocations':0,'retained_origin':origin,
                                  'decisions_ref':f'rig-build/builds/{tid.split(".")[0]}/evidence/{sid}-decisions.json',
                                  'worktree':{**prior['worktree'],'repository_path':str(source)},
                                  'integration':{**prior['integration'],'repository_path':str(source),
                                                 'workspace_type':integration_type,'target_path':plan['next_source_root']}},
                     'retained_goal_scope_mismatch')
            records.append(operating(child,suffix+'-install'))
            continue
        _require(all(payload[part]['backlog_id']==tid for part in ('worktree','integration'))
                 and payload['source_root']=='$session.source_root'
                 and not any(k in payload for k in ('retained_origin','postmerge_origin'))
                 ,'native_generation_scope_mismatch:'+tid)
        if 'rework' in coding:
            from engine.quality_rework import validate_preview
            validate_preview(root,parent,payload)
        if 'rework_recovery' in coding:
            from engine.rework_overrun_recovery import validate_preview
            validate_preview(root,parent,payload)
        budget=coding['budget']
        from engine.external_change import is_external, compile_change, ZERO_BUDGET
        external=coding.get('deterministic_edit')
        if is_external(external):
            from engine.planning import load_planning_baseline
            from engine.backlog import flatten_items
            current=next(t for t in flatten_items(load_planning_baseline(source).backlog) if t['id']==tid)
            _require(len(tasks)==1 and tid not in bundle['provider_approval_previews']
                     and payload['max_ai_invocations']==0 and coding['execution_id']==suffix
                     and coding['approval_id']==suffix+'-external' and coding['provider']=='external'
                     and coding['model']=='git' and coding['transport_mode']=='cli_only'
                     and coding['budget']==ZERO_BUDGET and external==compile_change(source,parent['initial_baseline_sha'],
                         external['origin_commit'],current['files_to_modify'])
                     and coding['edit_scope']==[c['path'] for c in external['changes']]
                     and not any(c['scope'].get('tool_id')=='ai.execute_coding_task'
                                 and c['permission'] not in {'filesystem.read','filesystem.write','filesystem.create'}
                                 for c in (*parent['capabilities'],*child['capabilities'])),
                     'external_git_scope_mismatch:'+tid)
            _require(child['limits']=={**limits,'max_stories':1,'max_provider_invocations':0,
                                      'max_input_tokens':0,'max_output_tokens':0},'external_git_budget_mismatch:'+tid)
            records.append(operating(child,suffix+'-install'))
            continue
        _require(coding.get('deterministic_edit') is None and payload['max_ai_invocations']==1
                 and tid in bundle['provider_approval_previews'], 'provider_plan_required:'+tid)
        _require(coding['execution_id']==suffix and coding['approval_id']==suffix+'-provider'
                 and coding['provider']=='openai' and coding['model']=='subscription-default'
                 and coding['transport_mode']=='cli_only' and budget['max_invocations']==1 and budget['max_retries']==0,
                 'subscription_scope_mismatch:'+tid)
        _require(child['limits']=={**limits,'max_stories':1,'max_provider_invocations':1,
                                  'max_input_tokens':budget['max_input_tokens'],'max_output_tokens':budget['max_output_tokens']},
                 'child_budget_mismatch:'+tid)
        total_in+=budget['max_input_tokens'];total_out+=budget['max_output_tokens']
        resource={'execution_id':suffix,'provider':coding['provider'],'model':coding['model'],
                  'workflow_id':'improve_rig','workspace_id':'rig-build','task_id':tid,
                  'edit_scope':json.dumps(coding['edit_scope'],separators=(',',':')),'transport':'cli',
                  'budget':json.dumps(budget,sort_keys=True,separators=(',',':'))}
        provider={'approval_ref':coding['approval_id'],'principal':'development','action':'ai.execute_coding','resource':resource}
        _require(provider==bundle['provider_approval_previews'][tid], 'provider_preview_mismatch:'+tid)
        records.extend([operating(child,suffix+'-install'),{**provider,'approval_kind':'workflow_continuation',
                        'fingerprint':hashlib.sha256(json.dumps(resource,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
                        'source_fingerprint':parent['source_fingerprint'],'target_fingerprint':parent['target_fingerprint'],
                        'approved_by':owner,'expires_at':parent['expires_at']}])
    _require((total_in,total_out)==(limits['max_input_tokens'],limits['max_output_tokens']), 'aggregate_budget_mismatch')
    return records[0]['fingerprint'],records


def approve_goal(path, owner, confirm_digest, root):
    digest,records=approval_records(path,owner,root)
    _require(confirm_digest==digest,'reviewed_envelope_identity_mismatch')
    db=shared_state_database(root)
    db.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    store=ApprovalStore(db.parent/'approvals.db')
    # Check every existing reference first. Partial storage is safe/idempotent:
    # no grants are installed and the command never starts a native execution.
    for record in records:
        existing=store.lookup(record['approval_ref'])
        _require(existing is None or all(existing.get(k)==v for k,v in record.items()),
                 'existing_approval_differs:'+record['approval_ref'])
    results=[]
    for record in records:
        ref=record['approval_ref']
        if store.lookup(ref) is not None:
            results.append({'status':'already_stored','approval_ref':ref});continue
        result=store.record({**record,'created_at':datetime.now(timezone.utc).isoformat(),
                             'rationale':'Human operator confirmed the exact finite native goal.'}).to_dict()
        _require(result['status']=='stored','approval_record_failed:'+ref)
        results.append(result)
    return {'status':'goal_approved','records':results,'quality_merge_acceptance_release_approved':False,
            'provider_invocations':0,'runtime_grants_installed':False}
