"""David's read-only current approved architecture-to-backlog traceability."""
import json
from pathlib import Path
from engine.backlog import flatten_items
from engine.permissions import PermissionDecision
from tools.architecture import commission as a

ROOT=Path(__file__).resolve().parents[2]
PERMISSIONS=["backlog.read","architecture.read","requirements.read","filesystem.read","approval.read"]

def scope_for(payload,root):
    try:
        root=Path(root).resolve(strict=True);wid=payload["workspace_id"];rid=payload["decision_id"]
        paths=a._paths(root,wid,rid);paths["backlog"]=str(a._workspace(root,wid)/"backlog.json")
        if "decision" not in paths:return None
        scope={"resource":"project_architecture_traceability","workspace_id":wid,"decision_revision":payload["expected_revision"],"pattern_path":str(root/"templates/architecture/patterns.json"),
               **{k+"_path":v for k,v in paths.items()}}
        return {p:dict(scope) for p in PERMISSIONS}
    except (OSError,ValueError,KeyError,TypeError):return None

def load_backlog(payload,context):
    try:
        expected=scope_for(payload,ROOT);check=context.get("_trusted_permission_check")
        def authorised():
            if not expected or context.get("_trusted_permission_scopes")!=expected or not callable(check):raise ValueError("scope")
            for p,s in expected.items():
                d=check(p,s)
                if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("denied")
        authorised()
        wid=payload["workspace_id"];rid=payload["decision_id"]
        d,rev=a.read_approved(ROOT,wid,rid,payload["expected_revision"])
        raw=a.read_exact(a._workspace(ROOT,wid)/"backlog.json");doc=json.loads(raw)
        if not a.valid_doc(ROOT,"backlog",doc):raise ValueError("invalid_backlog")
        refs=set(d["proposal"]["requirement_refs"]);matches=[];mapped=set();seen=set()
        for row in flatten_items(doc):
            if row["id"] in seen:raise ValueError("duplicate_story")
            seen.add(row["id"])
            if row.get("subtasks"):continue
            existing=row.get("requirement_refs",[])
            if not isinstance(existing,list) or any(not isinstance(r,str) for r in existing):raise ValueError("invalid_traceability")
            hit=sorted(refs.intersection(existing))
            if hit:matches.append({"id":row["id"],"status":row["status"],"requirement_refs":hit});mapped.update(hit)
        if len(matches)>150:raise ValueError("traceability_limit")
        authorised()
        a.read_approved(ROOT,wid,rid,rev)
        if a.sha(a.read_exact(a._workspace(ROOT,wid)/"backlog.json"))!=a.sha(raw):raise ValueError("backlog_changed")
        return {"status":"ok","reason_code":"ok","decision_ref":rid,"decision_revision":rev,
                "requirements_revision":d["proposal"]["requirements_revision"],"backlog_revision":a.sha(raw),
                "affected_stories":matches,"unmapped_requirements":sorted(refs-mapped),"handoff_status":"traceability_review_required"}
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):
        return {"status":"denied","reason_code":"architecture_handoff_unavailable"}
