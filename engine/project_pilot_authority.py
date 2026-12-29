"""Host-only binding for the single CSV commissioning lane."""
from contextvars import ContextVar
import re

FLOW = "project_native_csv"
WORKSPACE = "showcase-csv"
TASK = "PRJ-001"
coding = ContextVar("csv_coding_authority", default=None)
stage = ContextVar("csv_stage_authority", default=None)


def coding_authorised(payload):
    from engine.project_pilot import SCOPE
    entry = coding.get()
    if payload.get("workflow_id") == "project_native_json":
        return bool(entry and len(entry)==3 and entry[0]==payload and entry[1]()
                    and entry[2]==payload["workspace_id"] and valid_project(entry[2])
                    and payload.get("task_id")=="PRJ-001" and payload.get("edit_scope")==["src/report.py"]
                    and payload.get("deterministic_edit") is None and payload.get("transport_mode")=="cli_only")
    return bool(entry and entry[0] == payload and entry[1]()
                and payload.get("workspace_id") == WORKSPACE
                and payload.get("workflow_id") == FLOW and payload.get("task_id") == TASK
                and tuple(payload.get("edit_scope", ())) == SCOPE
                and payload.get("deterministic_edit") is None and payload.get("transport_mode") == "cli_only")

def valid_project(value):
    return (isinstance(value,str) and value not in (WORKSPACE,"rig-build")
            and bool(re.fullmatch("[a-z][a-z0-9-]{1,47}",value)))


def identity(plan):
    if plan.get("profile")=="mac-records-v1" and valid_project(plan["project_id"]):
        return plan["project_id"], "project_local_records", ()
    if plan.get("profile")=="json-cli-v1":
        if not valid_project(plan["project_id"]):
            raise ValueError("invalid_project")
        return plan["project_id"], "project_native_json", ("src/report.py",)
    from engine.project_pilot import SCOPE
    return WORKSPACE, FLOW, SCOPE
local_stage=ContextVar("local_release",default=None)
