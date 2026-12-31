"""Owner CLI for finite, story-bound native engineering and checkpoint handovers.

Planning, approval, execution, review and recovery stay in the registered native
paths. The ledger view carries no authority and never opens a writable store.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from engine import operational_commission as commission
from engine import quality_commission as independent
from engine.approvals import ApprovalStore
from engine.autonomous_goal import BLOCKS
from engine.backlog import flatten_items
from engine.budgets import DurableBudgetStore
from engine.delivery import order_candidates, load_priority_groups, _release_sequence
from engine.goal_authority import _read, approval_records, approve_goal
from engine.operator_session import control_session, run_session, validate_envelope
from engine.planning import load_planning_baseline
from engine.proposal_retention import private_state_database
from engine.registry import ROOT
from engine.retained_continuation import digest, require
from engine.runtime_paths import shared_state_database, shared_state_root
from engine.session_prepare import check_test_mappings
from engine.state import ExecutionStateStore


def session_id(sid):
    require(isinstance(sid, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,60}', sid), 'invalid_session_id')
    return sid


def _review_scope(task):
    """Show mapped gaps before the owner spends a coding invocation."""
    record = task.get('commissioning_reconciliation') or {}
    rows = record.get('patch30', [])
    return {'disposition': record.get('disposition', 'not_assessed'),
            'remaining': record.get('remaining_work_or_evidence'),
            'criteria': [{'ordinal': i, 'criterion': criterion,
                          'coverage': next((r.get('coverage') for r in rows if r.get('ordinal') == i), None)}
                         for i, criterion in enumerate(task.get('acceptance_criteria', []), 1)]}


def queue(source, milestones=()):
    """Project planning readiness, not evidence that implementation is missing."""
    source = Path(source).resolve(strict=True)
    baseline = load_planning_baseline(source)
    pending = [t for t in flatten_items(baseline.backlog)
               if t.get('type') == 'implementation' and t.get('dispatchable') is True
               and t.get('status') in {'proposed', 'ready'} and t.get('milestone_ref')
               and (not milestones or t['milestone_ref'] in milestones)]
    selected = tuple(dict.fromkeys(t['milestone_ref'] for t in pending))
    admitted, deferred, blocked = commission.eligible_tasks(source, selected, [t['id'] for t in pending])
    reasons = {key: commission._public_story_blocker(detail)['reason_code'] for key, detail in blocked.items()}
    ranked = order_candidates(admitted, load_priority_groups(source), _release_sequence(baseline))
    for task in ranked:
        tid = task['id']
        try:
            check_test_mappings(baseline, task)
        except ValueError:
            reasons[tid] = 'mandatory_test_mapping_missing'
        if not task.get('files_to_modify'):
            reasons[tid] = 'canonical_edit_scope_required'
        elif not any(p.startswith('tests/') and p.endswith('.py')
                     for p in task.get('files_to_read', []) + task['files_to_modify']):
            reasons[tid] = 'canonical_test_scope_required'
    # Don't recommend a chain if an admitted parent lacks an executable mapping.
    changed = True
    while changed:
        changed = False
        for tid, deps in deferred.items():
            if tid not in reasons and any(dep in reasons for dep in deps):
                reasons[tid] = 'dependency_not_plannable'
                changed = True
    candidates = [{**{k: t.get(k) for k in ('id', 'milestone_ref', 'priority', 'title', 'status')},
                   'waiting_for': deferred.get(t['id'], []), 'test_refs': t.get('test_refs', []),
                   'edit_scope': t['files_to_modify'], 'review': _review_scope(t)} for t in ranked if t['id'] not in reasons]
    return {'status': 'planning_only', 'candidates': candidates, 'blocked': reasons,
            'provider_invocations': 0, 'approvals_issued': False}


def check_batch(source, tasks):
    """Validate the exact selection, without authorising any provider, claim or execution."""
    require(len(tasks) == 3 and len(set(tasks)) == 3, 'select_three_distinct_stories')
    source = Path(source).resolve(strict=True)
    inventory = queue(source)
    rows = {t['id']: t for t in inventory['candidates']}
    baseline = load_planning_baseline(source)
    index = {t['id']: t for t in flatten_items(baseline.backlog)}
    require(all(t in index for t in tasks), 'unknown_story')
    blockers, assessments, scopes = {}, [], {}
    for tid in tasks:
        task = index[tid]
        if task.get('showcase_execution_hold'):
            blockers[tid] = 'historical_execution_hold'
        elif tid not in rows:
            blockers[tid] = inventory['blocked'].get(tid, 'outside_native_queue')
        elif set(rows[tid]['waiting_for']) - set(tasks):
            blockers[tid] = 'missing_dependency_in_batch'
        if tid in rows:
            candidate = rows[tid]
            for p in candidate['edit_scope']:
                scopes.setdefault(p, []).append(tid)
            review = candidate['review']
            assessments.append(dict(id=tid, waiting_for=candidate['waiting_for'],
                priority=candidate['priority'], milestone=candidate['milestone_ref'],
                disposition=review['disposition'], criteria=review['criteria'],
                edit_scope=candidate['edit_scope'], implementation_need='requires_owner_review'))
    ordered = []
    if not blockers:
        milestones = tuple(dict.fromkeys(index[t]['milestone_ref'] for t in tasks))
        admitted, deferred, rejected = commission.eligible_tasks(source, milestones, tasks)
        require(not rejected and {t['id'] for t in admitted} == set(tasks), 'batch_readiness_changed')
        ranked = order_candidates(admitted, load_priority_groups(source), _release_sequence(baseline))
        while len(ordered) < len(tasks):
            choice = next((t['id'] for t in ranked if t['id'] not in ordered
                           and set(deferred.get(t['id'], [])) <= set(ordered)), None)
            require(choice, 'batch_dependency_cycle')
            ordered.append(choice)
    return dict(status='blocked' if blockers else 'planning_only', blocked=blockers, ordered=ordered,
                assessments=assessments, shared_paths={p:s for p,s in scopes.items() if len(s)>1},
                provider_invocations=0, approvals_issued=False, dispatch_authorised=False,
                next_action='review_blockers' if blockers else 'confirm_three_actual_implementation_gaps')


_SEQUENCE = ('implement','test','quality','stage','commit','integration-worktree','merge',
             'postcheck','integrated-readiness','integrated-activation','reconcile',
             'metadata:stage','metadata:commit')


def sequence_review(view):
    """Summarise recorded continuity only. A complete fixture is never an acceptance decision."""
    issues, stories, identities = [], [], set()
    tasks, finished = view.get('tasks', []), view.get('completed', [])
    if len(tasks) != 3 or len(set(tasks)) != 3 or sorted(tasks) != sorted(finished):
        issues.append('three_distinct_completed_stories_required')
    if (view.get('status') != 'completed' or view.get('cancel_requested')
            or view.get('active_task_id') or view.get('reason_code') != 'session_story_limit_reached'):
        issues.append('incomplete_session')
    if view.get('accounting_state') != 'settled':
        issues.append('unsettled_accounting')
    if not view.get('last_integration_commit'):
        issues.append('integration_commit_missing')
    previous = None
    commit = None
    for tid in dict.fromkeys(finished):
        stages, gaps = {}, []
        for r in view.get('receipts', []):
            if r['task_id'] != tid or r['stage'] not in _SEQUENCE:
                continue
            name = r['stage']
            if name in stages or not r.get('execution_id') or r['execution_id'] in identities:
                gaps.append('ambiguous_'+name)
                continue
            identities.add(r['execution_id'])
            stages[name] = r
        for name in _SEQUENCE:
            rec = stages.get(name)
            if not rec or rec.get('status') != 'completed':
                gaps.append('missing_or_incomplete_'+name)
                continue
            start = datetime.fromisoformat(rec['created_at'].replace('Z','+00:00'))
            end = datetime.fromisoformat(rec['updated_at'].replace('Z','+00:00'))
            if start.tzinfo is None or end.tzinfo is None or end < start or (previous and start < previous):
                gaps.append('order_'+name)
            previous = end
            if name in ('test','postcheck'):
                counts = rec.get('tests', {})
                if (type(counts.get('passed_count')) is not int or counts['passed_count'] <= 0
                        or counts.get('total_count') != counts['passed_count']
                        or any(counts.get(k) != 0 for k in ('skipped_count','failed_count','blocked_count'))):
                    gaps.append('unconfirmed_'+name)
            if name in ('commit','metadata:commit') and not rec.get('commit'):
                gaps.append('unconfirmed_'+name)
            if name == 'quality' and rec.get('observation') != 'passed':
                gaps.append('quality_not_confirmed')
        commit = stages.get('metadata:commit',{}).get('commit')
        stories.append(dict(task_id=tid, missing_or_uncertain=gaps, recorded_stages=len(stages),
            candidate_commit=stages.get('commit',{}).get('commit'), integration_commit=commit,
            candidate_tests=stages.get('test',{}).get('tests'), postcheck=stages.get('postcheck',{}).get('tests')))
    if not commit or commit != view.get('last_integration_commit'):
        issues.append('final_revision_mismatch')
    return dict(status='blocked' if issues or any(s['missing_or_uncertain'] for s in stories) else 'review_required',
        criterion='RIG-0020.5 AC5', session_id=view['session_id'], stories=stories, gaps=issues,
        session_status=view['status'], accounting_state=view.get('accounting_state'),
        recorded_invocations=view.get('provider_invocations'), actual_tokens=view.get('actual_tokens'),
        independent_acceptance=False, release_approved=False, claims_verified_remotely=False,
        remaining='Verify real story selection, source, decisions, external claims and evidence independently.')


def prepare(root, source, tasks, **kwargs):
    """Scope milestones from explicitly selected canonical tasks, never from an unbounded queue."""
    require(1 <= len(tasks) <= 3 and len(set(tasks)) == len(tasks), 'select_one_to_three_unique_stories')
    if 'remote' in kwargs:
        require(isinstance(kwargs['remote'], str) and kwargs['remote'].strip(), 'remote_required')
    baseline = load_planning_baseline(Path(source).resolve(strict=True))
    index = {t['id']: t for t in flatten_items(baseline.backlog)}
    require(all(t in index and index[t].get('milestone_ref') for t in tasks), 'unknown_story_or_milestone')
    require(not any(index[t].get('showcase_execution_hold') for t in tasks), 'historical_execution_hold')
    milestones = tuple(dict.fromkeys(index[t]['milestone_ref'] for t in tasks))
    return commission.prepare(root, source, milestone=milestones, task_ids=tasks, **kwargs)


_ROLE_RECEIPTS = {
    'activate': ('David', 'skill-delivery-activate_story'),
    'implement': ('Idris', 'skill-development-implement'),
    'test': ('Noah', 'skill-testing-execute_retained'),
    'assessment-preparation': ('Solomon', 'skill-quality-prepare_review'),
    'quality': ('Solomon', 'skill-quality-evaluate_gate'),
    'commit': ('Idris', 'skill-development-commit_changeset'),
    'merge': ('Idris', 'skill-development-integrate_candidate'),
    'postcheck': ('Noah', 'skill-testing-execute_retained'),
    'integrated-activation': ('David', 'skill-delivery-activate_story'),
    'reconcile': ('David', 'skill-delivery-reconcile_story'),
    'metadata:commit': ('Idris', 'skill-development-commit_changeset'),
}


def _details(conn, receipt):
    """Describe recorded facts, never convert a completed dispatch into a pass."""
    stage = receipt['stage']
    if stage not in _ROLE_RECEIPTS:
        return {}
    role, workflow = _ROLE_RECEIPTS[stage]
    task, steps = conn.execute('SELECT task_json,steps_json FROM executions WHERE execution_id=?',
                               (receipt['execution_id'],)).fetchone()
    if json.loads(task).get('workflow', {}).get('id') != workflow:
        return {'observation': 'workflow_mismatch'}
    if receipt['status'] != 'completed':
        return {'role': role, 'observation': 'incomplete'}
    output = (json.loads(steps) or [{}])[-1].get('checkpoint', {}).get('output', {})
    status = output.get('status')
    if (output.get('task_id', receipt['task_id']) != receipt['task_id']
            or not isinstance(status, str) or not re.fullmatch('[a-z_]{1,60}', status)):
        return {'observation': 'invalid_receipt'}
    facts = {'role': role, 'observation': status}
    if stage in {'test', 'postcheck'}:
        record = output.get('evidence_record', {})
        if record.get('actor') != role or record.get('task_id') != receipt['task_id']:
            return {'observation': 'test_identity_mismatch'}
        counts = record.get('result', {})
        facts['tests'] = {name: counts[name] for name in
                          ('total_count', 'passed_count', 'skipped_count', 'failed_count', 'blocked_count')
                          if type(counts.get(name)) is int}
    if stage in {'commit', 'metadata:commit'} and re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}', output.get('commit_sha', '')):
        facts['commit'] = output['commit_sha']
    if stage == 'implement' and type(output.get('ai_invocations')) is int:
        facts['reported_provider_invocations'] = output['ai_invocations']
    if stage == 'assessment-preparation':
        report = output.get('report') or {}
        if report.get('task_id') != receipt['task_id']:
            return {'observation': 'preparation_identity_mismatch'}
        facts['criteria_count'] = len(report['acceptance_criteria'])
        facts['findings_count'] = len(report['findings'])
    return facts


def _receipts(conn, key, tasks, detailed):
    """Exact prefix match. An underscore in an ID must not match a different run."""
    prefix = key + ':story:'
    rows = conn.execute('SELECT idempotency_key,execution_id,status,created_at,updated_at FROM executions '
                        'WHERE substr(idempotency_key,1,?)=? ORDER BY created_at,execution_id',
                        (len(prefix), prefix))
    result = []
    for name, eid, state, created, updated in rows:
        tid, marker, action = name[len(prefix):].partition(':native:')
        if tid not in tasks or not marker:
            continue
        # Never expose payloads, paths, prompts, claim keys or tool outputs.
        stage = action.split(':', 1)[0]
        if action in {'metadata:stage', 'metadata:commit'}:
            stage = action
        if re.fullmatch(r'[a-z_-]+(?::[a-z_-]+)?', stage):
            receipt = {'task_id': tid, 'stage': stage, 'execution_id': eid, 'status': state,
                       'created_at': created, 'updated_at': updated}
            if detailed:
                receipt.update(_details(conn, receipt))
            result.append(receipt)
    return result


def _next(view):
    if (view['status'] == 'retired' or view['cancel_requested']
            or view['reason_code'] in {'session_authority_revoked', 'cancellation_requested'}):
        return 'do_not_resume'
    if view['status'] == 'completed':
        return 'inspect_local_integration'
    if view['accounting_state'] == 'known_overrun':
        return 'review_retained_proposal'
    if view['accounting_state'] != 'settled':
        return 'reconcile_usage'
    if view['expired']:
        return 'review_retained_handover'
    if view['status'] != 'interrupted':
        return 'inspect_writer'
    if view['decision']:
        return 'resume' if view['decision_recorded'] else 'review_' + view['decision']
    if view['reason_code'] == 'pause_requested':
        return 'resume'
    return 'inspect_blocker'


def status(root, sid, *, detailed=False):
    """Read a ledger snapshot and a separate approval hint. Never contact a remote."""
    sid = session_id(sid)
    missing = {'status': 'not_found', 'session_id': sid, 'next_action': 'inspect_plan'}
    db = shared_state_database(root)
    if not db.is_file():
        return missing
    require(private_state_database(db), 'private_state_database_required')
    key = 'continuation:' + sid
    with closing(sqlite3.connect(db.resolve(strict=True).as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'executions' not in tables:
            return missing
        row = conn.execute('SELECT * FROM executions WHERE idempotency_key=?', (key,)).fetchone()
        if row is None:
            return missing
        run = ExecutionStateStore._record(row)
        env = run.task['envelope']
        require(env['session_id'] == sid, 'checkpoint_session_mismatch')
        tasks = env['task_allowlist']
        cp = run.steps[0].get('checkpoint', {}) if run.steps else {}
        active = cp.get('active') or {}
        tid = active.get('task_id')
        require((tid is None or tid in tasks) and set(cp.get('completed', [])) <= set(tasks),
                'checkpoint_story_mismatch')
        reason = cp.get('reason_code')
        stage = next((stage for code, stage in BLOCKS.items() if tid and reason == code + ':' + tid), None)
        retired = 'continuation_retirements' in tables and conn.execute(
            'SELECT 1 FROM continuation_retirements WHERE session_id=?', (sid,)).fetchone()
        accounting = {'accounting_state': 'unavailable'}
        if {'continuation_budgets', 'continuation_reservations'} <= tables:
            budget = conn.execute('SELECT * FROM continuation_budgets WHERE session_id=?', (key,)).fetchone()
            if budget:
                accounting = DurableBudgetStore._session_usage_view(conn, budget)
        expiry = datetime.fromisoformat(env['expires_at'].replace('Z', '+00:00'))
        claims = [t for t in tasks if t in cp.get('retained_remote_claims', {}) or
                  (t == tid and active.get('remote_claim'))]
        commit = cp.get('last_source_commit')
        view = {
            'schema_version': 1, 'status': 'retired' if retired else run.status,
            'session_id': sid, 'execution_id': run.execution_id, 'updated_at': run.updated_at,
            'tasks': tasks, 'completed': cp.get('completed', []), 'active_task_id': tid,
            'phase': active.get('phase'), 'reason_code': reason, 'decision': stage,
            'cancel_requested': bool(run.task.get('cancel_requested')),
            'pause_requested': bool(run.task.get('pause_requested')),
            'claims': claims, 'claims_verified_remotely': False,
            'waiting_dependencies': cp.get('waiting_dependencies', {}),
            'excluded': cp.get('excluded', {}), 'expires_at': env['expires_at'],
            'expired': expiry <= datetime.now(timezone.utc), 'limits': env['limits'],
            'accounting_state': accounting['accounting_state'],
            'provider_invocations': accounting.get('invocations'),
            'actual_tokens': accounting.get('actual_reported'),
            'last_integration_commit': commit if commit and re.fullmatch('[a-f0-9]{40,64}', commit) else None,
            'receipts': _receipts(conn, key, tasks, detailed), 'release_approved': False,
        }
    # Only a hint for the owner. Native continuation verifies the immutable
    # references and exact artifacts again, including after interrupted writes.
    view['decision_recorded'] = False
    approval_db = db.parent / 'approvals.db'
    if stage and approval_db.is_file():
        ref = independent.decision_namespace(env, sid, tid) + '-' + stage
        approval = ApprovalStore(approval_db, read_only=True).lookup(ref)
        view['decision_recorded'] = bool(approval and approval.get('action') == 'quality.assess'
                                         and approval.get('principal') == 'quality')
    view['next_action'] = _next(view)
    return view


def _show(value):
    print(json.dumps(value, indent=2), flush=True)


def _prompt(message):
    require(sys.stdin.isatty() and sys.stdout.isatty(), 'interactive_owner_terminal_required')
    return input(message).strip()


def _owner():
    import pwd
    owner = pwd.getpwuid(os.geteuid()).pw_name
    independent.owner_required(owner)
    return owner


def _confirm(label, identity, value):
    _show(value)
    phrase = label + ' ' + identity[:16]
    require(_prompt('After reviewing the exact scope, type ' + phrase + ' to proceed, or Enter to stop. ') == phrase,
            'owner_confirmation_declined')


def _plan(root, sid):
    directory = shared_state_root(root) / 'plans' / session_id(sid)
    env = validate_envelope(json.loads(_read(directory / 'session.json')), root)
    require(env['session_id'] == sid and env['authority_role'] == 'session'
            and 1 <= len(env['task_allowlist']) <= 3, 'finite_session_plan_required')
    sources = {c['scope']['source_root'] for c in env['capabilities']
               if c['scope'].get('resource') == 'continuation_session'}
    require(len(sources) == 1, 'goal_source_scope_mismatch')
    return directory / 'preview.json', env, Path(sources.pop())


def _run(root, sid, env, source):
    outcome = run_session(env, source, approval_ref=sid + '-owner', root=root)
    view = status(root, sid)
    # Keep immediate denials even when they precede a durable checkpoint.
    return {'status': outcome['status'], 'reason_code': outcome.get('reason_code'),
            'warning': outcome.get('operator_warning'), 'handover': view}


def start(root, sid):
    """Review and authorise one exact frozen goal, then enter native continuation."""
    require(status(root, sid)['status'] == 'not_found', 'session_already_started_use_status')
    path, env, source = _plan(root, sid)
    owner = _owner()
    bundle = json.loads(_read(path))
    identity, records = approval_records(path, owner, root)
    require(bundle['parent'] == env and bundle == json.loads(_read(path)),
            'plan_changed_during_review')
    plans = bundle['plans']
    tid = env['task_allowlist'][0]
    coding = plans[tid]['input']['coding']
    kind = ('retained' if bundle['status'] == 'retained_preview' else
            'rework' if 'rework' in coding else 'corrective_overrun' if 'rework_recovery' in coding else 'native')
    require(bundle['status'] in {'preview', 'retained_preview'} and
            (kind == 'native' or len(plans) == 1), 'unsupported_handover_scope')
    tasks = {t['id']: t for t in flatten_items(load_planning_baseline(source).backlog)}
    _confirm('start', identity, {
        'owner': owner, 'session_id': sid, 'mode': kind, 'source': str(source),
        'controller_commit': env['controller_commit'], 'initial_baseline_sha': env['initial_baseline_sha'],
        'milestones': env['milestone_allowlist'], 'expires_at': env['expires_at'], 'limits': env['limits'],
        'coordination': env.get('coordination'), 'remote_claim_writes': bool(env.get('coordination')),
        'transfers_prior_claim': kind != 'native', 'retires_prior_session': kind in {'rework', 'corrective_overrun'},
        'quality_merge_acceptance_release_approved': False, 'full_preview': str(path),
        'envelope_digest': identity, 'approvals': [record['approval_ref'] for record in records],
        'plans': {task: {'milestone': plan['input']['milestone_id'],
                         'review': _review_scope(tasks[task]),
                         'edit_scope': plan['input']['coding']['edit_scope'],
                         'integration': plan['next_source_root'],
                         'provider': plan['input']['coding']['provider'],
                         'model': plan['input']['coding']['model'],
                         'budget': plan['task_envelope']['limits'],
                         'plan_sha256': env['execution_plans'][task]['sha256']}
                  for task, plan in plans.items()},
    })
    require(approval_records(path, owner, root) == (identity, records)
            and bundle == json.loads(_read(path)), 'reviewed_goal_changed')
    if kind == 'rework':
        from engine.quality_rework import authorise
        authorise(root, path, owner, identity)
    elif kind == 'corrective_overrun':
        from engine.rework_overrun_recovery import authorise
        authorise(root, path, owner, identity)
    else:
        approve_goal(path, owner, identity, root)
        if kind == 'retained':
            independent.handover(root, path, owner, identity)
    return _run(root, sid, env, source)


def resume(root, sid):
    view = status(root, sid)
    if view['status'] == 'completed':
        return view
    require(view['status'] in {'interrupted', 'running'} and not view['expired']
            and view['accounting_state'] == 'settled' and view['next_action'] != 'do_not_resume',
            'inspect_checkpoint_before_resume')
    _, env, source = _plan(root, sid)
    # Re-enter the same execution ID. The native lock, approval fingerprint,
    # claim, lifecycle, source, expiry and effect checks remain authoritative.
    return _run(root, sid, env, source)


def review(root, sid):
    """Take one human decision, never pre-approve the following checkpoint."""
    view = status(root, sid)
    stage = view.get('decision')
    require(stage and (view['next_action'] == 'review_' + stage or
                       (view['next_action'] == 'resume' and view['decision_recorded'])),
            'independent_checkpoint_required')
    owner = _owner()
    judgments = rationale = None
    if stage == 'quality':
        facts = independent.quality_report(root, sid)
        _show(facts)
        require(not facts['report']['findings'], 'unresolved_preparation_findings')
        judgments = {}
        for category in sorted((independent.REQUIRED_CATEGORIES - {'tests'}) | {'coverage'}):
            require(_prompt('Type passed only if independently verified for ' + category +
                            ', otherwise Enter to stop. ') == 'passed', 'independent_review_not_passed')
            evidence = _prompt('Evidence reviewed, at least 10 characters. ')
            reason = _prompt('Why does it pass? At least 20 characters. ')
            judgments[category] = {'status': 'passed', 'reviewed_evidence': evidence, 'rationale': reason}
    elif stage == 'acceptance':
        _, _, _, tid, _, _, checkpoint, _ = independent.checkpoint(root, sid)
        result = checkpoint['engineering_result']
        integration = Path(result['integration_path'])
        task = next(t for t in flatten_items(load_planning_baseline(integration).backlog) if t['id'] == tid)
        _show({'task_id': tid, 'acceptance_criteria': task['acceptance_criteria'],
               'integration': str(integration), 'postcheck_evidence_ref': result['postcheck_evidence_ref']})
        rationale = _prompt('Explain whole-story acceptance against the evidence or Enter to stop. ')
    preview = independent.build(root, sid, stage, owner, judgments, rationale)
    if stage == 'quality':
        require(preview['artifact']['preparation'] == facts['report']
                and preview['artifact']['preparation_execution_id'] == facts['preparation_execution_id']
                and preview['artifact']['task_id'] == view['active_task_id'], 'reviewed_preparation_changed')
    elif stage == 'acceptance':
        require(preview['integrated'] == str(integration)
                and preview['postcheck_evidence_ref'] == result['postcheck_evidence_ref']
                and preview['artifact']['tasks'][0]['task_id'] == tid == view['active_task_id'],
                'reviewed_integration_changed')
    else:
        require(preview['artifact']['task_id'] == view['active_task_id'], 'reviewed_merge_changed')
    identity = digest(preview)
    _confirm(stage, identity, preview)
    return independent.endorse(root, sid, stage, owner, identity, judgments, rationale)


def guide(root, sid, outcome):
    """Stop on every exception or repeated stage. A review never approves the next stage."""
    seen = set()
    while outcome.get('status') == 'blocked':
        view = outcome.get('handover') or {}
        tid, stage = view.get('active_task_id'), view.get('decision')
        if (not stage or view.get('next_action') != 'review_' + stage
                or not tid or tid not in view['tasks'] or view['session_id'] != sid
                or view['reason_code'] != outcome.get('reason_code')):
            break
        if (tid, stage) in seen or len(seen) >= 3 * len(view['tasks']):
            return {**outcome, 'warning': 'repeated_decision_inspect_checkpoint'}
        seen.add((tid, stage))
        _show({'session_id': sid, 'task_id': tid, 'stage': stage, 'completed': view['completed']})
        result = review(root, sid)
        _show(result)
        require(result.get('status') == 'independent_decision_recorded' and result.get('stage') == stage,
                'review_receipt_required')
        outcome = resume(root, sid)
    return outcome


def _dispatch(root, args):
    command = args.command
    if command == 'queue':
        return queue(args.source, args.milestone)
    if command == 'check-batch':
        return check_batch(args.source, args.task)
    if command == 'sequence':
        return sequence_review(status(root, args.session, detailed=True))
    if command == 'prepare':
        options = vars(args).copy()
        options.pop('command')
        return prepare(root, options.pop('source'), options.pop('task'), **options)
    sid = session_id(args.session)
    if command in {'status', 'handover'}:
        return status(root, sid, detailed=command == 'handover')
    if command in {'start', 'resume'}:
        outcome = start(root, sid) if command == 'start' else resume(root, sid)
        return guide(root, sid, outcome) if args.guide else outcome
    if command == 'review':
        result = review(root, sid)
        if args.resume:
            _show(result)
            return resume(root, sid)
        return result
    if command in {'pause', 'cancel'}:
        require(status(root, sid)['status'] == 'running', 'running_session_required')
        outcome = control_session(sid, command, root)
        return {'status': outcome['status'], 'session_id': sid,
                'reason_code': outcome.get('reason_code') or (outcome.get('error') or {}).get('code')}
    if command == 'rework':
        from engine.quality_rework import prepare as prepare_rework
        feedback = _prompt('Describe the reviewed defect and required regression within the existing scope. ')
        result = prepare_rework(root, sid, feedback)
    elif command == 'retain':
        from engine.retained_continuation import preview
        result = preview(root, sid)
    elif command == 'recover-overrun':
        from engine.rework_overrun_recovery import prepare as recover
        result = recover(root, sid)
    else:
        raise ValueError('unsupported_command')
    return {k: result[k] for k in ('status', 'session_id', 'old_session', 'preview', 'preview_path',
            'approval_digest', 'parent_digest', 'provider_invocations', 'expires_at') if k in result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    listing = commands.add_parser('queue', help='Read planning candidates and blockers without spending authority')
    listing.add_argument('--source', type=Path, default=ROOT)
    listing.add_argument('--milestone', action='append')
    inspect = commands.add_parser('check-batch', help='Check three explicit stories without dispatch')
    inspect.add_argument('--source', type=Path, default=ROOT)
    inspect.add_argument('--task', action='append', required=True)
    sequence = commands.add_parser('sequence', help='Check the continuity of a retained three-story run')
    sequence.add_argument('session')
    planning = commands.add_parser('prepare', help='Create a private finite plan, with no approval or provider use')
    for name in ('source', 'workspace', 'trees'):
        planning.add_argument('--' + name, type=Path, required=True)
    planning.add_argument('--interpreter', type=Path, default=Path(os.path.abspath(sys.executable)))
    planning.add_argument('--task', action='append', required=True)
    for name in ('author-name', 'author-email'):
        planning.add_argument('--' + name, required=True)
    for name in ('input-tokens', 'output-tokens', 'seconds', 'duration', 'max-context-bytes'):
        planning.add_argument('--' + name, type=int, required=True)
    planning.add_argument('--remote', default='origin')
    for name in ('start', 'resume', 'review', 'pause', 'cancel', 'status', 'handover', 'rework', 'retain', 'recover-overrun'):
        sub = commands.add_parser(name)
        sub.add_argument('session')
        if name in {'start', 'resume'}:
            sub.add_argument('--guide', action='store_true',
                             help='Prompt at each independent decision and continue only after endorsement')
        if name == 'review':
            sub.add_argument('--resume', action='store_true', help='Resume only after this decision is recorded')
    args = parser.parse_args(argv)
    try:
        value = _dispatch(ROOT, args)
    except commission._SelectionRejected as exc:
        value = {'status': 'blocked', 'reason_code': 'selected_stories_not_admissible',
                 'blocked_stories': exc.blocked_stories, 'deferred_dependencies': exc.deferred_dependencies}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error,
            EOFError, StopIteration, subprocess.SubprocessError) as exc:
        code = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r'[a-zA-Z0-9_:.,-]{1,180}', str(exc)) else type(exc).__name__
        value = {'status': 'blocked', 'reason_code': code}
    _show(value)
    return 2 if value['status'] in {'blocked', 'denied', 'failed', 'not_found', 'error', 'rejected'} else 0


if __name__ == '__main__':
    raise SystemExit(main())
