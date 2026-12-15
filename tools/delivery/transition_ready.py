"""Canonical deterministic DoR and readiness CAS; no approval fabrication."""
from pathlib import Path
from engine.refinement import transition_task_readiness
ROOT=Path(__file__).resolve().parents[2]


def run(payload, context):
    check=context.get('_trusted_permission_check')
    if not callable(check):
        return {'status':'denied','task_id':payload['task_id'],'reason_code':'trusted_permission_check_missing'}
    return transition_task_readiness(ROOT,payload['task_id'],payload['expected_revision'],permission_check=check)
