"""Dependency scheduling over the authoritative backlog, without lifecycle writes."""
from engine.backlog import dependency_is_satisfied, flatten_items


def pending_dependencies(backlog, candidates):
    by_id = {item['id']: item for item in flatten_items(backlog)}
    return {tid: unresolved for tid in candidates
            if (unresolved := sorted(dep for dep in by_id.get(tid, {}).get('dependencies', [])
                                      if not dependency_is_satisfied(by_id.get(dep))))}


def goal_candidates(backlog, requested, readiness, milestone):
    """Admit ready work and a finite reachable dependency closure.

    Only dependency-only blockers can be deferred. No readiness or lifecycle
    state is changed: actual admission remains the registered DoR gate.
    """
    by_id = {item['id']: item for item in flatten_items(backlog)}
    pending = pending_dependencies(backlog, requested)
    milestones = tuple(milestone) if isinstance(milestone, (list, tuple)) else (milestone,)
    admissible = {}
    for tid in requested:
        task = by_id.get(tid, {})
        result = readiness[tid]
        if (task.get('milestone_ref') in milestones and task.get('type') == 'implementation'
                and task.get('dispatchable') is True and not task.get('subtasks')
                and result.status in {'proposed', 'ready'}
                and (result.dor_passed or set(result.blockers) == {'dependency_not_verified'})):
            admissible[tid] = task
    reachable = set()
    while True:
        additions = {tid for tid in admissible if tid not in reachable
                     and set(pending.get(tid, [])) <= reachable}
        if not additions:
            break
        reachable.update(additions)
    return ([admissible[tid] for tid in requested if tid in reachable],
            {tid: pending[tid] for tid in requested if tid in reachable and tid in pending})
