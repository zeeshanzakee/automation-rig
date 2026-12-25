"""Registered read-only Solomon review preparation, not a quality endorsement."""
from __future__ import annotations
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import tomllib

from engine.backlog import flatten_items
from engine.evidence import source_fingerprint, _excluded
from engine.git_source_identity import _git
from engine.operation_authority import task_authority_context
from engine.planning import load_planning_baseline
from engine.publish_preflight import SECRET
from engine.regression import validate_candidate_test_run
from tools.quality.evaluate_rules import _read_evidence

ROOT=Path(__file__).resolve().parents[2]


def prepare(root, candidate, task_id, baseline, edit_scope, reference):
    """Gather current, bounded facts; never claim comprehensive scanner coverage."""
    root=Path(root).resolve(strict=True); candidate=Path(candidate).resolve(strict=True)
    policy=load_planning_baseline(root)
    task=next(t for t in flatten_items(policy.backlog) if t['id']==task_id)
    fingerprint=source_fingerprint(candidate)
    test=_read_evidence(candidate,reference,task_id)
    if test is None or test.get('actor')!='Noah' or validate_candidate_test_run(
            candidate,root,task_id,test,source=fingerprint)['status']!='eligible':
        raise ValueError('review_passing_noah_evidence_required')
    if not set(edit_scope) or not set(edit_scope)<=set(task['files_to_modify']):
        raise ValueError('review_authorised_scope_invalid')
    tracked=_git(candidate,'diff','--name-only','--no-renames','--no-ext-diff','--no-textconv','-z',baseline,'--')
    untracked=_git(candidate,'ls-files','--others','--exclude-standard','-z')
    changed={n.decode() for n in tracked.split(b'\0') if n}
    changed.update(n.decode() for n in untracked.split(b'\0') if n and not _excluded(PurePosixPath(n.decode())))
    if not changed or not changed<=set(edit_scope):
        raise ValueError('review_changes_outside_authorised_scope')
    files=[];findings=[]
    for name in sorted(changed):
        path=candidate/name
        if not path.is_file() or path.resolve(strict=True)!=path or path.stat().st_size>131072:
            raise ValueError('review_file_invalid_or_too_large')
        raw=path.read_bytes();parsed='not_applicable'
        if SECRET.search(raw):
            findings.append({'path':name,'code':'potential_sensitive_content'})
        try:
            if path.suffix=='.py':
                tree=ast.parse(raw,filename=name);parsed='python_ast'
                for node in ast.walk(tree):
                    if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in {'eval','exec'}:
                        findings.append({'path':name,'line':node.lineno,'code':'dynamic_execution_review'})
            elif path.suffix=='.json':
                json.loads(raw);parsed='json'
            elif path.suffix=='.toml':
                tomllib.loads(raw.decode());parsed='toml'
        except (SyntaxError,ValueError,UnicodeError):
            findings.append({'path':name,'code':'parse_failed'})
        files.append({'path':name,'sha256':hashlib.sha256(raw).hexdigest(),'syntax_check':parsed})
    if source_fingerprint(candidate)['digest']!=fingerprint['digest']:
        raise ValueError('review_source_changed')
    return {'task_id':task_id,'candidate':str(candidate),'baseline_commit':baseline,
            'source_fingerprint':fingerprint['digest'],'test_evidence_ref':reference,
            'test_evidence_sha256':hashlib.sha256((candidate/reference).read_bytes()).hexdigest(),
            'test_result':test['result'],'changed_files':files,'authorised_paths':sorted(edit_scope),
            'requirements_refs':task.get('requirement_refs',[]),
            'acceptance_criteria':task.get('acceptance_criteria',[]),
            'acceptance_criteria_refs':task.get('acceptance_criteria_refs',[]),
            'test_refs':task.get('test_refs',[]),'architecture_refs':task.get('architecture_refs',[]),
            'findings':findings,
            'checks':{'tests':'passed','contracts':'review_required','traceability':'review_required',
                      'security':'review_required','permission':'review_required','architecture':'review_required','coverage':'review_required'},
            'limitations':['Syntax and exact changed-file scope checked; not full contract or semantic assurance.',
                           'Secret-pattern and selected AST checks are limited; no dependency advisory, complete security, or architecture scan is asserted.',
                           'Human independent category judgments must cite actual reviewed evidence. Unresolved findings block endorsement.']}


def run(payload,context):
    # Binding and permission checks occur in the registered dispatcher. Further
    # restrict to the current frozen native candidate rather than arbitrary paths.
    ctx=task_authority_context.get()
    if not isinstance(ctx,dict) or ctx['admission']():
        raise ValueError('review_native_authority_required')
    request=payload['request'];tid=ctx['task_id'];store=ctx['state_store']
    parent=store.get_execution_by_key('continuation:'+ctx['parent']['session_id'])
    plan=parent.steps[0]['checkpoint']['active']['resolved_input']
    path=Path(plan['worktree']['target_path'])
    checks=request['checks']
    native=store.get_execution_by_key(ctx['effect'])
    last=native.steps[0]['checkpoint']['last_native_result']
    if (request['task_id']!=tid or request.get('source_root')!=str(path)
            or len(checks)!=1 or checks[0]['category']!='tests'
            or checks[0]['status']!='passed' or checks[0]['mandatory'] is not True
            or checks[0]['evidence_ref']!=last.get('test_evidence_ref')
            or request['current_source_fingerprint']!=last.get('source_fingerprint')):
        raise ValueError('review_native_scope_mismatch')
    report=prepare(ROOT,path,tid,plan['worktree']['baseline_sha'],plan['coding']['edit_scope'],checks[0]['evidence_ref'])
    if report['source_fingerprint']!=request['current_source_fingerprint']:
        raise ValueError('review_native_fingerprint_mismatch')
    return {'status':'prepared','report':report}
