"""Host-only binding for the single CSV commissioning lane."""
from contextvars import ContextVar

FLOW = "project_native_csv"
WORKSPACE = "showcase-csv"
TASK = "PRJ-001"
coding = ContextVar("csv_coding_authority", default=None)
stage = ContextVar("csv_stage_authority", default=None)


def coding_authorised(payload):
    from engine.project_pilot import SCOPE
    entry = coding.get()
    return bool(entry and entry[0] == payload and entry[1]()
                and payload.get("workspace_id") == WORKSPACE
                and payload.get("workflow_id") == FLOW and payload.get("task_id") == TASK
                and tuple(payload.get("edit_scope", ())) == SCOPE
                and payload.get("deterministic_edit") is None and payload.get("transport_mode") == "cli_only")
