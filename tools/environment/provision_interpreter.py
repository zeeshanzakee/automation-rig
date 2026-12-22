"""Prepare an isolated venv from the explicitly approved local runtime environment."""
import hashlib
import json
import os
from pathlib import Path
import sys
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy,run_process
from engine.preflight import resolve_interpreter


def run(payload,context):
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return {'status':'blocked','reason_code':'platform_native_effects_unavailable'}
    from engine.dispatch import _interpreter_provision_scopes
    scopes=_interpreter_provision_scopes(payload)
    check=context.get('_trusted_permission_check')
    def result(status,reason,**details):return {'status':status,'reason_code':reason,**details}
    if not scopes or scopes!=context.get('_trusted_permission_scopes') or not callable(check):return result('blocked','interpreter_scope_invalid')
    def allowed(permission):
        d=check(permission,scopes[permission])
        return isinstance(d,PermissionDecision) and d.allowed and d.reason_code=='allowed'
    if not all(allowed(p) for p in scopes):return result('denied','interpreter_permission_denied')
    source=Path(payload['approved_interpreter']); candidate=Path(payload['candidate_root']); environment=candidate/'.venv'
    config=source.parent.parent/'pyvenv.cfg'
    if hashlib.sha256(config.read_bytes()).hexdigest()!=payload['expected_config_sha256']:return result('blocked','approved_interpreter_changed')
    marker=environment/'.rig-interpreter.json'
    identity={'source':str(source),'config_sha256':payload['expected_config_sha256'],'version':sys.version.split()[0]}
    if environment.exists():
        if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text())!=identity:return result('blocked','interpreter_environment_reconciliation_required')
        resolved=resolve_interpreter(candidate)
        if resolved.source!='workspace_venv':return result('blocked','candidate_interpreter_unavailable')
        return result('reused','approved_local_environment',interpreter_path=str(environment/'bin/python'))
    argv=[str(source),'-m','venv','--without-pip','--symlinks',str(environment)]
    expected=scopes['process.execute']
    def process_check(request):
        if (request.get('executable')!=expected['executable'] or request.get('cwd')!=str(candidate)
                or request.get('argv')!=argv[1:]):return PermissionDecision(False,'explicit_deny')
        return check('process.execute',expected)
    policy=ProcessPolicy(workspace_root=candidate,allowed_cwd_roots=(candidate,),
        executable_argv_allowlist={str(source):[argv[1:]]},allowed_environment_keys=frozenset(),permission_check=process_check)
    created=run_process({'argv':argv,'cwd':str(candidate),'env':{},'timeout_seconds':60,'max_output_bytes':65536},policy=policy)
    if created.status!='succeeded':return result('blocked','interpreter_creation_failed')
    # Reuse only the approved installed packages; no pip, downloads, credentials,
    # grants, activation or protected runtime state are copied into the candidate.
    packages=list((source.parent.parent/'lib').glob('python*/site-packages'))
    if (len(packages)!=1 or not packages[0].is_dir() or packages[0].is_symlink()
            or not packages[0].resolve().is_relative_to(source.parent.parent.resolve())):
        return result('blocked','approved_packages_unavailable')
    if hashlib.sha256(config.read_bytes()).hexdigest()!=payload['expected_config_sha256']:
        return result('blocked','approved_interpreter_changed')
    destination=environment/'lib'/packages[0].parent.name/'site-packages'
    if not allowed('filesystem.create') or not allowed('filesystem.read'):return result('denied','interpreter_permission_revoked')
    if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):return result('blocked','candidate_package_conflict')
    destination.rmdir();destination.symlink_to(packages[0],target_is_directory=True)
    if not allowed('filesystem.create'):return result('denied','interpreter_permission_revoked')
    fd=os.open(marker,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as stream:json.dump(identity,stream,sort_keys=True);stream.flush();os.fsync(stream.fileno())
    if resolve_interpreter(candidate).source!='workspace_venv':return result('blocked','candidate_interpreter_unavailable')
    return result('created','approved_local_environment',interpreter_path=str(environment/'bin/python'))
