"""Mary's scoped requirement tools; no automatic approval or backlog writes."""
from __future__ import annotations
from copy import deepcopy
from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
import re
from engine.requirements import REQUIREMENTS_SCHEMA, content_revision, update_requirements, transition_requirement
from engine.permissions import PermissionDecision
from engine.platform_support import native_effects_supported
from tools.workspace.discover import valid_workspace_id
from tools.filesystem.common import _read
from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[2]
PURE={"parse","check_gaps","diff","match_criteria"}
PERMISSIONS={name:["requirements.read"] for name in PURE}
PERMISSIONS["load"]=["requirements.read","filesystem.read"]
PERMISSIONS["apply_change"]=["requirements.read","requirements.write","requirements.transition","filesystem.read","filesystem.write","filesystem.create","approval.read"]
EFFECTS=[{"resource_kind":"filesystem","reversibility":"manual_reconciliation"}]
VALID=Draft202012Validator(REQUIREMENTS_SCHEMA)

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()

def scope_for(payload,root,operation):
    try:
        wid=payload["workspace_id"]
        if not valid_workspace_id(wid):return None
        root=Path(root).resolve(strict=True)
        if operation in PURE:return {"requirements.read":{"resource":"requirements_input","workspace_id":wid,"operation":operation}}
        workspace=root/"rig-build" if wid=="rig-build" else root/"projects"/wid
        target=workspace/"requirements/functional.json"
        exact={"resource":"requirements_document","workspace_id":wid,"path":str(target)}
        if operation=="load":
            return {"requirements.read":exact,"filesystem.read":{"resource":"filesystem","workspace_id":wid,"path":str(target),"operation":"requirements.load"}}
        # Rig Build coordinated canonical changes stay on its existing governed story path.
        if operation!="apply_change" or wid=="rig-build":return None
        change={**exact,"operation":"requirements.apply_change","request_sha256":digest(payload)}
        return {p:dict(change) for p in PERMISSIONS[operation]}
    except (KeyError,ValueError,TypeError,OSError):return None

def _authorize(payload,context,operation):
    scopes=context.get("_trusted_permission_scopes",{})
    checker=context.get("_trusted_permission_check")
    # Trusted exact scope resolver pins the actual repository root; never take a path from user input.
    if not isinstance(scopes,Mapping) or not scopes or scopes!=scope_for(payload,ROOT,operation) or not callable(checker):raise ValueError("scope_unavailable")
    for permission,scope in scopes.items():
        d=checker(permission,scope)
        if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("permission_denied")
    return scopes

def _result(status="ok",reason="ok",**kw):
    return {"status":status,"reason_code":reason,**kw}

def _document(doc):
    if not VALID.is_valid(doc):raise ValueError("invalid_requirements")
    if len(json.dumps(doc,ensure_ascii=True).encode())>1048576:raise ValueError("requirement_document_too_large")
    rows=doc["items"]
    if any(len(r["id"])>128 or len(r["title"])>300 for r in rows):raise ValueError("requirement_identity_too_large")
    if len(rows)>1000 or len({r["id"] for r in rows})!=len(rows):raise ValueError("duplicate_or_excess_requirement_ids")
    return rows

def _read_current(wid):
    if not native_effects_supported():raise ValueError("platform_native_effects_unavailable")
    workspace=ROOT/"rig-build" if wid=="rig-build" else ROOT/"projects"/wid
    # Existing descriptor-relative filesystem reader denies links and nonregular files.
    if workspace.resolve(strict=True)!=workspace:raise ValueError("workspace_link")
    manifest=json.loads(_read(workspace/"project.json"))
    if manifest.get("id")!=wid or manifest.get("type")!=("rig_development" if wid=="rig-build" else "project"):raise ValueError("workspace_scope_mismatch")
    target=workspace/"requirements/functional.json"
    if target.resolve(strict=True)!=target:raise ValueError("requirements_symlink")
    raw=_read(target); doc=json.loads(raw);_document(doc)
    return workspace,doc,content_revision(raw)

