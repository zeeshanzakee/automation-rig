"""Bounded analysis of explicitly supplied, scoped inputs.

Nothing here installs grants, reads project files, claims authoritative evidence
or performs a project effect. Tools use the trusted registered dispatcher.
"""
from __future__ import annotations
import hashlib,json,re
from pathlib import Path
from engine.permissions import PermissionDecision
from engine.publish_preflight import SECRET
from tools.workspace.discover import valid_workspace_id
from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]
LIMIT=262144

def canonical(value):return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False,ensure_ascii=True).encode("utf-8")
def digest(value):return hashlib.sha256(canonical(value)).hexdigest()
def exact_scope(payload,tool_id,permissions):
    try:
        if set(payload)!={"workspace_id","input"} or not valid_workspace_id(payload["workspace_id"]):return None
        raw=canonical(payload)
        if len(raw)>LIMIT or SECRET.search(raw):return None
        return {p:{"resource":"commissioning_input","workspace_id":payload["workspace_id"],"operation":tool_id,
                   "request_sha256":hashlib.sha256(raw).hexdigest()} for p in permissions}
    except (ValueError,TypeError,KeyError,RecursionError):return None

def evaluate(payload,context,tool_id,permissions,operation):
    try:
        scopes=exact_scope(payload,tool_id,permissions);check=context.get("_trusted_permission_check")
        def auth():
            if not scopes or context.get("_trusted_permission_scopes")!=scopes or not callable(check):raise ValueError("scope")
            if any(not isinstance(d:=check(p,s),PermissionDecision) or not d.allowed or d.reason_code!="allowed" for p,s in scopes.items()):raise ValueError("permission")
        auth()
        schema_path=ROOT/"contracts"/("commission-"+tool_id.replace(".","-")+"-input.v1.schema.json")
        if not Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).is_valid(payload):raise ValueError("contract")
        result=operation(payload["input"])
        if not isinstance(result,dict) or len(canonical(result))>LIMIT or SECRET.search(canonical(result)):raise ValueError("result")
        auth()
        return {"status":"ok","reason_code":"analysis_complete","basis":"supplied_input_not_independent_acceptance",
                "request_sha256":digest(payload),"result":result}
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,RecursionError,OverflowError,SyntaxError):
        return {"status":"blocked","reason_code":"invalid_input_or_authority"}

def unique(rows,key="id"):
    result={}
    for row in rows:
        k=row[key]
        if k in result:raise ValueError("duplicate_identity")
        result[k]=row
    return result

def safe_relative(path):
    if not isinstance(path,str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*",path):return False
    return not any(x in {".",".."} or x.startswith(".git") or x.lower() in {".env","credentials.json","auth.json"} for x in path.split("/"))
