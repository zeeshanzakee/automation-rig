"""Opt-in scope adapter for signed, finite native story operations.

This module never grants a permission or fabricates an approval. It translates
an authenticated native operation to an exact operator-approved resource; the
existing grant store, permission evaluator and ApprovalStore decide authority.
Concrete tool resource/argv guards and independent quality approvals still run.
"""
from contextvars import ContextVar
from pathlib import Path
import json
from engine.permissions import PermissionDecision

operation_context=ContextVar('registered_operation_context',default=None)
task_authority_context=ContextVar('task_authority_context',default=None)
permission_poll=ContextVar('registered_permission_poll',default=False)
POLICY='registered_task_operations_v1'


def operation_scope(parent,task,task_id,tool_id,permission):
    result={'resource':'registered_task_operation','workspace_id':'rig-build','session_id':task['session_id'],
        'task_id':task_id,'tool_id':tool_id,'permission':permission,
        'controller_source':parent['source_fingerprint'],'lineage_origin':parent['target_fingerprint'],
        'workspace_root':parent['workspace_root'],'worktree_root':parent['worktree_root']}
    if tool_id=='testing.run' and permission=='network.local':
        from engine.test_network import scope
        network=scope(task_id,'')
        if network is None:raise ValueError('test_network_profile_missing')
        result.update({k:network[k] for k in ('profile','host','protocol','ports')})
    return result


def _under(value,roots):
    if not isinstance(value,str) or not value:return False
    p=Path(value)
    try:return p.is_absolute() and p.resolve()==p and any(p.is_relative_to(r) for r in roots)
    except (OSError,ValueError):return False


def _shared_git_identity(scope, tool, permission, controller, worktrees, context):
    """A shared common-dir identifier is not the worktree write destination."""
    if (tool,permission) not in {('git.stage','git.stage'),('git.commit','git.commit'),('git.merge','git.merge')}:
        return False
    from engine.git_source_identity import _git
    from engine.git_lifecycle import valid_git_ref, _slug
    import subprocess
    target=scope.get('target_path' if tool=='git.merge' else 'repository_path' if tool=='git.commit' else 'path')
    branch=scope.get('branch')
    identity=scope.get('repository_id')
    if not (_under(target,[worktrees]) and not _under(target,[controller])
            and _under(identity,[controller]) and isinstance(branch,str)
            and valid_git_ref(branch) and branch.startswith('rig/')):
        return False
    try:
        native=context['state_store'].get_execution_by_key(context['effect'])
        if native is None or native.task.get('workflow',{}).get('id')!='engineering_story':
            return False
        inp=native.task['input']
        specs=[inp['integration']] if tool=='git.merge' else [inp['worktree'],inp['integration']]
        if not any(spec['target_path']==target and spec['backlog_id']==context['task_id']
                   and branch=='rig/'+_slug(spec['workspace_id'])+'/'+_slug(spec['workspace_type'])+'/'+_slug(spec['backlog_id'])
                   for spec in specs):
            return False
        def query(path,*args):
            return _git(Path(path),*args).decode().strip()
        return (query(controller,'rev-parse','--path-format=absolute','--git-common-dir')==identity
                and query(target,'rev-parse','--path-format=absolute','--git-common-dir')==identity
                and query(target,'rev-parse','--show-toplevel')==target
                and query(target,'symbolic-ref','--short','HEAD')==branch
                and query(controller,'branch','--show-current')!=branch)
    except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError):
        return False


