"""Registered bounded architecture tools. Proposals never mutate canonical inventories."""
from __future__ import annotations
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from collections.abc import Mapping
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from engine.permissions import PermissionDecision
from engine.platform_support import native_effects_supported
from engine.publish_preflight import SECRET
from tools.filesystem.common import _read
from tools.workspace.discover import valid_workspace_id

ROOT=Path(__file__).resolve().parents[2]
PURE={"render","generate_interface","check_constraints","check_dependencies"}
PERMISSIONS={op:["architecture.read"] for op in PURE}
PERMISSIONS.update(inventory=["architecture.read","filesystem.read"],match_template=["architecture.read","filesystem.read"],
    update_decision=["architecture.read","architecture.propose","architecture.write","requirements.read","filesystem.read","filesystem.write","filesystem.create","approval.read"])
ID=re.compile(r"^ADR-[A-Z0-9][A-Z0-9-]{0,39}$")
APPROVED={"approved","planned","implemented","verified"}

def canonical(data):return json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()
def digest(data):return hashlib.sha256(canonical(data)).hexdigest()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def valid_name(value):return isinstance(value,str) and ID.fullmatch(value) is not None
def valid_doc(root,name,value):
    """Only known contract IDs loaded locally, no remote schema retrieval."""
    try:
        files=[p for p in (Path(root)/"contracts").glob("*.schema.json") if p.name.startswith(("architecture-","aharon-semantic-","delivery-load-backlog-","requirements.v1","backlog.v1"))]
        docs=[json.loads(p.read_text(encoding="utf-8")) for p in files]
        schema=next(d for d in docs if d.get("$id")=="https://automation-rig.local/contracts/"+name+".v1.schema.json")
        reg=Registry().with_resources((d["$id"],Resource.from_contents(d)) for d in docs if "$id" in d)
        return len(canonical(value))<=1048576 and not SECRET.search(canonical(value)) and Draft202012Validator(schema,registry=reg).is_valid(value)
    except (OSError,ValueError,KeyError,TypeError,StopIteration,RecursionError):return False
def _result(status="ok",reason="ok",**kw):return {"status":status,"reason_code":reason,**kw}
def _workspace(root,wid):
    if not valid_workspace_id(wid) or wid=="rig-build":raise ValueError("project_scope_required")
    return Path(root)/"projects"/wid

def _paths(root,wid,decision_id=None):
    w=_workspace(root,wid)
    paths={"manifest":str(w/"project.json"),"components":str(w/"architecture/components.json"),"interfaces":str(w/"architecture/interfaces.json"),"requirements":str(w/"requirements/functional.json")}
    if decision_id is not None:
        if not valid_name(decision_id):raise ValueError("decision_identity")
        paths["decision"]=str(w/"architecture/decisions"/(decision_id+".json"))
    return paths

def scope_for(payload,root,op):
    try:
        root=Path(root).resolve(strict=True);wid=payload["workspace_id"]
        _workspace(root,wid)
        base={"resource":"architecture_input","workspace_id":wid,"operation":op}
        if op in PURE:return {"architecture.read":base}
        if op=="match_template":
            path=str(root/"templates/architecture/patterns.json")
            return {"architecture.read":{**base,"resource":"architecture_templates","path":path},"filesystem.read":{"resource":"filesystem","workspace_id":wid,"path":path}}
        if op not in {"inventory","update_decision"}:return None
        paths=_paths(root,wid,payload.get("decision_id"))
        if op=="inventory":
            read={**base,"resource":"architecture_inventory",**{k+"_path":v for k,v in paths.items() if k!="requirements"}}
            return {"architecture.read":read,"filesystem.read":{**read,"resource":"filesystem_paths"}}
        if "decision" not in paths:return None
        read={**base,"resource":"architecture_decision",**{k+"_path":v for k,v in paths.items()},"request_sha256":digest(payload),"pattern_path":str(root/"templates/architecture/patterns.json")}
        # Exact operation/request and file set. Additional lock/temp files are
        # implementation-local siblings, never supplied by the caller.
        return {p:dict(read) for p in PERMISSIONS[op]}
    except (OSError,ValueError,KeyError,TypeError,RecursionError):return None

