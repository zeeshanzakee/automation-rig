"""Noah's deterministic test design and evidence projections."""
import xml.etree.ElementTree as ET
from engine.commissioned_inputs import unique,digest
from tools.design.commission import compare_visual

def design(v):
    if "requirement_criteria" in v:
        groups=unique(v["requirement_criteria"],"requirement_id")
        if not set(v["requirement_refs"]) <= set(groups):raise ValueError("unknown_requirement")
        groups={k:groups[k] for k in v["requirement_refs"]}
        if any(r["missing"] or not r["criteria"] for r in groups.values()):
            raise ValueError("criteria_incomplete")
        criteria=[{"id":k+":"+str(i+1),"text":text} for k,r in sorted(groups.items()) for i,text in enumerate(r["criteria"])]
        if not criteria or len(criteria)>256:raise ValueError("criteria_limit")
        rows=unique(criteria)
    else:
        rows=unique(v["criteria"])
    return {"cases":[{"id":"TST-"+digest({"criterion":k})[:16],"criterion_id":k,"expected":r["text"],"implementation_required":True} for k,r in sorted(rows.items())],"executed":False}
def generate(v):
    if "comparison" in v:
        from engine.acceptance_examples import compare
        return {"case_matrix":compare(unique(v["cases"]), v["comparison"]), "executed":False}
    rows=unique(v["cases"])
    return {"case_matrix":[{"id":k,"given":r["given"],"when":r["when"],"then":r["then"]} for k,r in sorted(rows.items())],"executed":False}
def junit(v):
    raw=v["xml"]
    if "<!" in raw or len(raw.encode())>200000:raise ValueError("unsafe_xml")
    try:root=ET.fromstring(raw)
    except ET.ParseError as e:raise ValueError("invalid_xml") from e
    suites=[root] if root.tag=="testsuite" else list(root) if root.tag=="testsuites" else []
    if not suites:raise ValueError("no_suites")
    rows=[];seen=set()
    for s in suites:
        if s.tag!="testsuite":raise ValueError("suite")
        tests=s.findall("testcase")
        if int(s.attrib["tests"])!=len(tests):raise ValueError("count_mismatch")
        actual={"failures":0,"errors":0,"skipped":0}
        for t in tests:
            key=(t.attrib["classname"],t.attrib["name"])
            if key in seen:raise ValueError("duplicate_test")
            seen.add(key);bad=[x for x in ("failure","error","skipped") if t.find(x) is not None]
            if len(bad)>1:raise ValueError("ambiguous_status")
            status=bad[0] if bad else "passed"
            if bad:actual[{"failure":"failures","error":"errors","skipped":"skipped"}[status]]+=1
            rows.append({"id":key[0]+"::"+key[1],"status":status})
        if any(int(s.get(k,0))!=n for k,n in actual.items()):raise ValueError("count_mismatch")
    return {"counts":{k:sum(r["status"]==k for r in rows) for k in ("passed","failure","error","skipped")},"cases":rows,"total":len(rows),"all_passed":bool(rows) and all(r["status"]=="passed" for r in rows),"source_verified":False}
def coverage(v):
    req=set(v["criterion_ids"]);rows=unique(v["mappings"],"test_id")
    known=set(v["observed_passed_ids"]);covered={r["criterion_id"] for k,r in rows.items() if k in known and r["criterion_id"] in req}
    return {"covered":sorted(covered),"missing":sorted(req-covered),"unknown_criteria":sorted({r["criterion_id"] for r in rows.values()}-req),
            "percent":round(100*len(covered)/len(req),2) if req else None,"basis":"supplied_acceptance_trace_not_code_coverage"}


def registered_preview_cases(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'testing.preview_cases', ['evidence.read'], design)


def registered_preview_case_matrix(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'testing.preview_case_matrix', ['evidence.read'], generate)


def registered_assess_junit(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'testing.assess_junit', ['evidence.read'], junit)


def registered_assess_acceptance_coverage(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'testing.assess_acceptance_coverage', ['evidence.read'], coverage)


def registered_preview_report(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'testing.preview_report', ['evidence.read'], junit)


def registered_compare_visual(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'testing.compare_visual', ['evidence.read'], compare_visual)