def parse(payload,context):
    try:
        _authorize(payload,context,"parse")
        value=payload["value"]
        if isinstance(value,str):
            return _result("ok","semantic_clarification_required",requirements={"items":[]} ,
                           questions=["What outcome, users, constraints and measurable acceptance criteria are required?"],semantic_required=True)
        rows=_document(value)
        # Explicit structured data is not approval evidence; proposals only.
        if any(r.get("status","proposed")!="proposed" or "approval_ref" in r or "evidence_ref" in r for r in rows):
            raise ValueError("non_proposed_input")
        return _result(requirements={"items":[{**r,"status":"proposed"} for r in rows]},questions=[],semantic_required=False)
    except (OSError,ValueError,TypeError,KeyError):return _result("rejected","invalid_or_unauthorised_requirement_input")

def load(payload,context):
    try:
        _authorize(payload,context,"load")
        _,doc,revision=_read_current(payload["workspace_id"])
        _authorize(payload,context,"load")
        return _result(document=doc,revision=revision)
    except (OSError,ValueError,TypeError,KeyError):return _result("denied","requirement_document_unavailable")

def _norm(s):return " ".join(s.casefold().split())

def _criteria(row):
    criteria=row.get("acceptance_criteria",[])
    return criteria if isinstance(criteria,list) and all(isinstance(x,str) and x.strip() for x in criteria) else []

def check_gaps(payload,context):
    try:
        _authorize(payload,context,"check_gaps")
        rows=_document(payload["document"])
        gaps=[]; seen={};constraints={};nfr=set()
        for r in rows:
            rid=r["id"]; title=_norm(r["title"])
            if title in seen:gaps.append({"code":"duplicate_title","requirement_ids":[seen[title],rid]})
            else:seen[title]=rid
            if not isinstance(r.get("description"),str) or not r["description"].strip():
                gaps.append({"code":"missing_outcome","requirement_ids":[rid]})
            if not _criteria(r):gaps.append({"code":"missing_acceptance","requirement_ids":[rid]})
            if re.search(r"\b(fast|scalable|secure|highly available|user.friendly|asap|etc)\b",r["title"]+" "+str(r.get("description","")),re.I) and not _criteria(r):
                gaps.append({"code":"unmeasured_quality","requirement_ids":[rid]})
            dimensions=r.get("nfr_dimensions",[])
            if isinstance(dimensions,list):nfr.update(x for x in dimensions if isinstance(x,str))
            k=r.get("constraint_key");v=r.get("constraint_value")
            if isinstance(k,str) and isinstance(v,str):
                if k in constraints and constraints[k][1]!=v:gaps.append({"code":"conflicting_constraint","requirement_ids":[constraints[k][0],rid]})
                else:constraints[k]=(rid,v)
        for x in sorted(set(payload["required_nfr"])-nfr):gaps.append({"code":"missing_nfr:"+x,"requirement_ids":[]})
        questions=[{"code":g["code"],"requirement_ids":g["requirement_ids"],"question":_question(g["code"])} for g in gaps]
        return _result(gaps=gaps,questions=questions,complete=not gaps)
    except (OSError,ValueError,TypeError,KeyError):return _result("rejected","invalid_or_unauthorised_requirements")

def _question(code):
    return {"duplicate_title":"Are these distinct needs or duplicate records?","missing_outcome":"What specific outcome or behaviour is required?",
            "missing_acceptance":"How will we independently demonstrate acceptance?","unmeasured_quality":"What measurable target and conditions apply?",
            "conflicting_constraint":"Which of these conflicting constraints is authoritative?"}.get(code,"What measurable non-functional target applies, or is this dimension out of scope?")

def match_criteria(payload,context):
    try:
        _authorize(payload,context,"match_criteria")
        rows=_document(payload["document"])
        return _result(criteria=[{"requirement_id":r["id"],"criteria":_criteria(r),"missing":not _criteria(r)} for r in rows])
    except (OSError,ValueError,TypeError,KeyError):return _result("rejected","invalid_or_unauthorised_requirements")