def authorize(payload,context,op):
    expected=scope_for(payload,ROOT,op);check=context.get("_trusted_permission_check")
    if not expected or context.get("_trusted_permission_scopes")!=expected or not callable(check):raise ValueError("scope_unavailable")
    for perm,scope in expected.items():
        d=check(perm,scope)
        if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("permission_denied")

def read_exact(path):
    p=Path(path)
    if p.resolve(strict=True)!=p:raise ValueError("linked_path")
    return _read(p)

def _read_workspace(root,wid):
    if not native_effects_supported():raise ValueError("platform_native_effects_unavailable")
    w=_workspace(root,wid)
    if w.resolve(strict=True)!=w:raise ValueError("linked_workspace")
    meta=json.loads(read_exact(w/"project.json"))
    if meta.get("id")!=wid or meta.get("type")!="project":raise ValueError("workspace_identity")
    return w

def read_inventory(root,wid,decision_id=None):
    w=_read_workspace(root,wid)
    paths=_paths(root,wid,decision_id)
    raw={k:read_exact(paths[k]) for k in ("components","interfaces")}
    snapshot={k:json.loads(v) for k,v in raw.items()}
    if not valid_doc(root,"architecture-snapshot",snapshot):raise ValueError("invalid_inventory")
    for v in snapshot.values():
        if len({r["id"] for r in v["items"]})!=len(v["items"]):raise ValueError("duplicate_inventory")
    revision=digest({k:sha(v) for k,v in raw.items()})
    decision=None;decision_revision=None
    if decision_id is not None:
        target=Path(paths["decision"])
        if target.parent.resolve(strict=True)!=target.parent or target.is_symlink():raise ValueError("decision_directory")
        if target.exists():
            content=read_exact(target);decision=json.loads(content);decision_revision=sha(content)
            if not valid_doc(root,"architecture-decision",decision) or decision["id"]!=decision_id or decision["workspace_id"]!=wid or decision["proposal_sha256"]!=digest(decision["proposal"]):
                raise ValueError("invalid_decision")
    return snapshot,revision,decision,decision_revision

def read_requirements(root,wid):
    w=_read_workspace(root,wid);raw=read_exact(w/"requirements/functional.json");doc=json.loads(raw)
    if not valid_doc(root,"requirements",doc):raise ValueError("invalid_requirements")
    rows=doc["items"]
    if len(rows)>1000 or len({r["id"] for r in rows})!=len(rows):raise ValueError("invalid_requirement_ids")
    return doc,sha(raw)

def select_requirements(doc,refs):
    if not refs or len(set(refs))!=len(refs):raise ValueError("requirement_refs")
    rows={r["id"]:r for r in doc["items"]}
    selected=[]
    for rid in refs:
        r=rows.get(rid)
        if not r or r.get("status") not in APPROVED or not isinstance(r.get("approval_ref"),str) or not r["approval_ref"]:
            raise ValueError("approved_requirements_required")
        criteria=r.get("acceptance_criteria")
        if not isinstance(criteria,list) or not criteria or not all(isinstance(c,str) and c.strip() for c in criteria):
            raise ValueError("acceptance_criteria_required")
        selected.append(r)
    return selected

def inventory(payload,context):
    try:
        authorize(payload,context,"inventory")
        a,r,d,dr=read_inventory(ROOT,payload["workspace_id"],payload["decision_id"])
        authorize(payload,context,"inventory")
        return _result(snapshot=a,revision=r,decision=d,decision_revision=dr)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):return _result("denied","architecture_inventory_unavailable")