def authorised_scope(context,principal,workflow,permission,registration,scope):
    """Fail closed unless a live native frame and bounded resource guard match."""
    parent=context['parent'];task=context['task'];task_id=context['task_id']
    admission=context.get('live_admission',context['admission']) if permission_poll.get() else context['admission']
    reason=admission()
    if reason:raise ValueError(reason)
    frame=operation_context.get()
    host_admission=(principal=='operator_runtime' and workflow=='registered_workflow_runtime'
        and registration.get('id')=='process.execute' and permission=='process.execute'
        and scope.get('resource')=='workflow_runtime' and scope.get('workflow_id')=='engineering_story')
    if host_admission and scope.get('execution_id'):
        owner=context['state_store'].get_execution(scope['execution_id'])
        if owner is None or owner.idempotency_key!=context['effect']:raise ValueError('story_runtime_identity_mismatch')
    if not host_admission:
        if (not isinstance(frame,dict) or not (frame.get('idempotency_key')==context['effect']
                or frame.get('idempotency_key','').startswith(context['effect']+':'))):
            raise ValueError('native_operation_context_required')
        if frame.get('host_executor')=='engineering_story':
            if permission not in {'filesystem.read','approval.read'}:raise ValueError('host_operation_not_permitted')
        else:
            if frame.get('tool_id')!=registration.get('id'):raise ValueError('registered_operation_identity_mismatch')
            record=context['state_store'].get_execution(frame['execution_id'])
            if record is None or record.current_step!=frame['step_id'] or record.idempotency_key!=frame['idempotency_key']:
                raise ValueError('native_operation_not_active')
    if scope.get('workspace_id','rig-build')!='rig-build' or scope.get('task_id',task_id)!=task_id:
        raise ValueError('operation_task_scope_mismatch')
    workspace=Path(parent['workspace_root']).resolve();worktrees=Path(parent['worktree_root']).resolve()
    controller=Path(context['repo_root']).resolve();source=Path(context['source_root']).resolve()
    if (workspace==Path('/') or worktrees==Path('/') or controller.is_relative_to(worktrees)
            or worktrees.is_relative_to(controller)):
        raise ValueError('protected_authority_boundary')
    from engine.runtime_paths import shared_state_root,shared_state_database
    approval_db=shared_state_root(controller)/'state/approvals.db'
    state_db=shared_state_database(controller)
    for key in ['branch','target_branch','expected_branch','expected_target_branch']:
        branch=scope.get(key)
        if permission not in {'git.read','filesystem.read'} and isinstance(branch,str) and branch in {'main','master','stable'}:
            raise ValueError('protected_source_branch')
    if permission.startswith('filesystem.') or permission in {'evidence.read','evidence.write','backlog.read','backlog.transition','git.read','git.stage','git.commit','git.merge','git.worktree','git.branch'}:
        paths=[]
        for key in ['path','source_root','repository_path','worktree_path','target_path','cwd','worktree','repository_id']:
            if key in scope:
                if key=='repository_id' and _shared_git_identity(scope,registration.get('id'),permission,controller,worktrees,context):
                    continue
                paths.append(scope[key])
        if 'paths' in scope:
            try:
                base=scope.get('path',scope.get('cwd',scope.get('repository_path')))
                for value in json.loads(scope['paths']):
                    p=Path(value)
                    if not p.is_absolute():
                        if not isinstance(base,str) or not Path(base).is_absolute() or '..' in p.parts:
                            raise ValueError('operation_paths_invalid')
                        p=Path(base)/p
                    paths.append(str(p))
            except (ValueError,TypeError):raise ValueError('operation_paths_invalid')
        read_only=permission in {'filesystem.read','filesystem.discover','evidence.read','backlog.read','git.read'}
        roots=[workspace,controller] if read_only else [worktrees]
        if permission.startswith('git.'):roots=[workspace]
        if read_only and context.get('interpreter_environment'):roots.append(Path(context['interpreter_environment']).resolve())
        if permission=='backlog.transition':roots.append(source)
        if any(not _under(p,roots) for p in paths):raise ValueError('operation_path_outside_envelope')
        if not read_only and any(_under(p,[controller]) for p in paths):raise ValueError('trusted_runtime_write_denied')
    if registration.get('id')=='delivery.select_next' and scope.get('source_root')!=str(source):
        raise ValueError('authoritative_source_scope_mismatch')
    if permission=='approval.read' and scope.get('path')!=str(approval_db):raise ValueError('approval_store_scope_mismatch')
    if permission=='telemetry.publish' and scope.get('path')!=str(state_db):raise ValueError('usage_store_scope_mismatch')
    if permission=='process.execute' and scope.get('resource')=='process':
        cwd=scope.get('cwd')
        if cwd is not None and not _under(cwd,[workspace]):raise ValueError('process_cwd_outside_envelope')
        executable=scope.get('executable')
        if executable is not None and Path(executable).name.casefold() in {'sh','bash','zsh','fish','pwsh','powershell'}:
            raise ValueError('shell_execution_prohibited')
        if executable is not None and executable not in parent.get('approved_executables',[]):
            raise ValueError('process_executable_not_approved')
    if registration.get('id')=='testing.run' and permission=='network.local':
        from engine.test_network import scope as network_scope
        if (principal!='testing' or workflow!='improve_rig' or
                scope.get('path')!=record.task.get('input',{}).get('workspace_root') or
                not _under(scope.get('path'),[worktrees]) or
                scope!=network_scope(task_id,scope.get('path'))):
            raise ValueError('test_network_scope_mismatch')
    raw=dict(scope)
    explicit=any(c['principal']==principal and c['workflow']==workflow and c['permission']==permission
                 and c['scope']==raw for c in task['capabilities'])
    if explicit:return raw
    if parent.get('operation_authority')!=POLICY or task.get('operation_authority')!=POLICY:
        raise ValueError('task_operation_not_in_envelope')
    projected=operation_scope(parent,task,task_id,registration['id'],permission)
    if not any(c['principal']==principal and c['workflow']==workflow and c['permission']==permission
               and c['scope']==projected for c in task['capabilities']):
        raise ValueError('registered_task_operation_not_approved')
    return projected
