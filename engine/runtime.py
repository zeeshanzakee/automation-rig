"""Trusted host controls for the existing registered persistent workflow runner."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import fcntl
import os
from pathlib import Path

from jsonschema import Draft202012Validator

from engine.registry import ROOT
from engine.state import ExecutionStateStore
from engine.permissions import PermissionDecision
from engine.workflow import execute_workflow, validate_workflow, _registry_pins


def operate(request, *, state_store: ExecutionStateStore, permission_check, repo_root=ROOT):
    """Serialize execution writers while leaving cooperative controls available."""
    if not isinstance(request, dict) or not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "error": {"code": "invalid_runtime_operation"}}
    try:
        schema = json.loads((ROOT / 'contracts/runtime-operation.v1.schema.json').read_text())
        if Path(repo_root).resolve() != ROOT.resolve() or not Draft202012Validator(schema).is_valid(request):
            return {"status": "rejected", "error": {"code": "invalid_runtime_operation"}}
    except (OSError, ValueError, TypeError):
        return {"status": "blocked", "error": {"code": "runtime_contract_unavailable"}}
    if request.get('operation') not in {'start', 'resume', 'recover'}:
        return _operate(request, state_store=state_store, permission_check=permission_check, repo_root=repo_root)
    record = state_store.get_execution(request.get('execution_id', ''))
    key = record.idempotency_key if record else request.get('idempotency_key', '')
    if not isinstance(key, str):
        return {"status": "rejected", "error": {"code": "invalid_runtime_operation"}}
    lock = state_store.database.parent / ('runtime-' + hashlib.sha256(key.encode()).hexdigest() + '.lock')
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "blocked", "error": {"code": "runtime_writer_active"}}
        return _operate(request, state_store=state_store, permission_check=permission_check, repo_root=repo_root)
    finally:
        os.close(fd)


def _operate(request, *, state_store: ExecutionStateStore, permission_check, repo_root=ROOT):
    """Run fixed registered workflows; callbacks originate in the trusted host.

    This is a bootstrap entrypoint, not a generic tool for untrusted workflows.
    Its activation and exact grants are separate operator decisions.
    """
    root = Path(repo_root).resolve()
    def fail(code, status="blocked"):
        return {"status": status, "error": {"code": code}}
    try:
        if root != ROOT.resolve():
            return fail('trusted_runtime_required')
        schema = json.loads((root / 'contracts/runtime-operation.v1.schema.json').read_text())
        if not Draft202012Validator(schema).is_valid(request):
            return fail('invalid_runtime_operation', 'rejected')
        registration = json.loads((root / 'tools/process/manifests/execute.json').read_text())
        if (registration.get('status') != 'active' or registration.get('version') != '1.0.0'
                or registration.get('entrypoint') != 'engine.runtime:operate'):
            return fail('runtime_inactive')
        if not isinstance(state_store, ExecutionStateStore):
            return fail('state_store_required', 'rejected')
        op = request['operation']
        record = state_store.get_execution_by_key(request['idempotency_key']) if op == 'start' else state_store.get_execution(request['execution_id'])
        if op != 'start' and record is None:
            return fail('execution_not_found', 'rejected')
        workflow_id = request['workflow_id'] if op == 'start' else record.task.get('workflow', {}).get('id')
        # A durable identity cannot acquire a different approved envelope on restart.
        if record and record.task.get('runtime_approval_fingerprint') != request['approval_fingerprint']:
            return fail('runtime_approval_changed')
        if record and op == 'start' and (record.task.get('workflow', {}).get('id') != request['workflow_id']
                or record.task.get('input') != request.get('input')
                or record.task.get('runtime_max_duration') != request['max_duration_seconds']):
            return fail('idempotency_key_conflict')
        scope = {'resource': 'workflow_runtime', 'workspace_id': 'rig-build', 'workflow_id': workflow_id}
        if record is not None:
            scope['execution_id'] = record.execution_id
        if record is not None and workflow_id=='continue_backlog':
            envelope=record.task['envelope']
            scope={'resource':'continuation_session','workspace_id':'rig-build',
                'session_id':envelope['session_id'],'source_root':record.task['initial_source_root']}
        permission = 'monitoring.read' if op == 'status' else 'process.cancel' if op in {'pause','cancel'} else 'process.execute'
        decision = permission_check({'permission': permission, 'scope': scope, 'tool_registration': registration})
        if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != 'allowed':
            return fail('runtime_permission_denied', 'denied')
        if op == 'status':
            result={'status': 'success', 'execution_id': record.execution_id, 'execution': {
                'status': record.status, 'current_step': record.current_step,
                'steps': [{'step_id': s['step_id'], 'status': s['status']} for s in record.steps]}}
            if workflow_id=='continue_backlog' and record.steps:
                cp=record.steps[0].get('checkpoint',{});active=cp.get('active') or {}
                result['execution']['session']={'completed_task_ids':cp.get('completed',[]),
                    'active_task_id':active.get('task_id'),'phase':active.get('phase'),
                    'reason_code':cp.get('reason_code'),'excluded':cp.get('excluded',{}),
                    **{k:cp[k] for k in ('priority_revision','priority_warning') if k in cp}}
            return result
        if op in {'pause','cancel'}:
            updated = state_store.request_pause(record.execution_id) if op == 'pause' else state_store.request_cancellation(record.execution_id)
            return {'status': 'pause_requested' if op == 'pause' else 'cancellation_requested', 'execution_id': updated.execution_id}
        if record is not None and workflow_id=='continue_backlog':
            from engine.self_build import continue_backlog
            return continue_backlog(record.task['envelope'],record.task['initial_source_root'],
                state_store=state_store,repo_root=root)
        file = root / 'workflows' / f'{workflow_id}.json'
        if file.is_symlink():
            return fail('workflow_symlink')
        workflow = json.loads(file.read_text())
        if workflow.get('id') != workflow_id or workflow.get('status') != 'active':
            return fail('registered_workflow_unavailable')
        if workflow.get('executor') is not None:
            if (workflow_id!='engineering_story' or workflow.get('executor')!='registered_engineering_story'
                    or workflow.get('steps')!=[] or workflow.get('input_schema_id')!='https://automation-rig.local/contracts/engineering-story-input.v1.schema.json'):
                return fail('host_executor_not_registered')
            return _engineering_story_runtime(workflow,request,record,state_store=state_store,
                permission_check=permission_check,root=root)
        plan = validate_workflow(workflow, root)
        if plan.status != 'ready':
            return fail('registered_workflow_invalid')
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        if record is not None:
            if record.task.get('runtime_workflow_digest') != digest:
                return fail('registered_workflow_changed')
            if record.registry_versions != _registry_pins(plan, root):
                return fail('registry_changed')
            if record.task.get('cancel_requested'):
                return fail('cancellation_requested')
            if record.status == 'reconciliation_required':
                return fail('reconciliation_required')
            if record.current_step is not None:
                # Workflow runner resolves the actual persisted step's recovery policy.
                record = state_store.interrupt_step(record.execution_id)
                if record.status == 'reconciliation_required':
                    return fail('reconciliation_required')
            deadline = datetime.fromisoformat(record.created_at).timestamp() + record.task['runtime_max_duration']
            if datetime.now(timezone.utc).timestamp() >= deadline:
                return fail('runtime_duration_exhausted')
            if record.task.get('pause_requested'):
                record = state_store.clear_pause_request(record.execution_id)
            return execute_workflow(workflow, permission_check=permission_check, state_store=state_store,
                idempotency_key=record.idempotency_key, max_attempts=1,
                time_limit_seconds=deadline-datetime.now(timezone.utc).timestamp(), repo_root=root,
                input_payload=record.task.get('input'), runtime_metadata={k:v for k,v in record.task.items() if k.startswith('runtime_')})
        return execute_workflow(workflow, permission_check=permission_check, state_store=state_store,
            idempotency_key=request['idempotency_key'], max_attempts=1,
            time_limit_seconds=request['max_duration_seconds'], repo_root=root, input_payload=request.get('input'),
            runtime_metadata={'runtime_workflow_digest': digest, 'runtime_max_duration': request['max_duration_seconds'],
                              'runtime_approval_fingerprint': request['approval_fingerprint']})
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return fail('runtime_operation_invalid')


def _engineering_story_runtime(workflow, request, record, *, state_store, permission_check, root):
    """Fixed host adapter; every engineering effect remains in registered children."""
    from engine.workflow import _contract_schemas,_contract_registry
    from engine.evidence import source_fingerprint
    from engine.self_build import execute_engineering_story
    from engine.process import _execution_stop_check
    from datetime import datetime,timezone
    def blocked(code):return {'status':'blocked','error':{'code':code}}
    schemas=_contract_schemas(root)
    schema=schemas.get(workflow.get('input_schema_id'))
    payload=record.task.get('input') if record else request.get('input')
    if schema is None or not Draft202012Validator(schema,registry=_contract_registry(schemas)).is_valid(payload):
        return blocked('engineering_story_input_invalid')
    from engine.operation_authority import task_authority_context
    authority=task_authority_context.get()
    controller_commit=authority['parent'].get('controller_commit') if authority else None
    if controller_commit:
        from engine.git_source_identity import verify_checkout
        if not verify_checkout(root,controller_commit):return blocked('trusted_controller_commit_changed')
    pins={'workflow':hashlib.sha256(json.dumps(workflow,sort_keys=True).encode()).hexdigest(),
          'trusted_source':controller_commit or source_fingerprint(root)['digest'],'host_executor':'1.0.0'}
    if record:
        if record.registry_versions!=pins:return blocked('trusted_story_runtime_changed')
        if record.status=='completed':return record.steps[-1]['checkpoint']['output']
        if record.task.get('cancel_requested'):return blocked('cancellation_requested')
        if (record.steps and record.steps[0]['status']=='completed'
                and record.steps[0].get('checkpoint',{}).get('output',{}).get('status')=='success'):
            state_store.complete_execution(record.execution_id)
            return record.steps[0]['checkpoint']['output']
        if record.current_step:record=state_store.interrupt_step(record.execution_id)
        if record.task.get('pause_requested'):record=state_store.clear_pause_request(record.execution_id)
    else:
        task={'workflow':workflow,'input':payload,'runtime_approval_fingerprint':request['approval_fingerprint'],
              'runtime_max_duration':request['max_duration_seconds']}
        record=state_store.begin_execution(request['idempotency_key'],task,pins)
    checkpoint=record.steps[0].get('checkpoint',{}) if record.steps else {}
    deadline=datetime.fromisoformat(record.created_at).timestamp()+record.task['runtime_max_duration']
    prior_stop=_execution_stop_check.get()
    def stopped():
        current=state_store.get_execution(record.execution_id)
        return ((callable(prior_stop) and prior_stop()) or current.task.get('cancel_requested')
                or current.task.get('pause_requested') or datetime.now(timezone.utc).timestamp()>=deadline)
    if stopped():return blocked('engineering_story_stopped')
    record=state_store.start_step(record.execution_id,'engineering',idempotent=True,checkpoint=checkpoint)
    def save():state_store.save_checkpoint(record.execution_id,checkpoint)
    token=_execution_stop_check.set(stopped)
    from engine.operation_authority import operation_context
    operation_token=operation_context.set({'host_executor':'engineering_story','idempotency_key':record.idempotency_key})
    try:
        try:
            output=execute_engineering_story(payload,state_store=state_store,idempotency_key=record.idempotency_key+':native',
                checkpoint=checkpoint,save_checkpoint=save,approval_fingerprint=record.task['runtime_approval_fingerprint'],
                time_limit_seconds=max(1,int(deadline-datetime.now(timezone.utc).timestamp())),repo_root=root)
        except Exception:
            # Child ledgers retain any ambiguous effects. Never continue or
            # leak temporary authority after an unexpected host exception.
            output={'status':'blocked','reason_code':'engineering_story_reconciliation_required'}
        output['execution_id']=record.execution_id
        checkpoint['output']=output;save()
        if output.get('status')=='success':
            state_store.complete_step(record.execution_id,'engineering',checkpoint)
            state_store.complete_execution(record.execution_id)
        else:state_store.interrupt_step(record.execution_id)
        return output
    finally:
        operation_context.reset(operation_token)
        _execution_stop_check.reset(token)
