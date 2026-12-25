"""Owner-side atomic Git remote task claims. No automatic stale takeover.

A remote claim is a metadata-only commit on refs/heads/rig-claims/<task>.
Use a trusted remote and machine identity; this is coordination, not access control.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _git(repo, *args, data=None, check=True):
    env={**os.environ,'GIT_TERMINAL_PROMPT':'0'}
    return subprocess.run(['git','-C',str(repo),*args],input=data,text=True,capture_output=True,check=check,timeout=60,env=env)


def _identity(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}',value):raise ValueError('invalid_claim_identity')
    return value


def claim_ref(task_id):
    task_id=_identity(task_id)
    if '..' in task_id or task_id.endswith(('.', '.lock')):raise ValueError('invalid_claim_ref')
    return 'refs/heads/rig-claims/'+task_id


def read_claim(repo, remote, task_id):
    """Return exact remote commit or None; remote failure raises, never falls back."""
    ref=claim_ref(task_id)
    result=_git(repo,'ls-remote','--refs','--exit-code',_identity(remote),ref,check=False)
    if result.returncode==2:return None
    if result.returncode!=0:raise RuntimeError('claim_remote_unavailable')
    lines=result.stdout.splitlines()
    if len(lines)!=1:raise RuntimeError('claim_remote_ambiguous')
    oid, observed=lines[0].split('\t')
    if observed!=ref or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}',oid):raise RuntimeError('claim_remote_invalid')
    return oid


def acquire(repo, remote, task_id, machine_id, session_id, feature_branch):
    ref=claim_ref(task_id);remote=_identity(remote)
    _identity(machine_id);_identity(session_id)
    _git(repo,'check-ref-format','--branch',feature_branch)
    if read_claim(repo,remote,task_id) is not None:return {'status':'already_claimed','task_id':task_id}
    metadata={'task_id':task_id,'machine_id':machine_id,'session_id':session_id,'feature_branch':feature_branch,
              'base_commit':_git(repo,'rev-parse','HEAD').stdout.strip(),'claim_id':uuid.uuid4().hex,
              'acquired_at':datetime.now(timezone.utc).isoformat()}
    blob=_git(repo,'hash-object','-w','--stdin',data=json.dumps(metadata,sort_keys=True)+'\n').stdout.strip()
    tree=_git(repo,'mktree',data=f'100644 blob {blob}\tclaim.json\n').stdout.strip()
    oid=_git(repo,'-c','user.name=Automation Rig coordination','-c','user.email=rig-claims@invalid','commit-tree',tree,'-m','Acquire task claim').stdout.strip()
    # The expected old ref is absent. Even two concurrent clients cannot both win.
    result=_git(repo,'push','--porcelain',f'--force-with-lease={ref}:',remote,f'{oid}:{ref}',check=False)
    observed=read_claim(repo,remote,task_id)
    if observed==oid:return {'status':'acquired','commit':oid,**metadata}
    if observed is not None:return {'status':'already_claimed','task_id':task_id}
    raise RuntimeError('claim_push_not_confirmed')


def release(repo, remote, task_id, expected_commit):
    """Explicit owner release only; compare-and-swap prevents deleting a replacement."""
    ref=claim_ref(task_id);remote=_identity(remote)
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}',expected_commit):raise ValueError('invalid_claim_commit')
    if read_claim(repo,remote,task_id)!=expected_commit:return {'status':'not_owner_or_changed'}
    _git(repo,'push','--porcelain',f'--force-with-lease={ref}:{expected_commit}',remote,f':{ref}',check=False)
    observed=read_claim(repo,remote,task_id)
    if observed is None:return {'status':'released'}
    return {'status':'not_released','reason':'claim_changed_or_remote_rejected'}


def inspect_claim(repo, remote, task_id):
    """Fetch claim metadata at the exact observed remote ref; verify it did not move."""
    oid=read_claim(repo,remote,task_id)
    if oid is None:return None
    _git(repo,'fetch','--no-tags','--no-write-fetch-head',_identity(remote),claim_ref(task_id))
    metadata=json.loads(_git(repo,'show',f'{oid}:claim.json').stdout)
    if (not isinstance(metadata,dict) or set(metadata)!={'task_id','machine_id','session_id','feature_branch','base_commit','claim_id','acquired_at'}
            or metadata.get('task_id')!=task_id or read_claim(repo,remote,task_id)!=oid):
        raise RuntimeError('claim_changed_during_inspection')
    return {**metadata,'commit':oid}


def transfer_claim(repo, remote, task_id, *, expected_commit, machine_id,
                   old_session_id, new_session_id, feature_branch, new_feature_branch=None):
    """Owner-side CAS handover, never an automatic stale takeover.

    The caller must first verify quiescence, exact candidate evidence and new
    authority. This coordination primitive does not approve or execute work.
    The old claim commit remains an ancestor of the new claim; no unclaimed gap.
    """
    ref=claim_ref(task_id);remote=_identity(remote)
    _identity(machine_id);_identity(old_session_id);_identity(new_session_id)
    if old_session_id==new_session_id:raise ValueError('fresh_claim_session_required')
    if not isinstance(expected_commit,str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}',expected_commit):
        raise ValueError('invalid_claim_commit')
    _git(repo,'check-ref-format','--branch',feature_branch)
    if new_feature_branch is not None:
        _git(repo,'check-ref-format','--branch',new_feature_branch)
    try:
        old=inspect_claim(repo,remote,task_id)
    except RuntimeError as exc:
        if str(exc)!='claim_changed_during_inspection':raise
        return {'status':'not_owner_or_changed','task_id':task_id}
    if (old is None or old['commit']!=expected_commit or old['machine_id']!=machine_id
            or old['session_id']!=old_session_id or old['feature_branch']!=feature_branch):
        return {'status':'not_owner_or_changed','task_id':task_id}
    metadata={'task_id':task_id,'machine_id':machine_id,'session_id':new_session_id,
              'feature_branch':new_feature_branch or feature_branch,'base_commit':_git(repo,'rev-parse','HEAD').stdout.strip(),
              'claim_id':uuid.uuid4().hex,'acquired_at':datetime.now(timezone.utc).isoformat()}
    blob=_git(repo,'hash-object','-w','--stdin',data=json.dumps(metadata,sort_keys=True)+'\n').stdout.strip()
    tree=_git(repo,'mktree',data=f'100644 blob {blob}\tclaim.json\n').stdout.strip()
    oid=_git(repo,'-c','user.name=Automation Rig coordination','-c','user.email=rig-claims@invalid',
             'commit-tree',tree,'-p',expected_commit,'-m','Transfer task claim').stdout.strip()
    _git(repo,'push','--porcelain',f'--force-with-lease={ref}:{expected_commit}',remote,f'{oid}:{ref}',check=False)
    if read_claim(repo,remote,task_id)==oid:
        return {'status':'transferred','commit':oid,'previous_commit':expected_commit,**metadata}
    return {'status':'not_transferred','task_id':task_id,'reason':'claim_changed_or_remote_rejected'}


def remote_story_status(repo, remote, canonical_ref, task_id):
    """Read the current committed remote backlog to avoid dispatching stale work.

    Canonical ref movement while fetching is a recoverable coordination blocker,
    not permission to dispatch against a stale or unknown status.
    """
    if not canonical_ref.startswith('refs/heads/') or canonical_ref.startswith('refs/heads/rig-claims/'):
        raise ValueError('invalid_canonical_ref')
    _git(repo,'check-ref-format',canonical_ref)
    def head():
        result=_git(repo,'ls-remote','--refs','--exit-code',_identity(remote),canonical_ref,check=False)
        if result.returncode!=0:raise RuntimeError('remote_canonical_ref_unavailable')
        rows=result.stdout.splitlines()
        if len(rows)!=1:raise RuntimeError('remote_canonical_ref_ambiguous')
        oid,ref=rows[0].split('\t')
        if ref!=canonical_ref or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}',oid):raise RuntimeError('remote_canonical_ref_invalid')
        return oid
    oid=head()
    _git(repo,'fetch','--no-tags','--no-write-fetch-head',_identity(remote),canonical_ref)
    from engine.backlog import flatten_items
    backlog=json.loads(_git(repo,'show',f'{oid}:rig-build/backlog.json').stdout)
    if head()!=oid:raise RuntimeError('remote_canonical_ref_changed')
    tasks=[t for t in flatten_items(backlog) if t.get('id')==task_id]
    if len(tasks)!=1:raise RuntimeError('remote_task_identity_unavailable')
    return tasks[0].get('status')


def acquire_for_session(repo, coordination, task_id, session_id, feature_branch):
    """Recover only the same machine/session claim; never steal an expired claim."""
    from engine.runtime_paths import shared_state_root
    path=shared_state_root(repo)/'machine-id'
    if path.is_symlink() or path.stat().st_mode&0o077 or path.read_text().strip()!=coordination['machine_id']:
        raise ValueError('machine_identity_mismatch')
    remote=coordination['remote'];machine=coordination['machine_id']
    if coordination.get('canonical_ref'):
        status=remote_story_status(repo,remote,coordination['canonical_ref'],task_id)
        if status in {'verified','done'}:return {'status':'already_integrated','task_id':task_id}
        if status not in {'proposed','ready','active'}:return {'status':'remote_task_not_eligible','task_id':task_id}
    observed=inspect_claim(repo,remote,task_id)
    if observed is not None:
        if observed.get('machine_id')==machine and observed.get('session_id')==session_id and observed.get('feature_branch')==feature_branch:
            return {'status':'acquired',**observed}
        return {'status':'already_claimed','task_id':task_id}
    result=acquire(repo,remote,task_id,machine,session_id,feature_branch)
    if result.get('status')=='acquired' and coordination.get('canonical_ref'):
        # Another worker may publish and release between our initial read and
        # successful create-only claim. Recheck under ownership before dispatch.
        status=remote_story_status(repo,remote,coordination['canonical_ref'],task_id)
        if status not in {'proposed','ready','active'}:
            released=release(repo,remote,task_id,result['commit'])
            if released['status']!='released':raise RuntimeError('unused_claim_cleanup_required')
            return {'status':'already_integrated' if status in {'verified','done'} else 'remote_task_not_eligible','task_id':task_id}
    return result


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--repo',type=Path,default=Path.cwd());p.add_argument('--remote',default='origin')
    sub=p.add_subparsers(dest='command',required=True)
    for command in ('status','acquire','release'):
        cmd=sub.add_parser(command);cmd.add_argument('task_id')
        if command=='acquire':
            for key in ('machine_id','session_id','feature_branch'):cmd.add_argument(key)
        if command=='release':cmd.add_argument('expected_commit')
    a=p.parse_args(argv)
    try:
        if a.command=='status':result={'claim':inspect_claim(a.repo,a.remote,a.task_id)}
        elif a.command=='acquire':result=acquire(a.repo,a.remote,a.task_id,a.machine_id,a.session_id,a.feature_branch)
        else:result=release(a.repo,a.remote,a.task_id,a.expected_commit)
        print(json.dumps(result,indent=2));return 0 if a.command=='status' or result['status'] in {'acquired','released'} else 2
    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as exc:
        # Do not echo remote URLs/credentials from Git diagnostic output.
        print(json.dumps({'status':'blocked','reason':type(exc).__name__}));return 2

if __name__=='__main__':raise SystemExit(main())