def match_template(payload,context):
    try:
        authorize(payload,context,"match_template")
        if not native_effects_supported():return _result("blocked","platform_native_effects_unavailable")
        d=json.loads(read_exact(ROOT/"templates/architecture/patterns.json"))
        patterns=[{k:r[k] for k in ("id","description","version")} for r in d["items"]]
        match=next((r for r in d["items"] if r["id"]==payload["pattern_id"]),None)
        design=deepcopy(match["design"]) if match else None
        if design is not None:
            for c in design["components"]:c["requirement_refs"]=list(payload["requirement_refs"])
            if not valid_doc(ROOT,"architecture-design",design):raise ValueError("invalid_template")
        authorize(payload,context,"match_template")
        return _result(patterns=patterns,design=design,matched=match["id"] if match else None)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):return _result("rejected","template_unavailable")

def render(payload,context):
    try:
        authorize(payload,context,"render")
        p={k:v for k,v in payload.items() if k!="workspace_id"}
        if not valid_doc(ROOT,"architecture-proposal",p):raise ValueError("invalid_proposal")
        return _result(proposal=p,proposal_sha256=digest(p))
    except (OSError,ValueError,KeyError,TypeError):return _result("rejected","invalid_architecture_proposal")

def issue(code,ref):return {"code":code,"reference":str(ref)[:120]}

def interface_issues(design):
    issues=[];contracts=[];seen=set()
    def walk(v):
        if isinstance(v,dict):
            # Never resolve remote references, alternate dialects, IDs or
            # executable extensions. References of any kind are denied in this
            # bounded first contract lane; no external or recursive resolution.
            if any(k in v for k in ("$ref","$dynamicRef","$recursiveRef","$id","$anchor","$dynamicAnchor")):raise ValueError("schema_reference_not_supported")
            if "$schema" in v and v["$schema"]!="https://json-schema.org/draft/2020-12/schema":raise ValueError("schema_dialect")
            for x in v.values():walk(x)
        elif isinstance(v,list):
            for x in v:walk(x)
    for row in design["interfaces"]:
        rid=row["id"]
        if rid in seen:issues.append(issue("duplicate_interface",rid));continue
        seen.add(rid)
        try:
            contract=row["contract"];walk(contract)
            if contract.get("type")!="object" or len(canonical(contract))>32768:raise ValueError("schema_shape")
            Draft202012Validator.check_schema(contract)
            contracts.append({"id":rid,"contract_sha256":digest(contract),"contract":contract})
        except Exception:issues.append(issue("invalid_interface_contract",rid))
    return issues,contracts

def generate_interface(payload,context):
    try:
        authorize(payload,context,"generate_interface")
        i,c=interface_issues(payload["design"])
        return _result(issues=i,contracts=c,valid=not i)
    except (ValueError,KeyError,TypeError,RuntimeError):return _result("rejected","interface_validation_unavailable")

def constraint_issues(proposal,snapshot):
    d=proposal["design"];c=proposal["constraints"];expected=set(proposal["requirement_refs"]);seen=set();covered=set();issues=[]
    for row in d["components"]:
        rid=row["id"];refs=set(row["requirement_refs"])
        if rid in seen:issues.append(issue("duplicate_component",rid))
        seen.add(rid);covered.update(refs)
        if refs-expected:issues.append(issue("unapproved_requirement_reference",rid))
        if row["kind"] in c["forbidden_component_kinds"]:issues.append(issue("forbidden_component_kind",rid))
    for rid in sorted(expected-covered):issues.append(issue("unallocated_requirement",rid))
    existing={row["id"]:row for row in snapshot["components"]["items"] if row["id"] not in seen}
    if len(seen|set(existing))>c["max_components"]:issues.append(issue("component_limit","design"))
    for rid,row in existing.items():
        if row.get("kind") in c["forbidden_component_kinds"]:issues.append(issue("forbidden_existing_component_kind",rid))
        elif c["forbidden_component_kinds"] and not isinstance(row.get("kind"),str):issues.append(issue("unknown_existing_component_kind",rid))
    for name in sorted(set(c["required_protocols"])-{i["protocol"] for i in d["interfaces"]}):issues.append(issue("missing_required_protocol",name))
    return issues