def diff(payload,context):
    try:
        _authorize(payload,context,"diff")
        old={r["id"]:r for r in _document(payload["before"])}
        new={r["id"]:r for r in _document(payload["after"])}
        changes=[{"requirement_id":k,"change":"added" if k not in old else "removed" if k not in new else "changed"}
                 for k in sorted(set(old)|set(new)) if old.get(k)!=new.get(k)]
        ids={x["requirement_id"] for x in changes}
        impact=[{"story_id":r["id"],"requirement_ids":sorted(ids.intersection(r["requirement_refs"]))} for r in payload["stories"]
                if ids.intersection(r["requirement_refs"])]
        return _result(changes=changes,affected_stories=impact,handoff_owner="delivery")
    except (OSError,ValueError,TypeError,KeyError):return _result("rejected","invalid_or_unauthorised_requirements")

def _approval(payload,current,target):
    """Exact action-bound independent record, checked by existing store."""
    from engine.regression import trusted_approval_store,_approved
    ref=payload.get("approval_ref")
    if not isinstance(ref,str):return False
    store=trusted_approval_store(ROOT)
    record=store.lookup(ref) if store is not None else None
    choice={"workspace_id":payload["workspace_id"],"requirement_id":current["id"],"target_status":target,
            "expected_revision":payload["expected_revision"],"requirement_sha256":digest(current)}
    wanted=digest(choice)
    return (_approved(record,action="requirements.transition",principal="requirements",fingerprint=wanted)
            and record.get("resource")=={"resource":"requirement_transition",**choice}
            and record.get("source_fingerprint")==payload["expected_revision"] and record.get("target_fingerprint")==wanted)

def apply_change(payload,context):
    """One explicit proposed add/edit or independently approved transition, CAS only."""
    try:
        _authorize(payload,context,"apply_change")
        workspace,doc,revision=_read_current(payload["workspace_id"])
        if revision!=payload["expected_revision"]:return _result("blocked","revision_conflict")
        rows=deepcopy(doc["items"]); change=payload["change"]; op=change["operation"]; rid=change["requirement_id"]
        index=next((i for i,r in enumerate(rows) if r["id"]==rid),None)
        if op in ("add","edit"):
            item=change["requirement"]
            if item["id"]!=rid or item.get("status","proposed")!="proposed" or "approval_ref" in item or "evidence_ref" in item:
                raise ValueError("only_proposed_records")
            if op=="add" and index is None:rows.append({**item,"status":"proposed"})
            elif op=="edit" and index is not None and rows[index].get("status","proposed")=="proposed":rows[index]={**item,"status":"proposed"}
            else:raise ValueError("invalid_proposed_change")
        elif op=="transition" and index is not None:
            current=rows[index];target=change["target_status"]
            # Verification and evidence-driven implementation state are independently owned;
            # Mary may approve/reject/supersede/retire only via exact independent decision.
            if target not in {"approved","rejected","superseded","retired"} or not _approval(payload,current,target):raise ValueError("independent_approval_required")
            candidate={**current,"approval_ref":payload["approval_ref"]}
            transitioned=transition_requirement(candidate,target,trusted_approval_check=lambda *_:PermissionDecision(True,"allowed"))
            if not transitioned.allowed:raise ValueError("invalid_transition")
            rows[index]=transitioned.requirement
        else:raise ValueError("invalid_change")
        document={"items":rows};_document(document)
        def before_write():
            _authorize(payload,context,"apply_change")
            if op=="transition" and not _approval(payload,current,target):raise ValueError("approval_expired")
            if workspace.resolve(strict=True)!=workspace:raise ValueError("workspace_link")
        result=update_requirements(workspace,payload["workspace_id"],"functional.json",revision,document,before_write=before_write)
        if not result.success:return _result("blocked",result.reason_code)
        return _result(revision=result.revision,before_ref=result.before_ref,after_ref=result.after_ref,handoff_owner="delivery")
    except (OSError,ValueError,TypeError,KeyError):return _result("denied","requirement_change_not_authorised_or_invalid")
