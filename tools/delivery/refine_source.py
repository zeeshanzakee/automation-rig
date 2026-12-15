"""Deterministic approved readiness transition on the current isolated source."""
from pathlib import Path
from engine.refinement import transition_task_readiness,isolated_source_branch
from engine.permissions import PermissionDecision
ROOT=Path(__file__).resolve().parents[2]


def run(payload,context):
    source=Path(payload['source_root']);check=context.get('_trusted_permission_check')
    def blocked(reason):return {'status':'blocked','task_id':payload['task_id'],'reason_code':reason}
    if source.is_symlink() or not source.is_absolute() or source.resolve()!=source or source==ROOT:return blocked('protected_source_root')
    if not callable(check):return blocked('trusted_permission_check_missing')
    d=check('git.read',{'resource':'git_repository','workspace_id':'rig-build','task_id':payload['task_id'],'path':str(source)})
    if not isinstance(d,PermissionDecision) or not d.allowed:return blocked('source_git_read_denied')
    if not isolated_source_branch(source):return blocked('protected_source_branch')
    def scoped(permission,scope):
        if scope.get('resource')=='backlog_task':scope={**scope,'path':str(source)}
        return check(permission,scope)
    result=transition_task_readiness(source,payload['task_id'],payload['expected_revision'],permission_check=scoped)
    return {key:value for key,value in result.items() if key in {'status','task_id','reason_code','backlog_revision','blockers','routes','planning_issues'}}
