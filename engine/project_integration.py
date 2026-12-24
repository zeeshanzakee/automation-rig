"""Contract-linked project review, using the existing workflow/skill runner.

Only read-only registered deterministic skills. Native project engineering
and independent promotion are deliberately not authorised by this review.
"""
from pathlib import Path
import hashlib
import json
from collections.abc import Mapping

from jsonschema import Draft202012Validator
from engine.registry import ROOT
from engine.permissions import PermissionDecision
from engine.state import ExecutionStateStore
from engine.platform_support import native_effects_supported
from engine.commissioned_inputs import canonical
from engine.grants import LazyGrantStore

FLOW = "enhance_project"

def requested(request):
    c=request.get("constraints")
    return isinstance(c,Mapping) and "integration_review" in c

def input_for(root,request):
    c=request["constraints"]
    if request.get("intent")!="enhancement" or set(c)!={"integration_review"}:
        raise ValueError("separate_integration_review_required")
    raw=c["integration_review"]
    if not isinstance(raw,dict) or "workspace_id" in raw:
        raise ValueError("invalid_integration_review")
    value={"workspace_id":request["workspace_id"],**raw}
    from engine.workflow import _contract_schemas,_contract_registry
    schemas=_contract_schemas(root)
    schema=schemas["https://automation-rig.local/contracts/project-integration-review-input.v1.schema.json"]
    if not Draft202012Validator(schema,registry=_contract_registry(schemas)).is_valid(value):
        raise ValueError("invalid_integration_review")
    from engine.publish_preflight import SECRET
    raw=canonical(value)
    if len(raw)>262144 or SECRET.search(raw):raise ValueError("integration_request_limit")
    return value

def preview(root,request):
    """Enumerate known exact scopes before effects; output-derived scopes
    are intentionally obtained only from actual upstream execution."""
    from tools.requirements import commission as m
    from tools.architecture import commission as a
    from tools.delivery import project_planning as d, architecture_handoff as h
    from engine.commissioned_inputs import exact_scope
    from engine.dispatch import _TRUSTED_BINDINGS
    value=input_for(root,request);wid=value["workspace_id"];base={"workspace_id":wid}
    groups=[
        ("requirements",m.scope_for(base,root,"load")),
        ("requirements",m.scope_for(base,root,"match_criteria")),
        ("architecture",a.scope_for({**base,"decision_id":value["decision_id"]},root,"inventory")),
        ("delivery",h.scope_for({**base,"decision_id":value["decision_id"],"expected_revision":value["decision_revision"]},root)),
        ("delivery",d.scope_for({**base,"expected_revision":value["backlog_revision"]},root,"calculate_schedule")),
    ]
    def add(role,tool,payload):
        groups.append((role,exact_scope({**base,"input":payload},tool,_TRUSTED_BINDINGS[tool]["permissions"])))
    add("development","code.preview_fix",value["edit"])
    if value["visual_required"]:
        add("design","design.validate",value["visual"])
        add("testing","testing.compare_visual",value["visual"])
    rows=[]
    for role,scopes in groups:
        if not scopes:raise ValueError("integration_scope_unavailable")
        for permission,scope in scopes.items():
            item={"principal":role,"workflow":FLOW,"workspace":wid,"permission":permission,"scope":scope}
            if item not in rows:rows.append(item)
    return rows


