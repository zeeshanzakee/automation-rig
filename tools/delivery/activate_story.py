"""Native readiness-checked activation of one isolated engineering story."""
from pathlib import Path
from engine.refinement import assess_task_readiness
from engine.backlog import update_task_status
from engine.permissions import PermissionDecision
ROOT=Path(__file__).resolve().parents[2]


def run(payload,context):
    source=Path(payload['source_root'])
    check=context.get('_trusted_permission_check')
    def blocked(reason):return {'status':'blocked','task_id':payload['task_id'],'reason_code':reason}
    if source.is_symlink() or not source.is_absolute() or source.resolve()!=source or source==ROOT:
        return blocked('protected_source_root')
    if not callable(check):return blocked('trusted_permission_check_missing')
    decision=check('git.read',{'resource':'git_repository','workspace_id':'rig-build','task_id':payload['task_id'],'path':str(source)})
    if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!='allowed':
        return blocked('source_git_read_denied')
    try:
        marker=source/'.git'
        if marker.is_symlink():return blocked('protected_source_branch')
        if marker.is_file():
            value=marker.read_text().strip()
            if not value.startswith('gitdir: '):return blocked('source_git_identity_invalid')
            gitdir=(source/value.removeprefix('gitdir: ')).resolve()
        elif marker.is_dir():gitdir=marker
        else:return blocked('source_git_identity_invalid')
        branch=(gitdir/'HEAD').read_text().strip()
        if not branch.startswith('ref: refs/heads/rig/') or branch.rsplit('/',1)[-1] in {'main','master','stable'}:
            return blocked('protected_source_branch')
    except (OSError,ValueError):return blocked('source_git_identity_invalid')
    if not callable(check):return blocked('trusted_permission_check_missing')
    scope={'resource':'backlog_task','workspace_id':'rig-build','task_id':payload['task_id'],'path':str(source)}
    decision=check('backlog.transition',scope)
    if not isinstance(decision,PermissionDecision) or not decision.allowed:return blocked('activation_denied')
    assessment=assess_task_readiness(source,payload['task_id'],permission_check=check)
    if assessment['status']!='ready':return blocked('definition_of_ready_not_passed')
    if assessment['backlog_revision']!=payload['expected_revision']:return blocked('revision_conflict')
    result=update_task_status(source/'rig-build',payload['task_id'],'active',payload['expected_revision'],repo_root=source)
    return {'status':'active' if result.success else 'blocked','task_id':payload['task_id'],'reason_code':result.reason_code,
            'backlog_revision':result.revision}
