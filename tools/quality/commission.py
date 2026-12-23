"""Conservative review checks; not Solomon's independent native gate."""
import ast,hashlib
from engine.commissioned_inputs import safe_relative,unique
from tools.testing.commission import coverage

def static(v):
    issues=[]
    for row in unique(v["files"],"path").values():
        path=row["path"]
        if not safe_relative(path):raise ValueError("path")
        if not path.endswith(".py"):issues.append({"path":path,"line":0,"code":"unsupported_language"});continue
        try:tree=ast.parse(row["source"])
        except SyntaxError as e:issues.append({"path":path,"line":e.lineno or 0,"code":"syntax_error"});continue
        for n in ast.walk(tree):
            if isinstance(n,ast.ExceptHandler) and n.type is None:issues.append({"path":path,"line":n.lineno,"code":"bare_except"})
            if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in {"eval","exec"}:issues.append({"path":path,"line":n.lineno,"code":"dynamic_execution"})
            if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr in {"loads","load"} and isinstance(n.func.value,ast.Name) and n.func.value.id in {"pickle","marshal"}:issues.append({"path":path,"line":n.lineno,"code":"unsafe_deserialisation_review"})
    return {"findings":issues,"checked_files":len(v["files"]),"gate_passed":False,"complete_scan":False}
def security(v):
    findings=[]
    for r in unique(v["findings"]).values():
        if r["severity"] in {"critical","high"} or r["status"] not in {"closed","false_positive"}:findings.append(r["id"])
    return {"open_or_high":sorted(findings),"scanner_evidence_verified":False,"gate_passed":False}
def policies(v):
    expected=unique(v["policies"]);observed=unique(v["observations"])
    missing=sorted(set(expected)-set(observed));mismatch=sorted(k for k in expected.keys()&observed.keys() if expected[k]["expected"]!=observed[k]["observed"])
    return {"missing":missing,"mismatched":mismatch,"unknown":sorted(set(observed)-set(expected)),"gate_passed":False}
def review(v):
    requested=set(v["approved_paths"]);changed=set(v["changed_paths"])
    if not all(safe_relative(p) for p in requested|changed):raise ValueError("path")
    return {"outside_scope":sorted(changed-requested),"changed":sorted(changed),"review_required":True,"gate_passed":False}


def registered_assess_supplied_code(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'quality.assess_supplied_code', ['quality.assess'], static)


def registered_assess_security_findings(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'quality.assess_security_findings', ['quality.assess'], security)


def registered_assess_supplied_policies(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'quality.assess_supplied_policies', ['quality.assess'], policies)


def registered_assess_acceptance_trace(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'quality.assess_acceptance_trace', ['quality.assess'], coverage)


def registered_assess_change_scope(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'quality.assess_change_scope', ['quality.assess'], review)