class ProjectRoleChecks:
    """Trusted host adapter: one principal per canonical skill; never grants."""
    def __init__(self,root,workspace):
        self.root=Path(root).resolve();self.workspace=workspace;self.missing=[]
    def __call__(self,request):
        return PermissionDecision(False,"role_required")
    def for_role(self,role):
        from engine.cli import _permission_check
        check=_permission_check(LazyGrantStore(self.root),role,FLOW,self.workspace,repo_root=self.root)
        def checked(row):
            scope=row.get("scope",{})
            if scope.get("workspace_id",self.workspace)!=self.workspace:
                return PermissionDecision(False,"workspace_mismatch")
            decision=check(row)
            if not decision.allowed or decision.reason_code!="allowed":
                item={"principal":role,"workflow":FLOW,"workspace":self.workspace,
                      "permission":row["permission"],"scope":scope}
                if item not in self.missing:self.missing.append(item)
            return decision
        checked._rig_principal=role
        return checked

    def authorize_step(self,step,payload,root):
        # Only actual one-tool, read-only, deterministic, registered skills.
        from engine.workflow import _skill_owner,_input_payload
        from engine.dispatch import dispatch_tool
        try:
            root=Path(root).resolve()
            owner,_=_skill_owner(step,root)
            skill_id=step["skill"]["id"];namespace,name=skill_id.split(".")
            skill=json.loads((root/"skills"/namespace/(name+".json")).read_text())
            binding,=skill["bindings"]
            tool_id=binding["tool_id"];ns,tool=tool_id.split(".")
            manifest=json.loads((root/"tools"/ns/"manifests"/(tool+".json")).read_text())
            if (manifest["execution_type"]!="deterministic" or manifest["side_effects"]!=[]
                    or skill["status"]!="active" or payload.get("workspace_id")!=self.workspace):
                return False
            tool_input=_input_payload(binding,{},payload)
            result=dispatch_tool({"tool_id":tool_id,"version":binding["tool_version"],"payload":tool_input,"context":{}},
                                 permission_check=self.for_role(owner),authorization_only=True)
            return result.get("status")=="authorized"
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            return False

    def reauthorize(self,workflow,record,store,root,selected=None):
        """Re-read current approval/source revisions after scoped preflight.
        Cached outputs are historical unless all current checks still hold.
        """
        try:
            root=Path(root).resolve()
            file=root/"workflows"/(FLOW+".json")
            if root!=self.root or file.is_symlink() or json.loads(file.read_text())!=workflow:
                return False
            if record.task["input"]["workspace_id"]!=self.workspace:return False
            steps={s["id"]:s for s in workflow["steps"]}
            done={}
            for row in record.steps:
                if row["status"]!="completed" or (selected is not None and row["step_id"] not in selected):continue
                cp=row["checkpoint"]
                if cp.get("business_status") in {"predicate_skipped","dependency_skipped"}:continue
                spec=steps[row["step_id"]]
                child=cp["child_result"]
                if child["status"]!="success" or not self.authorize_step(spec,cp["input"],root):
                    return False
                previous=store.get_execution(child["execution_id"])
                if previous is None or previous.status!="completed" or previous.task.get("input")!=cp["input"]:
                    return False
                skill_id=spec["skill"]["id"];owner,name=skill_id.split(".")
                agent_file=root/"agents"/(owner+".json")
                skill_file=root/"skills"/owner/(name+".json")
                if (previous.task.get("runtime_skill_owner")!=owner
                        or previous.task.get("runtime_parent_workflow_id")!=FLOW
                        or previous.task.get("workflow",{}).get("id")!="skill-"+skill_id.replace(".","-")
                        or previous.task.get("runtime_agent_sha256")!=hashlib.sha256(agent_file.read_bytes()).hexdigest()
                        or previous.task.get("runtime_skill_sha256")!=hashlib.sha256(skill_file.read_bytes()).hexdigest()
                        or not previous.steps or previous.steps[-1]["checkpoint"]["output"]!=child["output"]
                        or child["output"]!=cp["output"]):
                    return False
                done[row["step_id"]]=cp["output"]
            from tools.architecture import commission as a
            from tools.delivery import project_planning as p
            wanted=record.task["input"];wid=self.workspace
            if "requirements" in done:
                from tools.requirements import commission as m
                _,_,revision=m._read_current(wid)
                if revision!=wanted["requirements_revision"] or revision!=done["requirements"]["revision"]:return False
            if "architecture" in done:
                _,revision,decision,dr=a.read_inventory(root,wid,wanted["decision_id"])
                if dr!=wanted["decision_revision"] or dr!=done["architecture"]["decision_revision"] or revision!=done["architecture"]["revision"]:return False
            if "traceability" in done:
                a.read_approved(root,wid,wanted["decision_id"],wanted["decision_revision"])
                _,revision=p.backlog_snapshot(root,wid)
                if revision!=wanted["backlog_revision"] or revision!=done["traceability"]["backlog_revision"]:return False
            return True
        except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError):
            return False

def handoff(request,*,repo_root=ROOT,state_store=None):
    from engine.workflow import execute_workflow
    from engine.cli import _tool_trace
    root=Path(repo_root).resolve()
    trace={"skills":[],"ai_invocations":0,"repository_mutations":0}
    def out(status,reason,**kw):
        return {"status":status,"reason_code":reason,"trace":trace,"dispatch_authorised":False,
                "native_acceptance":"pending",**kw}
    try:
        if not native_effects_supported():return out("blocked","platform_native_effects_unavailable")
        if not isinstance(state_store,ExecutionStateStore):raise ValueError("state_required")
        payload=input_for(root,request)
        workflow=json.loads((root/"workflows"/(FLOW+".json")).read_text())
        auth=ProjectRoleChecks(root,payload["workspace_id"])
        key="project-review-"+hashlib.sha256(canonical({"workspace":payload["workspace_id"],"request":request["request_id"]})).hexdigest()
        result=execute_workflow(workflow,permission_check=auth,state_store=state_store,idempotency_key=key,
             max_attempts=1,time_limit_seconds=900,repo_root=root,input_payload=payload)
        record=state_store.get_execution(result.get("execution_id",""))
        current=record is not None and auth.reauthorize(workflow,record,state_store,root)
        if not current:
            return out("blocked","project_handoff_authority_or_revision_changed",execution_id=result.get("execution_id"),
                       required_grants=auth.missing,error=result.get("error"))
        for s in record.steps:
            child=s.get("checkpoint",{}).get("child_result")
            if isinstance(child,dict):trace["skills"].append(_tool_trace(state_store,child))
        if result["status"]!="success":
            return out("blocked","project_review_incomplete",execution_id=record.execution_id,required_grants=auth.missing,error=result.get("error"))
        # No raw source/ZIP/requirements echoed to the caller. Existing child
        # ledgers retain exact output, schema and provenance for handoffs.
        outputs=result["outputs"]
        if payload["visual_required"] and outputs.get("visual_review",{}).get("result",{}).get("checks_passed") is not True:
            return out("blocked","visual_review_unsuccessful",execution_id=record.execution_id)
        if outputs.get("package_check",{}).get("result",{}).get("match") is not True:
            return out("blocked","candidate_package_unverified",execution_id=record.execution_id)
        refs=[{"step_id":s["step_id"],"execution_id":s["checkpoint"]["child_result"]["execution_id"],
               "output_sha256":hashlib.sha256(canonical(s["checkpoint"]["output"])).hexdigest()}
              for s in record.steps if "child_result" in s["checkpoint"]]
        return out("review_ready","bounded_project_review_requires_independent_native_acceptance",execution_id=record.execution_id,
                   artefact_refs=refs,provider_invocations=0)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError):
        return out("blocked","project_integration_review_invalid")
