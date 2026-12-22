"""Permission-scoped deterministic initial project creation; no AI execution."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
from collections.abc import Mapping
from jsonschema import Draft202012Validator

from engine.foundation import provision
from engine.backlog import validate_backlog, flatten_items
from engine.intake import classify_request
from engine.runtime_paths import shared_state_database
from engine.process import ProcessPolicy, run_process
from engine.permissions import PermissionDecision
from engine.platform_support import portable_component, require_native_effects, NativePlatformUnavailable
from engine.foundation import _configured_port_range

ROOT = Path(__file__).resolve().parents[2]
PERMISSIONS = ('workspace.provision','workspace.read','filesystem.discover','filesystem.read',
               'filesystem.create','filesystem.write','process.execute','telemetry.publish','network.local')


def permission_scopes(payload, root):
    """Finite target, catalogue-read, transaction and exact git-init profile scopes."""
    try:
        request = payload['request']; slug = request['workspace_id']
        if (request['intent'] != 'new_project' or not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', slug)
                or slug == 'rig-build' or not portable_component(slug)):
            return None
        root = Path(root).resolve(strict=True)
        parent = root / 'projects'; target = parent / slug
        if parent.is_symlink() or target.is_symlink():
            return None
        git = Path(shutil.which('git')).resolve(strict=True)
        if not git.is_file(): return None
        database = shared_state_database(root)
        if database.is_relative_to(parent): return None
        identity = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        operation = {'workspace_id':slug,'request_id':request['request_id'],'request_fingerprint':identity}
        transaction = {'resource':'filesystem','path':str(target),'staging_parent':str(parent),
                       'lock_path':str(parent/'.port-allocation.lock'),'operation':'workspace.provision',**operation}
        return {
            'workspace.provision':{'resource':'workspace','path':str(target),**operation},
            'workspace.read':{'resource':'workspace_catalogue','root':str(root),**operation},
            'filesystem.discover':{'resource':'filesystem','path':str(parent),'operation':'workspace_catalogue',**operation},
            'filesystem.read':{'resource':'filesystem','root':str(root),'operation':'workspace_manifest_ports_and_config',**operation},
            'filesystem.create':transaction,'filesystem.write':dict(transaction),
            'process.execute':{'resource':'process','executable':str(git),'cwd_root':str(parent),
                               'argv_profile':'workspace.provision.git-init.v1',**operation},
            'network.local':{'resource':'loopback_port_probe','host':'127.0.0.1','port_range':'-'.join(map(str,_configured_port_range(root))),**operation},
            'telemetry.publish':{'resource':'operational_state','path':str(database),'visibility':'workspace',**operation}}
    except (KeyError, TypeError, ValueError, OSError):
        return None


def _result(status, reason, workspace=None):
    return {'status':status,'reason_code':reason,'workspace':workspace,
            'handoff':None if workspace is None else {'requirements_owner':'requirements','backlog_owner':'delivery',
                'requirements_ref':'requirements/functional.json','backlog_ref':'backlog.json','lifecycle':'proposed'}}


def run(payload, context):
    """Initialise proposed Mary/David-owned records, without impersonating agents."""
    try:
        require_native_effects()
        if (not isinstance(payload, Mapping) or set(payload) != {'request','name','initial_requirements','initial_backlog'}
                or classify_request(payload['request'])['status'] != 'accepted'
                or not isinstance(payload['name'],str) or not payload['name'].strip()):
            return _result('rejected','invalid_provision_request')
        requirements = payload['initial_requirements']; backlog = payload['initial_backlog']
        schema = json.loads((ROOT/'contracts/requirements.v1.schema.json').read_text())
        if list(Draft202012Validator(schema).iter_errors(requirements)) or validate_backlog(backlog):
            return _result('rejected','invalid_initial_documents')
        items = requirements['items']; ids = [i['id'] for i in items]
        if (len(set(ids)) != len(ids) or any(i.get('status','proposed') != 'proposed' for i in items)
                or any(i['status'] != 'proposed' for i in flatten_items(backlog))
                or any(set(i.get('requirement_refs',[]))-set(ids) for i in flatten_items(backlog))):
            return _result('rejected','initial_lifecycle_or_traceability_invalid')
        scopes = permission_scopes(payload, ROOT)
        if scopes is None or not isinstance(context,Mapping):
            return _result('denied','provision_scope_invalid')
        checker = context.get('_trusted_permission_check')
        if context.get('_trusted_permission_scopes') != scopes or not callable(checker):
            return _result('denied','trusted_permission_context_required')
        def allowed(permission):
            decision = checker(permission, scopes[permission])
            return isinstance(decision,PermissionDecision) and decision.allowed and decision.reason_code=='allowed'
        if not all(allowed(p) for p in PERMISSIONS):
            return _result('denied','permission_denied')
        def git_init(stage):
            git = scopes['process.execute']['executable']
            args = ['-c','init.templateDir=','init','-q',str(stage)]
            policy = ProcessPolicy(workspace_root=ROOT,allowed_cwd_roots=(stage,),
                executable_argv_allowlist={git:[args]},
                allowed_environment_keys=frozenset({'GIT_CONFIG_GLOBAL','GIT_CONFIG_NOSYSTEM'}),
                permission_check=lambda _: checker('process.execute',scopes['process.execute']))
            result = run_process({'argv':[git,*args],'cwd':str(stage),
                'env':{'GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_NOSYSTEM':'1'},
                'timeout_seconds':15,'max_output_bytes':8192},policy=policy)
            if result.exit_code != 0 or result.status != 'succeeded':
                raise RuntimeError('controlled_git_init_failed')
        slug = payload['request']['workspace_id']
        def before_publish():
            if not all(allowed(p) for p in PERMISSIONS):
                raise PermissionError('permission_revoked')
        def before_probe():
            if scopes != permission_scopes(payload, ROOT) or not allowed('network.local'):
                raise PermissionError('permission_revoked')
        path = provision(slug,payload['name'],ROOT,initial_requirements=requirements,
                         initial_backlog=backlog,git_initializer=git_init,before_publish=before_publish,before_port_probe=before_probe)
        return _result('provisioned','project_provisioned',{'id':slug,'name':payload['name'],'type':'project','path':str(path)})
    except NativePlatformUnavailable:
        return _result('blocked','platform_native_effects_unavailable')
    except FileExistsError:
        return _result('rejected','workspace_exists')
    except PermissionError as error:
        if error.args == ('permission_revoked',):
            return _result('denied','permission_revoked')
        return _result('blocked','host_capability_denied')
    except (ValueError,KeyError,TypeError):
        return _result('rejected','invalid_provision_request')
    except (OSError,RuntimeError):
        return _result('failed','provision_reconciliation_required')