def dependency_issues(proposal,snapshot):
    d=proposal["design"];issues=[]
    combined={r["id"]:r for r in snapshot["components"]["items"]}
    combined.update({r["id"]:r for r in d["components"]})
    graph={}
    for rid,row in combined.items():
        deps=row.get("depends_on")
        if not isinstance(deps,list) or any(not isinstance(x,str) for x in deps):
            issues.append(issue("unknown_existing_dependency_shape",rid));continue
        graph[rid]=deps
        for dep in deps:
            if dep not in combined:issues.append(issue("unknown_dependency",rid))
    visited=set();active=set()
    def visit(rid):
        if rid in active:issues.append(issue("dependency_cycle",rid));return
        if rid in visited:return
        active.add(rid)
        for node in graph.get(rid,[]):
            if node in graph:visit(node)
        active.remove(rid);visited.add(rid)
    for rid in sorted(graph):visit(rid)
    interfaces={r["id"]:r for r in snapshot["interfaces"]["items"]}
    interfaces.update({r["id"]:r for r in d["interfaces"]})
    edges=set()
    for row in interfaces.values():
        consumer,provider=row.get("consumer"),row.get("provider")
        if not isinstance(consumer,str) or not isinstance(provider,str) or consumer==provider or consumer not in combined or provider not in combined:
            issues.append(issue("invalid_interface_endpoints",row["id"]));continue
        if provider not in graph.get(consumer,[]):issues.append(issue("interface_not_declared_dependency",row["id"]))
        edges.add((consumer,provider))
    for row in d["components"]:
        for dep in row["depends_on"]:
            if (row["id"],dep) not in edges:issues.append(issue("missing_dependency_interface",row["id"]))
    return issues

def _checked(payload,context,op,func):
    try:
        authorize(payload,context,op)
        issues=func(payload["proposal"],payload["snapshot"])
        # Output is bounded; overflow is a failed check, not truncated success.
        if len(issues)>400:return _result("blocked","architecture_issue_limit")
        return _result(issues=issues,valid=not issues)
    except (ValueError,TypeError,KeyError,RuntimeError):return _result("rejected","architecture_validation_unavailable")

def check_constraints(payload,context):return _checked(payload,context,"check_constraints",constraint_issues)
def check_dependencies(payload,context):return _checked(payload,context,"check_dependencies",dependency_issues)

def validate_proposal_against_current(root,wid,proposal):
    if not valid_doc(root,"architecture-proposal",proposal):raise ValueError("invalid_proposal")
    doc,reqrev=read_requirements(root,wid);select_requirements(doc,proposal["requirement_refs"])
    snapshot,invrev,_,_=read_inventory(root,wid)
    if reqrev!=proposal["requirements_revision"] or invrev!=proposal["inventory_revision"]:raise ValueError("stale_architecture_preimage")
    if proposal["pattern_id"] is not None:
        catalogue=json.loads(read_exact(Path(root)/"templates/architecture/patterns.json"))
        template=next((r for r in catalogue["items"] if r["id"]==proposal["pattern_id"]),None)
        if template is None:raise ValueError("pattern_provenance_unavailable")
        expected=deepcopy(template["design"])
        for row in expected["components"]:row["requirement_refs"]=list(proposal["requirement_refs"])
        if expected!=proposal["design"]:raise ValueError("pattern_provenance_changed")
    if constraint_issues(proposal,snapshot) or dependency_issues(proposal,snapshot) or interface_issues(proposal["design"])[0]:raise ValueError("architecture_validation_failed")
    return True

def approval_choice(wid,decision_id,proposal,expected_revision):
    return {"workspace_id":wid,"decision_id":decision_id,"target_status":"approved",
            "expected_revision":expected_revision,"proposal_sha256":digest(proposal),
            "requirements_revision":proposal["requirements_revision"],"inventory_revision":proposal["inventory_revision"]}

