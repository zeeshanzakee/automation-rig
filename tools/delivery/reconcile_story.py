"""Registered evidence-driven implementation lifecycle reconciliation."""
from pathlib import Path
from engine.self_build import reconcile_engineering_story
ROOT=Path(__file__).resolve().parents[2]


def run(payload,context):
    check=context.get('_trusted_permission_check')
    if not callable(check):return {'status':'blocked','task_id':payload['task_id'],'reason_code':'trusted_permissions_missing'}
    return reconcile_engineering_story(**payload,permission_check=check,repo_root=ROOT)
