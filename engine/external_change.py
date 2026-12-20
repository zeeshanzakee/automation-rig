"""Prepare an owner-reviewed scoped Git change, without a provider or a merge."""
from __future__ import annotations
import hashlib
from pathlib import PurePosixPath
import re
import subprocess
from engine.publish_preflight import SECRET

MAX_FILE_BYTES=131072
MAX_CHANGE_BYTES=1048576
MAX_FILES=100
ZERO_BUDGET={'max_invocations':0,'max_input_tokens':0,'max_output_tokens':0,
             'timeout_seconds':60,'max_retries':0,'max_local_context_bytes':0}


def is_external(value):
    return isinstance(value,dict) and value.get('kind')=='external_git'


def native_external_authority(task_id,change):
    """Only a frozen, owner-authorised native zero-provider story may adopt."""
    from engine.operation_authority import task_authority_context
    ctx=task_authority_context.get()
    if not isinstance(ctx,dict) or ctx.get('task_id')!=task_id:
        return False
    try:
        parent,child=ctx['parent'],ctx['task']
        if (parent.get('execution_plan_mode') is not None
                or task_id not in parent.get('execution_plans',{})
                or parent['limits']['max_provider_invocations']!=0
                or child['limits']['max_provider_invocations']!=0
                or child['limits']['max_input_tokens']!=0 or child['limits']['max_output_tokens']!=0):
            return False
        run=ctx['state_store'].get_execution_by_key('continuation:'+parent['session_id'])
        active=run.steps[0]['checkpoint']['active']
        return (active['task_id']==task_id and active['resolved_input']['coding']['deterministic_edit']==change
                and active['resolved_input']['max_ai_invocations']==0)
    except (AttributeError,IndexError,KeyError,TypeError):
        return False


def _git(repo,*args):
    return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.PIPE,timeout=30)


def _safe_path(name):
    p=PurePosixPath(name)
    return (bool(name) and p.as_posix()==name and not p.is_absolute()
            and all(part not in {'.','..','.git','.venv'} for part in p.parts)
            and '\\' not in name and not any(ord(ch)<32 or ord(ch)==127 for ch in name))


def _blob(repo,oid):
    if int(_git(repo,'cat-file','-s',oid))>MAX_FILE_BYTES:
        raise ValueError('external_file_too_large')
    raw=_git(repo,'cat-file','blob',oid)
    if b'\x00' in raw or SECRET.search(raw):
        raise ValueError('external_binary_or_sensitive_content')
    return raw


def compile_change(repo,baseline_commit,origin_commit,scope):
    """Read ordinary Git objects, not a mutable external working tree.

    Version 1 deliberately supports UTF-8 regular non-executable additions and
    modifications only. The existing file publisher enforces exact preimages.
    """
    try:
        for rev in (baseline_commit,origin_commit):
            if not isinstance(rev,str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}',rev):
                raise ValueError('exact_external_commit_required')
            if _git(repo,'rev-parse','--verify',rev+'^{commit}').decode().strip()!=rev:
                raise ValueError('external_git_identity_invalid')
        _git(repo,'merge-base','--is-ancestor',baseline_commit,origin_commit)
        raw=_git(repo,'diff','--raw','--no-abbrev','--no-renames','--no-ext-diff','--no-textconv','-z',baseline_commit,origin_commit,'--')
        fields=raw.split(b'\0')
        if fields[-1]!=b'' or len(fields)%2!=1 or not 1<=len(fields)//2<=MAX_FILES:
            raise ValueError('external_change_empty_or_too_large')
        changes=[];total=0
        for metadata,name in zip(fields[:-1:2],fields[1:-1:2]):
            old_mode,new_mode,old_oid,new_oid,status=metadata.decode('ascii').lstrip(':').split()
            name=name.decode('utf-8')
            if not _safe_path(name) or name not in scope:
                raise ValueError('external_change_outside_scope')
            if (status not in {'A','M'} or new_mode!='100644'
                    or old_mode!=('000000' if status=='A' else '100644')):
                raise ValueError('external_change_type_unsupported')
            before=None if status=='A' else _blob(repo,old_oid)
            after=_blob(repo,new_oid);total+=len(after)
            if total>MAX_CHANGE_BYTES:raise ValueError('external_change_too_large')
            content=after.decode('utf-8')
            if name.endswith('.py'):
                import ast
                ast.parse(content,filename=name)
            changes.append({'path':name,'previous_sha256':hashlib.sha256(before).hexdigest() if before is not None else None,
                            'content':content})
        return {'kind':'external_git','baseline_commit':baseline_commit,'origin_commit':origin_commit,'changes':changes}
    except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError) as exc:
        raise ValueError('external_git_change_unavailable') from exc