def approval_valid(root,wid,decision_id,proposal,expected_revision,approval_ref):
    from engine.regression import trusted_approval_store,_approved
    if not isinstance(approval_ref,str) or not isinstance(expected_revision,str):return False
    store=trusted_approval_store(root);record=store.lookup(approval_ref) if store else None
    choice=approval_choice(wid,decision_id,proposal,expected_revision);fp=digest(choice)
    return bool(_approved(record,action="architecture.approve_decision",principal="architecture",fingerprint=fp)
            and record.get("resource")=={"resource":"architecture_decision",**choice} and record.get("source_fingerprint")==expected_revision and record.get("target_fingerprint")==fp)

def read_approved(root,wid,decision_id,expected_revision):
    _,_,d,rev=read_inventory(root,wid,decision_id)
    if not d or rev!=expected_revision or d["status"]!="approved":raise ValueError("approved_current_decision_required")
    validate_proposal_against_current(root,wid,d["proposal"])
    preimage={**d,"status":"proposed","approval_ref":None,"approved_preimage":None}
    if sha(canonical(preimage)+b"\n")!=d["approved_preimage"]:raise ValueError("approved_preimage_mismatch")
    if not approval_valid(root,wid,decision_id,d["proposal"],d["approved_preimage"],d["approval_ref"]):raise ValueError("approval_unavailable")
    return d,rev

def update_decision(payload,context):
    """Explicit CAS of one ADR, no multi-file architecture or delivery mutation."""
    temp=None;lock=None;effect_committed=False
    try:
        if not native_effects_supported():return _result("blocked","platform_native_effects_unavailable")
        authorize(payload,context,"update_decision")
        wid=payload["workspace_id"];rid=payload["decision_id"];proposal=payload["proposal"];expected=payload["expected_revision"]
        validate_proposal_against_current(ROOT,wid,proposal)
        _,_,current,revision=read_inventory(ROOT,wid,rid)
        target=Path(_paths(ROOT,wid,rid)["decision"])
        if revision!=expected:return _result("blocked","decision_revision_conflict")
        if payload["mode"]=="propose":
            if current is not None or expected is not None or payload["approval_ref"] is not None:raise ValueError("new_proposal_only")
            row={"id":rid,"workspace_id":wid,"status":"proposed","proposal":proposal,"proposal_sha256":digest(proposal),"approval_ref":None,"approved_preimage":None}
        elif payload["mode"]=="approve":
            if not current or current["status"]!="proposed" or current["proposal"]!=proposal or not approval_valid(ROOT,wid,rid,proposal,expected,payload["approval_ref"]):raise ValueError("independent_approval_required")
            row={**current,"status":"approved","approval_ref":payload["approval_ref"],"approved_preimage":expected}
        else:raise ValueError("invalid_mode")
        if not valid_doc(ROOT,"architecture-decision",row):raise ValueError("invalid_decision")
        data=canonical(row)+b"\n"
        proposed_lock=target.with_name("."+target.name+".rig-write-lock")
        fd=os.open(proposed_lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);lock=proposed_lock;os.close(fd)
        fd,name=tempfile.mkstemp(prefix=".rig-write-",dir=target.parent);temp=Path(name)
        with os.fdopen(fd,"wb") as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
        # Recheck all permissions, current requirements and inventory, decision
        # preimage and approval after obtaining the cooperating-writer lock.
        authorize(payload,context,"update_decision")
        validate_proposal_against_current(ROOT,wid,proposal)
        _,_,_,observed=read_inventory(ROOT,wid,rid)
        if observed!=expected:return _result("blocked","decision_revision_conflict")
        if payload["mode"]=="approve" and not approval_valid(ROOT,wid,rid,proposal,expected,payload["approval_ref"]):raise ValueError("approval_expired")
        if expected is None:os.link(temp,target)
        else:os.replace(temp,target);temp=None
        effect_committed=True
        fd=os.open(target.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
        return _result(decision=row,revision=sha(data),changed=True)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):
        return _result("blocked","decision_effect_reconciliation_required") if effect_committed else _result("denied","decision_change_not_authorised_or_invalid")
    finally:
        if temp is not None:temp.unlink(missing_ok=True)
        if lock is not None:lock.unlink(missing_ok=True)
